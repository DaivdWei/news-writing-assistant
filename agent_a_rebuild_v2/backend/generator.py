"""
AI 摘要生成模块（核心）
复用老站 api_client.py 的：
  - 生成提示词模板（双分类标题格式强制 + 一段式 + 动态字数）
  - 正则后处理兜底（清理双重【】、去重来源标记、末尾完整性）
  - JSON 解析失败回退解析
升级点（依据逆向报告 8.3）：无 Key / 无 SDK / 调用异常时自动降级为「模板模式」，
保证整条流程在沙箱也能跑通并产出简报。
"""
import json
import math
import re
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

from backend.config import DASHSCOPE_API_KEY, QWEN_MODEL, QWEN_TEMPERATURE, is_qwen_available
from backend.source_resolver import resolve_toutiao_media, EPAPER_DOMAINS
from backend.format_loader import load_format_spec
from backend.summary_spec_loader import load_summary_spec
from backend.format_validator import validate_format
from backend.fact_checker import check_facts, check_facts_detailed
import logging
logger = logging.getLogger(__name__)

# 措施句注入开关（2026-12-03）。默认**关闭**：离线回放 120 条证实该方案有硬伤
# （见 _check_measure_presence 上方注释与 docs 汇报），开启会删掉摘要里的实质数据，
# 待方案改进后再打开。设环境变量 MEASURE_PATCH=1 可启用做 A/B。
# 2026-12-03 实测否决：触发 6 条仅 2 条命中目标，且 6/6 误删实质数据，故默认关闭。
# 另有第二轮复核：19 条"目标"里 15 条只是措辞不同（词表/数字同句所致），真实缺失 4 条（21%），
# 因此**提示词也决定不改**——本条只是留档，不是待办。
_ENABLE_MEASURE_PATCH = False


def _measure_patch_enabled() -> bool:
    import os
    return _ENABLE_MEASURE_PATCH or os.environ.get('MEASURE_PATCH', '0') in ('1', 'true', 'True')


def _use_slim_prompt() -> bool:
    """是否启用精简提示词（2026-12-02）。

    默认启用。设环境变量 SLIM_PROMPT=0 可回退到原 1.1 万字提示词做对照。
    依据：原提示词是原文的 5.9 倍，模型注意力被规则挤占，
    只抓人名/数字/名单，漏掉专家表态与机制做法。
    """
    import os
    return os.environ.get('SLIM_PROMPT', '1') not in ('0', 'false', 'False', '')


def _claim_first_enabled() -> bool:
    """是否启用「先形成一句话判断」（2026-12-04）。

    默认启用。设 CLAIM_FIRST=0 可回退到直接生成的旧路径。
    依据：实测模型有能力一句话说清重点（v4-051「培养与需求脱节」、
    v4-055「AI未减少需求，而是重构技能门槛」），但直接要求"精简"时它只会按顺序挑信息，
    写成一串并列的数字。加这一步只多一次极短调用（约 0.02 元/条）。
    """
    import os
    return os.environ.get('CLAIM_FIRST', '1') not in ('0', 'false', 'False', '')


def _review_enabled() -> bool:
    """是否启用「审稿」环节（2026-12-04 起**默认开启**）。

    ## 放置位置（决定性，别挪回去）
    **必须在九道机械闸门之后、_post_process 之前。**
    原来放在闸门之前，闸门一旦触发"重写整篇"就把审稿成果冲掉——
    实测 v4-073：审稿已把「价值不在赚钱」改成「不只在赚钱，更在于」，
    闸门重写后又变回「不在赚钱」。调序后 5/5 全改对。

    ## 设计三原则（每条都有实测依据）
    1. **只审不改**：审稿只输出问题清单，不重写全文。
       让改稿模型"拿一段议论文重写"，它会重写整篇并丢掉原稿判断框架
       （v4-055 判断被削平、数字堆回来）。
    2. **清单要短**：600~800 字的议论文会让改稿模型抓不住重点。
       改成结构化清单（位置/问题/改成），约 126 字，改稿能直接照做。
    3. **必须全改**：明确"每一条都必须改到"，不是只改第一条。

    ## 开关
    默认开。`REVIEW=0` 关闭（做无审稿对照实验时用）。
    `REVIEW_FIX=0` 只出清单不改稿（排查审稿意见质量时用）。
    """
    import os
    return os.environ.get('REVIEW', '1') not in ('0', 'false', 'False', '')


def _review_fix_enabled() -> bool:
    """是否让审稿意见直接落到稿子上（2026-12-04 起默认开启）。

    定点修改带一道保险：修改后字数与原稿偏离超过 35% 视为重写，丢弃修改。
    """
    import os
    return os.environ.get('REVIEW_FIX', '1') not in ('0', 'false', 'False', '')


def _trim_enabled() -> bool:
    """是否让 Agent 做「取舍精简」（2026-12-05 加，默认开启）。

    为什么单独一个开关（用户 2026-12-05 点破）：
    **「取舍/文风问题应该是 Agent 能管的呀。」**
    我之前把元规则三「规则治不了取舍」误推成"取舍解决不了"，
    实际上它说的是"**规则**治不了"——判断交给 Agent 正是它该干的事。

    这一步在前三步（查依据/查观点）之后，第一次问"该留什么"。
    实测效果：把读者看不懂的缩写词（"1131"）解释清楚，
    删掉读者用不上的政策术语（"岗位需求+技能培训+技能评价+就业服务"）。

    关掉：TRIM=0
    """
    import os
    return os.environ.get('TRIM', '1') not in ('0', 'false', 'False', '')


def _reader_view_enabled() -> bool:
    """是否在生成前先做「读者视角的取舍清单」（2026-12-05 加，默认开启）。

    和 `_trim_enabled` 的区别：
    · `_trim_enabled` 是**生成后**做取舍（在已有摘要里挑）
    · 本开关是**生成前**做取舍（先定"哪些该写、哪些不写"，再动笔）

    为什么需要生成前这一道（实测 f2 京东家政）：
    模型认为原文讲了 6 件事，其中 5 件都"能说成"在支撑落点，于是全写了。
    编辑只写了 2 件。根子是判据错了——不该问"支不支持落点"，该问
    **"读者判断'这事有多大'需不需要知道"**。

    换成这个问法后，模型砍到 139 字，砍掉的 9 类理由全部成立。

    关掉：READER_VIEW=0
    """
    import os
    # 2026-12-05 实测反馈：默认改为关闭。
    # 原因：把"取舍清单"塞进提示词，模型生成时并不遵守——
    # f2 京东家政的清单里明明写了"AI识别不要写"，生成的稿子里"AI识别操作流程"照样出现。
    # 结论：**在提示词里提醒"别写什么"是无效的**，因为生成时模型顺着原文走，
    # 3500 字提示词里那一段的约束力被稀释。真正有效的是生成后重写（见 ④ 取舍精简）。
    return os.environ.get('READER_VIEW', '0') not in ('0', 'false', 'False', '')

# 电子报/报纸类媒体名集合（用于「刊文」格式判断，如经济日报）
_EPAPER_NAMES = set(EPAPER_DOMAINS.values())

# ============ 标题约定（对齐真实日报单条版式）============
# 真实日报（data/format_examples/，237 份）单条标题的两种形态：
#   报道类：【主体/地区：事件】   如【湖南：湘潭市岳塘区开启2025"春风行动"专项招聘】
#   评述类：【媒体名评述/刊文：事件】 如【经济日报刊文：把促进青年就业摆在更突出位置】
# 后端 title 一律产出「前缀+事件」（不含【】），由前端复制层与 docx 导出层各自包【】，两条路幂等。

# 媒体名 → 标题类别词（刊文/评述）。数据来自真实日报语料统计（优势≥2倍且样本≥3 才收录），
# 通用正则（报$→刊文）会把「中国劳动保障报/浙江日报/新京报/南方都市报」判反，故用实测表优先。
# 与 frontend/app.js:_MEDIA_CATEGORY 保持同步（改一处须改另一处）。
_MEDIA_CATEGORY = {
    '经济日报': '刊文', '工人日报': '刊文', '中国青年报': '刊文', '中国教育报': '刊文',
    '人民日报': '刊文', '光明日报': '刊文',
    '中国经济网': '评述', '中国劳动保障报': '评述', '光明网': '评述', '红网': '评述',
    '新华社': '评述', '中工网': '评述', '人民网': '评述', '中国教育新闻网': '评述',
    '东南网': '评述', '四川在线': '评述', '第一财经': '评述', '瞭望': '评述',
    '央广网': '评述', '新京报': '评述',
}

# 省级行政区（报道类标题【地区：】前缀的候选）。顺序无关，按出现位置取最早者。
_PROVINCES = ('北京 天津 河北 山西 内蒙古 辽宁 吉林 黑龙江 上海 江苏 浙江 安徽 福建 江西 '
              '山东 河南 湖北 湖南 广东 广西 海南 重庆 四川 贵州 云南 西藏 陕西 甘肃 青海 '
              '宁夏 新疆 香港 澳门 台湾').split()
# 负向预查：避免「北京大学/上海交通大学/中山大学」被误判成地区（其后接 大/中/小 视为校名）
_REGION_RE = re.compile(
    r'(北京|天津|河北|山西|内蒙古|辽宁|吉林|黑龙江|上海|江苏|浙江|安徽|福建|江西|山东|'
    r'河南|湖北|湖南|广东|广西|海南|重庆|四川|贵州|云南|西藏|陕西|甘肃|青海|宁夏|新疆|'
    r'香港|澳门|台湾)(?![大中小])')


def _region_near(text: str, anchor: str) -> str:
    """在 anchor 出现位置的前置窗口（16字）内找省级行政区。

    比"全篇首个行政区"准得多：内容常在开头交代别的地区，靠前文窗口才能锁定
    「湖南省湘潭市岳塘区」里的真正归属——湖南。
    """
    if not text or not anchor:
        return ''
    i = text.find(anchor)
    if i == -1:
        return ''
    m = _REGION_RE.search(text[max(0, i - 16):i])
    return m.group(1) if m else ''


def _collapse_repeated_title(title: str) -> str:
    """折叠标题里重复堆叠的「来源+栏目」前缀（2026-12-03）。

    实测案例（用户 12-03 报）：
      「西安网评述：西安网网评：西安网网评：西安网评：引才承诺不是橡皮泥，程序疏漏岂能让毕业生买单？」
    —— 前 4 段都是「媒体名 + 评/评述/网评」的重复，真正的标题在最后一段。
    这种多级栏目叠加是抓取时把各级栏目标题拼在一起造成的，不是编辑写法。

    判据（纯字符串，零误伤风险）：
      ① 按「：」切段；
      ② 从前往后，只要该段是「短（≤12字）且形如 <媒体名><评述类词>」就丢弃；
      ③ 必须至少剩 1 段作为真标题；若全被判为前缀，则原样返回（防误删）。
    """
    if not title or '：' not in title:
        return title
    parts = [p.strip() for p in title.split('：')]
    if len(parts) < 2:
        return title
    # <2-10 字主体><评/评述/网评/时评/社论/评论/观察/锐评>
    _prefix_re = re.compile(r'^[\u4e00-\u9fa5A-Za-z0-9]{2,10}'
                            r'(?:网评|评述|微评|锐评|时评|社论|评论|观察|观点)$')
    i = 0
    while i < len(parts) - 1 and len(parts[i]) <= 12 and _prefix_re.match(parts[i]):
        i += 1
    rest = '：'.join(parts[i:]).strip()
    # ⚠️ 关键防误伤：只有「重复堆叠」才折叠——必须 ≥2 段连续前缀。
    # 单段前缀是正常的报刊刊文格式，不能删：
    #   「四川在线评述：全力以赴打好…」「人民日报评论：人工智能与就业的关系」
    # 这些是编辑标准写法（见 _pick_category 的报刊口径），删掉反而错。
    if i >= 2 and len(rest) >= 6 and not _prefix_re.match(rest):
        return rest
    return title


def _normalize_subject_prefix(prefix: str, event: str, content: str) -> str:
    """规整报道类标题的「主体」前缀：

      ① 冗余剔除——前缀文本已出现在事件标题里（如「岳塘区：岳塘区2025年…」），丢弃前缀；
      ② 级别上提——前缀是市/区/县级单位时，换成对应的省级行政区
         （真实日报 70% 用省级行政区，如「湖南：…」而非「岳塘区：…」）；
      ③ 机构/人名/媒体等非行政区主体原样保留（日报中确有此类，如【清华大学：…】）。
    """
    if not prefix:
        return ''
    if prefix in event:
        return ''
    if re.fullmatch(r'[\u4e00-\u9fa5]{2,8}[市区县]', prefix):
        prov = _region_near(content or '', prefix) or _extract_region_subject(content or '')
        if prov:
            return prov
    return prefix


# 「原文观点句提取」专用的高精度论断词表（与闸门用的 _VIEWPOINT_VERB_RE 解耦）。
# ============ 标题合格度检测（判断原标题是否"太抽象/太散/无明确主旨"）============
# 用途：默认一律沿用原标题（用户规矩——"大部分用原标题就好了"），
# 只有原标题确实不合格时，才提示人工改写、并允许模型改写。判定用确定性信号，不用 LLM。
# ① 太抽象：通用词/栏目词当题眼
_ABSTRACT_WORDS = (
    '热点', '观察', '思考', '浅谈', '漫谈', '杂谈', '热议', '之思', '小议', '随感',
    '见闻', '侧记', '时评', '杂感', '漫议', '新观察', '随笔', '纪事', '素描', '扫描',
    '透视', '解读', '简评', '快评', '锐评', '有感',
)
# ② 太散：空壳句式——只有"工作/情况/动态/有关/事宜"这类无主体信息
_VAGUE_SUFFIX = ('工作', '情况', '动态', '有关', '事宜', '相关情况', '综述', '情况通报')
# ③ 无具体信息：既无机构/实体，也无数字时的泛指主体
_VAGUE_SUBJECT = ('多地', '各地', '多部门', '一些', '部分', '不少', '很多', '有关方面',
                  '相关部门', '用人单位', '毕业生', '青年', '学生')
# 标题里的引号点题（评论标题常靠引号点题，是"有具体所指"的强信号）
_QUOTE_IN_TITLE_RE = re.compile(r'[“"‘\']([^“”"\']{2,})[”"’\']')


def _title_quality(title: str) -> tuple:
    """判定标题是否「太抽象/太散/无明确主旨」。

    返回 (level, reason)：
      level='ok'      → 合格，照常沿用原标题
      level='suspect' → 不合格：前端提示人工改写，并允许模型改写（须忠于原文）
    """
    t = (title or '').strip()
    if not t:
        return 'suspect', '标题为空'
    core = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', t)
    if len(core) <= 1:
        return 'suspect', '标题过短，无明确主旨'
    # ① 通用词/栏目词当题眼
    for w in _ABSTRACT_WORDS:
        if t.startswith(w) or ('｜' in t and w in t.split('｜')[0]):
            return 'suspect', f'标题以通用词「{w}」起手，缺具体主体与事件'
    # ② 空壳句式
    for w in _VAGUE_SUFFIX:
        if t.endswith(w) or (w in t and len(core) <= len(w) + 8):
            return 'suspect', f'标题是「{w}」式空壳，未点明具体事件'
    # ③ 无任何具体成分：极短（≤5字）且无数字、无实体、无引号词 → 主旨不明
    #    ⚠️ 不可用"既无机构也无数字"就判不合格——日报评述类标题本就大量是
    #    「大学生技师班为何引关注」「守好毕业生求职路上的每道门」这类文学化观点标题，
    #    不带机构数字却主旨清晰，误杀率会高达 13%。
    has_entity = bool(re.search(
        r'[\u4e00-\u9fa5]{2,10}(?:大学|学院|学校|公司|集团|银行|医院|研究院|厅|局|委|部|'
        r'中心|平台|协会|省|市|县|区)', t))
    has_num = bool(re.search(r'[0-9０-９]', t))
    has_quote = bool(_QUOTE_IN_TITLE_RE.search(t))
    if not has_entity and not has_num and not has_quote and len(core) <= 5:
        return 'suspect', '标题过短且无具体主体/数据/引号点题，主旨不明'
    return 'ok', ''


def _clean_media_name(src: str) -> str:
    """清洗媒体名：去「头条号」前缀及其包裹引号，仅留纯净媒体名。

    与前端 _cleanSourceName 保持一致（如 头条号"光明网" → 光明网）。
    日报标题里用的是纯净媒体名（【经济日报刊文：…】），不能带平台前缀。
    """
    s = (src or '').strip()
    s = re.sub(r'^头条号', '', s).strip()
    s = re.sub(r'^[“"\'‘]|[”"\'’]', '', s).strip()
    if s == '今日头条':
        return '头条号'          # 未识别到具体媒体，如实标注平台，不伪造媒体名
    return s or (src or '')


def _pick_category(media_name: str, title: str = '', raw_source: str = '') -> str:
    """判定评述类标题的类别词（刊文/评述/…）。

    ⚠️ 2026-11-30 修正（经用户质疑后重定）：
    旧版只看清洗后的媒体名，导致「头条号"宁波晚报"」因「报$」命中被判「刊文」，
    但正文按社媒写「发表评论性文章称」——同一条标题/正文两套来源口径。

    新优先级：**媒体名实测表优先** → 标题已有类别词 → 发布平台 → 通用正则兜底。
    · 实测表（_MEDIA_CATEGORY，来自真实日报语料统计）优先，保证「经济日报/人民日报」
      这类报纸本名的类别词与语料一致；
    · 表里没有的媒体（如「宁波晚报」），才看发布平台——发在头条号/公众号等
      社交平台的用「评述」，不因媒体名带「报」字而用「刊文」。
    注：**平台只决定"评述类文章用哪种来源表述"，不决定文章是报道类还是评述类**
    （那是分类器按标题/正文内容判的；实测语料里头条号 83% 是报道类）。
    """
    name = (media_name or '').strip()
    # ① 媒体名实测表优先
    if name in _MEDIA_CATEGORY:
        return _MEDIA_CATEGORY[name]
    # ② 标题里已有的类别词（后端已定稿）
    m = re.match(r'^[^：]{2,12}?(刊文|评述|评论|网评|人民时评|谈)：', title or '')
    if m:
        return m.group(1)
    # ③ 发布平台（社交平台用「评述」，不因媒体名带「报」字而用「刊文」）
    src = raw_source or ''
    social_marks = ('头条号', '公众号', '微信', '微博', '网易号', '百家号', '搜狐号',
                    '企鹅号', '自媒体', '客户端', '抖音', '快手', '知乎', '小红书',
                    '澎湃号', '大风号', '一点号')
    if any(k in src for k in social_marks):
        return '评述'
    # ④ 通用正则兜底
    return '刊文' if re.search(r'日报|报$|刊|电子报', name) else '评述'


def _extract_region_subject(*texts: str) -> str:
    """从文本（优先标题、其次正文）提取省级行政区名，作为报道类标题的【地区：】前缀。

    取「最早出现」的行政区；命中「北京大学/上海交大」这类校名不算地区（负向预查已排除）。
    找不到返回空串——此时不加前缀（日报中约 15% 条目本就是无前缀的纯事件标题）。
    """
    for text in texts:
        if not text:
            continue
        m = _REGION_RE.search(text)
        if m:
            return m.group(1)
    return ''

# ============ 主旨锚定 / 一致性校验（治「内容串文/长文失锚」）============
# 锚点抽取：标题里引号内的关键词（最核心的专有名词/事件主体），兼容各种引号
_QUOTES = '"\'“”‘’「」『』'
_QUOTE_ANCHOR_RE = re.compile(
    r'[' + re.escape(_QUOTES) + r']([^' + re.escape(_QUOTES) + r']{2,16})[' + re.escape(_QUOTES) + r']')
# 标题里的机构/地名/媒体实体后缀（含单字「报」以匹配「新京报」「人民日报」等）
_ENTITY_SUFFIX = ('大学', '学院', '学校', '中学', '小学', '教育培训', '局', '部', '委',
                  '公司', '集团', '股份', '研究院', '研究所', '中心', '基地', '平台',
                  '计划', '工程', '论坛', '协会', '日报', '晚报', '时报', '新闻网', '电视台',
                  '出版社', '报')
# 排除「动词/虚词 + 实体后缀」组成的伪实体（如「助力大学」「招聘局」）
_ENTITY_NOISE = re.compile(
    r'(助力|招聘|推动|引发|表示|指出|认为|称|要求|提出|强调|介绍|说明|透露|披露|'
    r'希望|期待|担心|关注|支持|反对|建议|通过|进行|需要|可以|应该|可能|成为|作为|'
    r'关于|对于|由于|因为|所以|但是|然而|并且|如果|那么|这个|那个|这些|那些|就业能力)')
# 正文高频实词过滤用的 2 字停用词
_ANCHOR_STOP = set('可以应该需要没有进行通过对于关于以及这个那个这些哪些已经因为所以但是然而并且如果那么怎么什么为何如何是否可能必须为了由于对于除了除了之外'.split())
# 串文高频误主题：语料中最典型范文主题，原文未出现则摘要严禁使用（直接防住「技能型大学串文」）
_DRIFT_TOPIC_KEYWORDS = ('技能型大学', '产教融合', '学术漂移', '双高建设', '办学定力',
                      '职业教育本色', '学徒制', '职业本科')

# 常驻规则（最高优先级，等价于永久 feedback 规则）：根治「主旨漂移 + 套话编造 + 自由发挥」
# 背景：系统默认监控领域为「高校毕业生就业」，曾导致模型把「暑期实践/实习/暑期工」类文章
# 改写成「就业/高质量就业」主题，并编造「提供了更多就业机会/注入新活力」等原文没有的套话；
# 另曾于评述类结尾自由发挥「应重点关注青年群体就业、应对科技革命挑战」等原文没有的宏观政策呼吁。
_STANDING_RULES = [
    "禁套话：不得自行添加原文没有的总结性拔高句，例如『提供了更多就业机会』『为企业发展注入新活力』"
    "『具有重要意义』『为……提供有力支撑』『引发广泛关注』『备受瞩目』『高质量就业』等；"
    "结尾须回扣【新闻原文】实际内容，而非拔高造势。",
    "评述类收紧：即便是评述类，结论性观点也必须能在【新闻原文】找到对应表述，"
    "不得自行概括或拔高出原文没有的『意义/价值/作用』句。",
    "禁自由发挥：严禁在【新闻原文】对话/论述之外，另起一段宏观政策建议、官方呼吁或总结性对策"
    "（如『应重点关注XX』『应对XX挑战』『不容忽视』『尤为关键』『把XX作为优先目标』『青年群体就业问题』等）；"
    "原文为访谈/对话体时，摘要仅对其观点的客观转述，不得替作者或政府补写结论。",
    "评述类必须呈现观点：若本文分类为评述类，摘要必须提炼并写出作者/栏目的核心论断与分论点骨架"
    "（据XX发表评论性文章称，[总论点]；[分论点一]；[分论点二]），不得退化成纯事实/事件报道。"
    "若摘要读起来像新闻报道（只有事件经过、数据、谁做了什么，而无任何观点判断/分论点），即为不合格，须重写。",
    "剔除版面噪声：摘要里严禁出现原文中的采编/版面信息——记者与通讯员署名、"
    "「《XX报》2026年10月09日 第02版」这类报纸版面行、「来源：XX」、"
    "「首页|导航|电脑版」这类网页导航残片。这些是排版痕迹，不是新闻内容。",
]

# ── 套话词表 / 自由发挥正则：2026-12-05 删除（第 1 步）──
# 依据（红蓝辩论 + 实测）：
#   ① 16 词里 5 个是**议题词或正常词**：「高质量就业」「青年就业」「青年群体就业」
#      是"这篇文章讲什么"，天然会出现在摘要里；「科技革命」「产业变革」是正常词；
#   ② 实测 3 条命中 3 条误报：v3-18「开发青年就业见习岗位4700个」是事实句被判套话，
#      v4-105「青年就业焦虑」这五个字就在原文标题里；
#   ③ `_FREE_FAB_PATTERNS` 6 条里 3 条从未触发，唯一命中的 v3-27 是原文政策事实；
#   ④ 它想解决的"写了原文没有的套话"，审稿的逐句对质（问"原文哪一句支持"）已覆盖且更准。
#   ⑤ 蓝队实测：这两个词表本来就没进过提示词（_build_slim_prompt 缺 style_analysis 参数）。
# ⚠️ `_detect_cliche_drift()` 保留为永远返回 False（3 处调用点，删函数有全批降级风险）。
# 栏目前缀固定清单（标题中常见的「栏目/署名」前缀，须剥除以还原真实标题）。
# 用固定清单而非宽正则，避免误伤正常含「：」的标题（如「教育部：推动…」）。
_COLUMN_PREFIXES = (
    '专家观点：', '专家解读：', '专家视点：', '专家谈：',
    '人民时评：', '人民论坛：', '人民观点：', '人民网评：',
    '评论员：', '评论员文章：', '本报评论员：',
    '时评：', '锐评：', '快评：', '漫评：', '短评：', '社评：',
    '来论：', '随笔：', '观察：', '观察家：', '焦点：', '聚焦：',
    '透视：', '调查：', '调查手记：', '解读：', '分析：', '思考：',
    '笔谈：', '漫谈：', '纵横：', '视点：', '连线：', '深读：',
    '大家谈：', '钟声：', '和音：', '望海楼：', '新华时评：',
    '新华视点：', '三论：',
)


# ============ 原文长度 → 标准摘要字数 的真实分布（2278 条配对实测）============
# 每档：(原文字数上限, P25, P50, P75)
# 报道类：随原文缓增；评述类：几乎恒定在 190~215（版面约束，与原文长度基本无关）。
_LEN_DIST_REPORT = [
    (400, 106, 137, 180),
    (600, 115, 141, 177),
    (800, 116, 153, 203),
    (1000, 120, 156, 203),
    (1400, 133, 176, 219),
    (2000, 141, 180, 220),
    (99999, 163, 199, 243),
]
# 评述类：**扁平值**（2026-12-03 修）。
# 为什么扁平：audit_comment 实测评述摘要各档 p50 189~212、p75 223~250，
# **与原文长度无关**（版面约束，评论条目篇幅由版式定，不由内容定）。
# 原表按原文长度分档，且 1400 档 p75=275 是离群值（其他档 213~252），
# 端到端验证实测后果：hi=275 直接进提示词被模型当目标，4/4 条评述全写 269~274、
# 一次闸门都没触发，简洁维度全 0.5 分。
# 现按语料实测（p25=182 / p50=210 / p75=244）改成全档扁平。
_LEN_DIST_COMMENT = [
    (400, 182, 210, 244),
    (600, 182, 210, 244),
    (800, 182, 210, 244),
    (1000, 182, 210, 244),
    (1400, 182, 210, 244),
    (2000, 182, 210, 244),
    (99999, 182, 210, 244),
]


class QwenClient:
    """通义千问客户端：负责风格分析 + 摘要生成；无 Key 时进入模板模式"""

    def __init__(self, api_key: str = None):
        self.api_key = api_key or DASHSCOPE_API_KEY
        # 2026-12-02：优先走 OpenAI 兼容端点（百炼工作空间专属 MaaS）。
        # 该端点只认 /compatible-mode/v1，dashscope SDK 的私有签名用不了，
        # 所以两条路二选一，不并存——否则 5 处调用会有一部分漏改、外部看不出。
        self._llm = None
        try:
            from backend.llm_client import build_client_from_config
            _c = build_client_from_config()
            if _c.configured:
                self._llm = _c
                logger.info("[LLM] 使用 OpenAI 兼容端点 %s model=%s", _c.base_url, _c.model)
        except Exception as e:  # noqa: BLE001
            logger.warning("[LLM] 兼容端点初始化失败，回退 dashscope: %s", str(e)[:120])

        # 回退路径：老 dashscope SDK（端点不可用或本地只配了 DASHSCOPE_API_KEY 时）
        self.template_mode = not is_qwen_available() and self._llm is None
        self._dashscope = None
        self._Generation = None
        if not self.template_mode and self._llm is None:
            try:
                import dashscope
                from dashscope import Generation
                self._dashscope = dashscope
                self._Generation = Generation
                dashscope.api_key = self.api_key
            except Exception:
                self.template_mode = True

    # ============ 统一 LLM 入口（2026-12-02，OpenAI 兼容优先）============
    def _chat(self, messages: list, timeout: int = None, model: str = None):
        """走当前生效的通道发一次对话请求，返回统一结构。

        返回值语义（调用方按 ok / text / error 判断，不必关心底层协议）：
          .ok     True 表示拿到正文
          .text   正文
          .status HTTP 状态码（dashscope 路径也映射过来）
          .error  失败原因（欠费/限流/超时都会带出，绝不再静默吞掉）

        为什么统一：原来 5 处 Generation.call 各自判 status_code，
        换端点时必须逐处改，漏一处就出现"部分走新端点"的隐性不一致。
        """
        if self._llm is not None:
            return self._llm.chat(messages, temperature=QWEN_TEMPERATURE,
                                  timeout=timeout, model=model)
        # ---- 回退：老 dashscope SDK ----
        from backend.llm_client import LLMResult
        if self._Generation is None:
            return LLMResult(False, error="无可用 LLM 通道（template_mode）")
        try:
            resp = self._Generation.call(
                model=model or QWEN_MODEL,
                messages=messages,
                result_format="message",
                temperature=QWEN_TEMPERATURE,
                timeout=int(timeout or 60),
            )
            if resp.status_code == 200:
                return LLMResult(True, text=resp.output.choices[0].message.content,
                                 status=200)
            return LLMResult(False, status=resp.status_code,
                             error=f"API {resp.status_code} {str(getattr(resp, 'message', '') or '')[:200]}")
        except Exception as e:  # noqa: BLE001
            return LLMResult(False, error=f"{type(e).__name__}: {str(e)[:200]}")

    # ============ 通用 LLM 调用（供分类/反馈等复用）============
    def llm_call(self, prompt: str, system: str = None) -> Optional[str]:
        """
        通用文本生成调用。有 Key 且 SDK 可用时返回文本，否则返回 None。
        供 classifier / feedback 等模块复用，便于统一降级。

        ⚠️ 失败必须可见（2026-11-30）：本函数是分类、风格分析、概念核对、长文要点
        提取的**唯一入口**。原来异常被 `except: pass` 吞掉、直接返回 None，
        调用方各自兜底（返回空串/False），**全程无日志**——API 欠费时限流时，
        这些功能会静默失效而外面完全看不出来（与当年"欠费静默降级模板模式"同源）。
        现在区分三种失败并记日志：未配置 / 非 200 / 异常。
        """
        if self.template_mode or self._Generation is None:
            logger.debug("[LLM] 未启用（template_mode=%s），跳过调用", self.template_mode)
            return None
        try:
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})
            r = self._chat(messages, timeout=60)
            if r.ok:
                return r.text
            logger.warning("[LLM] 调用失败 status=%s err=%s prompt前60=%r",
                           r.status, (r.error or '')[:160], (prompt or '')[:60])
        except Exception as e:  # noqa: BLE001
            logger.warning("[LLM] 调用异常 %s: %s | prompt前60=%r",
                           type(e).__name__, str(e)[:160], (prompt or '')[:60])
        return None

    # ============ 风格分析（复用 api_client.analyze_writing_style 思路）============
    def analyze_writing_style(self, examples: List[Dict], label: str = "") -> str:
        """
        分析一类范文的写作风格。有 Key 时调用 LLM；无 Key 时返回启发式风格说明文本。
        examples: [{title, summary, source}]

        2026-12-05 修：原来直接取 `examples[:40]`。
        改成读全量语料（3062 条）后，这个切片只拿到最早的 40 条
        ——实测全是「10月10日(1).docx」那一天里的条目，
        模型看到的是同一天的措辞习惯，却要它总结三个月的风格。
        现在改为**跨来源均匀采样**：按 file 分组后轮流取，保证样本覆盖不同日期。
        """
        if self.template_mode:
            return self._heuristic_style_text(examples, label)

        # 跨来源均匀采样：每个文件轮流抽 1 条，直到凑够 40 条
        pools = {}
        for ex in examples:
            key = ex.get('file') or ex.get('source') or '_'
            pools.setdefault(key, []).append(ex)
        picked, order = [], sorted(pools.keys())
        idx = 0
        while len(picked) < 40 and any(pools[k] for k in order):
            k = order[idx % len(order)]
            if pools[k]:
                picked.append(pools[k].pop(0))
            idx += 1
            if idx > 4000:      # 防御：万一全是空池
                break
        if len(picked) < 40:    # 兜底：没 file 字段时退回顺序前 40
            picked = (picked + examples)[:40]

        base_prompt = f"""请分析以下「{label}」范文的行文风格与标题格式规律，输出一段结构化中文报告，
重点总结：标题格式（【XX：事件】还是【XX刊文/评述：观点】）、段落结构、语言风格、
字数规律、来源表述方式。以下是范文：\n\n"""
        body = ""
        for i, ex in enumerate(picked, 1):
            body += f"---范文{i}---\n【标题】{ex.get('title','')}\n【正文】{ex.get('summary','')[:400]}\n"
        try:
            r = self._chat([{"role": "user", "content": base_prompt + body}], timeout=60)
            if r.ok:
                return r.text
            logger.warning("[LLM-风格分析] 失败 status=%s err=%s", r.status, (r.error or '')[:160])
        except Exception as e:  # noqa: BLE001
            logger.warning("[LLM-风格分析] 异常 %s: %s", type(e).__name__, str(e)[:160])
        return self._heuristic_style_text(examples, label)

    @staticmethod
    def _heuristic_style_text(examples: List[Dict], label: str) -> str:
        """无 LLM 时，从范文中统计风格特征，生成可读的风格说明"""
        titles = [e.get('title', '') for e in examples if e.get('title')]
        lens = [len(e.get('summary', '')) for e in examples if e.get('summary')]
        avg = int(sum(lens) / len(lens)) if lens else 0
        sample = "\n".join(f"- {t}" for t in titles[:8])
        return (f"【{label}风格档案（模板模式·自动统计）】\n"
                f"样本数：{len(examples)} 条\n"
                f"平均摘要字数：约 {avg} 字\n"
                f"标题样例：\n{sample}\n"
                f"（未配置通义千问 Key，以上为本地统计的风格参考；配置 Key 后可由 AI 生成更精细分析）")

    # ============ 长文分块（自然语言边界，map-reduce 增强）============
    @staticmethod
    def _split_into_chunks(text: str, max_chars: int = 1200, overlap: int = 150) -> List[str]:
        """
        按自然语言边界把长文切成若干 chunk（每段约 <= max_chars 字）。
        切分顺序：先按段落（换行）→ 超长段落再按句（。！？）切 → 合并相邻片段成 chunk。
        相邻 chunk 末尾 overlap 字重叠，避免切断语义。零依赖。
        """
        text = re.sub(r'[ \t]+', ' ', text).strip()
        if len(text) <= max_chars:
            return [text]

        # 1) 按段落切
        paras = [p.strip() for p in re.split(r'\n+', text) if p.strip()]
        pieces = []
        for p in paras:
            if len(p) <= max_chars:
                pieces.append(p)
            else:
                # 2) 超长段落按句切
                sents = re.split(r'(?<=[\。！？!?])', p)
                cur = ''
                for s in sents:
                    if len(cur) + len(s) <= max_chars:
                        cur += s
                    else:
                        if cur:
                            pieces.append(cur)
                        cur = s
                if cur:
                    pieces.append(cur)

        # 3) 合并相邻片段成 chunk（带重叠，避免断句丢信息）
        chunks = []
        buf = ''
        for pc in pieces:
            if len(buf) + len(pc) <= max_chars:
                buf += ('\n' if buf else '') + pc
            else:
                chunks.append(buf)
                # E（2026-12-02 修）：原来取 buf[-overlap:] 是**字符切片**，
                # 实测会把句子从中间切断——1202-1 块2 首字是「畴限定在劳动规则之内」，
                # 1202-3 块1 尾部带着「京ICP备18036557号」，同一段还被抽两遍要点。
                # 改为"取完整的末句/末段"，保证块边界落在语义边界上。
                tail = ''
                if overlap:
                    _last_nl = buf.rfind('\n')
                    if _last_nl > 0 and len(buf) - _last_nl <= overlap * 3:
                        tail = buf[_last_nl + 1:]        # 取最后一段完整段落
                    else:
                        _ss = re.split(r'(?<=[。！？])', buf)
                        _acc = ''
                        for _s in reversed(_ss):
                            if len(_acc) + len(_s) > overlap:
                                break
                            _acc = _s + _acc
                        tail = _acc                        # 取末尾若干完整句
                buf = (tail + '\n' + pc) if tail else pc
        if buf:
            chunks.append(buf)
        return chunks or [text]

    # 信息密度代理：原文中「数字 + 引述词」每百字单元数（密度越高→同长度内比例略靠上）
    _DENSITY_RE = re.compile(
        r"[据表示指出认为建议称强调介绍说明透露披露说回应谈及要求提出明确]")

    @classmethod
    def _length_plan(cls, original_text: str, article_type: str) -> dict:
        """按**真实语料分布**给出长度计划（2026-11-30 重做）。

        数据来源：data/corpus/corpus.json 里 2278 条（原文 → 标准摘要）配对实测，
        每档给 P25 / P50 / P75：
          · 报道类：标准摘要字数随原文长度缓增（P50 137 → 199）
          · 评述类：**几乎恒定在 190~215**，几乎不随原文长度增长
            （这是版面约束：评论条目的篇幅由版式定，不是内容定）

        全部是"参考值"，不是硬性上限：
          · 推荐区间 lo~hi ＝ 该档 P25~P75 —— 多数真实条目落在这个范围
          · target ＝ P50，仅作软目标提示
          · 偏短纠错线 ＝ P25 × 0.85（明显不足才补足）
          · 偏长纠错线 ＝ P75 × 1.15（明显超出才收紧重写，**绝不硬截断**）
        """
        ol = len(original_text or '')
        table = _LEN_DIST_COMMENT if article_type == '评述类' else _LEN_DIST_REPORT
        p25 = p50 = p75 = table[-1][1], table[-1][2], table[-1][3]
        for limit, a, b, c in table:
            if ol <= limit:
                p25, p50, p75 = a, b, c
                break
        return {
            'target': int(p50),
            'lo': int(p25 * 0.85),      # 偏短线
            # 偏长线 = P75 × 1.0（2026-12-03 从 1.15 收窄）
            # 原来 ×1.15 让报道类 hi 到 251、评述类到 279，而编辑 P75 只有 207/244，
            # 结果 120 篇里只有 12 篇触发偏长纠错，剩下 108 篇"合规"放行——
            # 这就是三轮提示词改动（数字成组/句数上限）全部无效的真因：**闸门没开**。
            # 收窄到 P75 本身后，系统整体比编辑长 40-70 字的问题才可能被纠错链抓到。
            'hi': int(p75),      # 偏长线
            'p25': int(p25), 'p50': int(p50), 'p75': int(p75),
            'range_text': f"{int(p25)}~{int(p75)}字",
        }

    @classmethod
    def _target_len(cls, original_text: str, article_type: str):
        """按【真实分布】估算目标字数与偏长阈值。

        ⚠️ 2026-11-30 用户裁决（两轮）：
        #   ① 不得用中位数当上限——"中位数跟马云平均财富一样没意义"；
        #      实测 200 条里 45 条(22.5%) 标准摘要超过旧上限 225、最高 1156 字。
        #   ② 也不要有硬性字数上限——"这种上限就是傻逼规定"。
        #   现口径：**推荐区间**（P25~P75 软引导）+ **偏长纠错**（超了让模型自己
        #   收紧重写一次，重写仍超就放行）。只有极端失控才兜底截断，且截在句号边界。
        #   与 `_check_length_gap`（偏短→补足）构成对称的一对。
        """
        plan = cls._length_plan(original_text, article_type)
        return f"约{plan['target']}字", plan['hi']

    @classmethod
    def _length_range(cls, original_text: str, article_type: str) -> str:
        """给模型的字数建议区间（参考值，不是硬性上限）：该档真实分布的 P25~P75。"""
        return cls._length_plan(original_text, article_type)['range_text']

    # ============ 精简提示词（2026-12-02）============
    @staticmethod
    def _build_slim_prompt(material: str, news_source: str, article_type: str,
                           max_length: int, article_title: str = "",
                           raw_content: str = "", is_points: bool = False,
                           core_claim: str = "", trim_hint: str = "",
                           target_length: str = "") -> str:
        """精简提示词：约 1500 字，只保留最能决定质量的那几条。

        设计依据（2026-12-02 实测）：
        - 原提示词 11493 字 = 原文的 5.9 倍，模型注意力被规则挤占，
          只抓最显眼的人名/数字/出席名单，漏掉专家表态与机制做法。
        - 22 篇 A/B：精简版 14 改善 / 6 持平 / 2 判据偏差。
        - 典型改善 1202-25：基线抄了「李小娟、曹松林、李小龙、刘振强」四个领导名字，
          漏掉「政企校联动、赛训一体、助农赋能的育人机制」；精简版两句都写对。

        core_claim（2026-12-04）：先用一次轻量调用问出的"一句话判断"。
        传了就把它写成摘要骨架；空字符串则按原路径（不注入）。
        """
        is_comment = (article_type == '评述类')
        # 来源表述
        src = (news_source or '').strip()
        if is_comment:
            if src.startswith('头条号') or src.startswith('微信公众号') or src.startswith('网易号'):
                lead = f'据{src}发表评论性文章称，'
            elif src:
                lead = f'据{src}刊文称，'
            else:
                lead = '据媒体报道，'
        else:
            lead = f'据{src}报道，' if src else '据媒体报道，'

        core = ""
        # ── 一句话重点（2026-12-04）：传了就放在最前面，作为整篇的骨架 ──
        # 放在最前而不是某一条规则里，是因为它不是"要求"，是"你已经读懂了什么"。
        # 模型看到自己得出的重点，后面写的就都是支撑它的事实，不会再按顺序挑信息。
        # 报道类/评述类说法不同：报道类是"概括"，评述类才是"判断"。
        if core_claim:
            _label = '核心判断' if is_comment else '最重要的一件事'
            core += (f"\n**你读完这篇稿子，{_label}是：{core_claim}**\n")
            if is_comment:
                core += ("这个判断就是摘要的骨架。用原文里的事实支撑它，但**不要改它、不要另起一句结论**。\n"
                         "遇到成对的数字，合成一句话说结果，不要只把倍数和绝对数并列摆出来。\n")
            else:
                core += ("这句话就是摘要的骨架。**用原文里的事实支撑它，不要加原文没有的评论**"
                         "（不要写成「破解求职难」「打通全链条」这类定性）。\n"
                         "遇到成对的数字（如「A 是在校生的 4.5 倍」「B 是 5.7 倍」），"
                         "合成一句话说结果，不要只把倍数和绝对数并列摆出来。\n")
            core += ("⚠️ **下方「首句写事实」那条，在跟这句冲突时要让步**：\n"
                     "　 如果这句话能直接写成一句可核对的话（含数据/谁做了什么），就把它放首句；\n"
                     "　 如果它偏概括，就**先用一句原文事实引出它，"
                     "紧接着第二句把它说出来**——不要因为「首句必须写事实」就把它丢掉。\n")

        # ── 取舍清单（2026-12-05）：哪些必须写、哪些一律不写 ──
        # 这一段不是"规则"，是**一个已经做完判断的人给出的取舍结果**。
        # 模型看到它，就不用自己再纠结"这条细节要不要写"——
        # 而它的纠结正是"把细节当内容"的根源（实测 f2 京东家政：6 件事写了 5 件，编辑只写 2 件）。
        if trim_hint:
            core += ("\n**动笔前先看这个取舍清单**（这是按「读者需不需要知道」筛过的）：\n"
                     + trim_hint + "\n"
                     "　 标在「不要写」里的内容，**写得再具体也不要写**——"
                     "它不改变读者对这件事的判断，写进去只占字数。\n")

        core += """
**首句写这条新闻最重要的一件事**——编辑和"原文缩写"最根本的区别。
读完原文先决定：**如果只能留一件事，留哪件？** 把它放在第一句，写成可核对的事实（谁做了什么／什么数据／什么政策名／什么矛盾）。
⛔ 首句不许是空壳评价："XX标志着…""XX体现了…""这说明了…""这暴露了…"——删掉壳以后什么都没有。
⛔ 首句也不许是孤立的数据：数字要和它说明的那个矛盾一起写（"架构师全国仅200~300人，而毕业生入行门槛同时抬高，呈'两头难'"）。
原文自己有对立/递进结构的（"一边…另一边""一是…二是…""从A转向B"），把这个结构写进首句。
后面每一句都要比前一句更具体；写不下去就收尾，不要用评价句凑。

**具体写清三件事**：
1. **这件事是什么**：谁、什么时候、做了什么的**核心事实**（一句话说完）。⛔ 不写过程：不写"先…随后…接着…最终"，不写案件侦办步骤、不写会议流程、不写走访经过。
2. **关键做法或机制**：**用原文里的叫法**（如"政企校联动、赛训一体"），不许概括成"建立了机制"。并列做法最多留 2 条。
   ⛔ **不写岗位职责/业务范围**：新设了什么岗位、这个岗位"协助开展A、B、C，重点服务某类人"——编辑不写（1500 条真实日报里这类只有 13 处）。岗位新闻只写：设了多少个、给谁、解决什么问题。
   ⚠️ **原文的小标题是"标签"，不是内容**（2026-12-04 补回：精简版漏了这条，导致模型一直抄小标题）。
   这类稿常这样排版：先一句概括主题的短句，紧接着一句具体做法。例如原文写：
   　「规范算法劳动规则，提升透明度和公平性。围绕任务分配、绩效考核、劳动报酬等环节，落实算法取中原则，
   　明确用工主体的解释义务，赋予工会监督和政府算法合理性审查权限。」
   **第一句是标签，第二句才是信息。摘要要写第二句里的具体做法，不是第一句的概括。**
   只抄「规范算法劳动规则」而丢掉「算法取中原则、工会监督权、审查权限」，读者只知道"要规范"、不知道"怎么规范"，等于没写。
   判断方法：某句话后面紧跟了具体展开（"围绕…""通过…""明确…""赋予…"），那这句就是标签，要往下取。
   ⚠️ **但如果原文分成好几个小标题，每个小标题下的内容都要覆盖一句**（2026-12-04 补，实测 14/20 稿是这种结构）。
   典型形态：一篇稿子分「抢抓秋招黄金期」「聚焦产业需求」「跨区域联动」三个小标题，各讲一件事。
   编辑的做法是**每个小标题各写半句**，不是只把第一个小标题的内容展开写透。
   ⛔ 只写第一个小标题、后面几个整段跳过 = 漏。宁可每个小标题各写 30~40 字。
3. **谁表了什么态（选填，多数不写）**：真实日报报道类只有 11% 写人物表态。**只有表态本身就是新闻才写**（专家给出判断或方法）；"负责人介绍情况""专家补充背景"一律不写。要写就写具体人名，⛔ 不写"负责人介绍""专家表示"。

**⚠️ 报道类的任务就是「精简」，不是「提炼观点」**（2026-12-04 定，2274 条语料实证）：
编辑的报道类摘要 **95% 一句判断都没有**。所以：
- ⛔ 不写"这说明""折射出""意味着""关键在于"这类归纳句——那是评述类的事。
- 你的活是把原文**压到 1/6**，不是把它读出个道理来。
- **留什么、删什么，看下面这两组（实证口径，不是我的偏好）**：
  · **留**：谁办、依据什么文件、办多大规模（组织链条＋政策文件名＋规模数据）；核心事实；承载结论的 **2~3 个**数字；做法名称用原文叫法。
  · **删**：政策目的与动员语（"为深入贯彻…""全力促进…"）；行动指引（"可提前了解…""欢迎参加…"）；过程与场景；岗位职责；程式化表态（"负责人介绍""有效促进了…"）；收尾套话（"下一步将…""奋力书写…答卷"）。
- 实测提醒：编辑留的常常是**官方口径**（谁主办、什么文件、多少场次覆盖多少人），删的是**服务性内容**（怎么报名、哪天截止、具体哪家）。别把这两者写反。

**句数：比编辑多一句就是多**（主集 120 篇实测，这是最稳的差距）：
- 编辑报道类通常 **3 句**、评述类 **4 句**；系统习惯各多写一句。
- **单句长度两边几乎一样（54~57 字），差的完全是"多出来的那一句"。**
- 所以定稿前数一遍句号：**报道类超过 3 句、评述类超过 4 句，就删掉最不重要的那一句**（通常是"下一步计划""配套举措""补充背景"）。
- ⚠️ **两个例外，不算超**（2026-12-05 修：原规则与"多小标题"条款互斥，把 70% 的稿子逼成违规）：
  　① 原文分了 3 个以上小标题的，**每个小标题各一句**，可以到 4~5 句；
  　② 字数区间是硬要求时，**宁可多一句把字数写够**，也不要为凑句数而信息不足。
- 宁可 3 句写实，不要 4 句里有一句是凑的——多那一句会挤掉编辑更想要的信息。

⛔ **并列同类事物一律合并**（最常犯的毛病）。判据只有一条——**结论是否相同**：
- 结论相同（三个学生都是"花三万也只买到注水实习"）→ 一个名字都不留，写共名＋范围："费用从数千元至3万元不等"。
- 结论不同（三位专家各给一个判断）→ 才分开写，每个只写那一句判断。
- 合并后落回"这说明什么"，⛔ 不许换成一串新的并列（另一组地名/业态名）。
- 原文整段引语、论证推演 → 转述成结论，不照搬。
- ⛔ 末句落在原文的提示、建议或价值判断上，不停在程序性节点（"案件正在办理""会议结束"）。

⚠️ **最重要的一条：照原文的说法写，不添不换。**
- 原文没写的，**整句跳过、直接不写**——这不是遗漏，不扣分。也别写"原文未提及"这类说明句，那是工作笔记不是新闻。
- 原文**没有**专家表态/数字/时间/机构 → 就不写。⛔ 不许造发言人、造职务、把机构名升格成全称，不许"推算""估计""补全"。
- **日期、动词、主语都照原文**：原文写"X月X日"就别补年份；原文说"归集岗位"别写成"新增岗位"。
- ⛔ **不写"文章指出/作者认为/本文认为/报告显示"**——这是给作者论述硬安主语。原文是谁说的就写谁，没有就不写主语、直接陈述。
- 原文说得不确定，摘要也保留不确定（"论文估计…但不确定性较大"），别写成定论。
"""

        if is_comment:
            core += """
4. **作者的主张**：这篇文章在论证什么、主张什么，末句要落到主张上"""

        # 2026-12-02：来源开头对两类都强制（编辑标准无一例外）。
        # 实测 v3-04 出现"据未知来源报道"——原文 source_raw 是网址 www.ahu.edu.cn，
        # 编辑写的是"据安徽大学门户网报道"。这里给兜底规则，避免模型遇网址就写"未知来源"。
        core += f"""

**开头固定用**：{lead}
⛔ 一字不改，不许换成"据了解""日前"等开头；来源是网址/缺失时不许写"据未知来源报道"，用"机构名＋门户网报道"或"据媒体报道"。"""

        core += """

**绝对不能这么写**（这几条是实测最常犯的）：
- ❌ 只写"专家建议…""专家提醒…"却不说建议什么 → 必须说具体内容
- ❌ 只写"取得了成效""致力于推动""唯有…才能…"这类空话 → 要么说具体，要么不写
- ❌ 把原文的机制/做法概括成"建立机制""完善体系""多措并举" → 用原文的说法
- ❌ 堆一串出席人员名单、数字清单 → 名单只留主角，数字只留支撑结论的
- ❌ **把原文的标题、来源标注、记者署名抄进正文**（如"【标题】…""来源 张家口日报""（中青报·中青网记者 张真齐）"）→ 摘要正文只有内容，不带这些标记
"""

        # ⚠️ 2026-12-03：试过加「数字上限（报道3个/评述1个）」，**已撤回**。
        # 依据：主集 120 篇实测，完整度**通过**的篇数字密度中位 6，
        #      完整度**未通过**的篇数字密度只有 5 —— 数字多是正相关，不是"挤掉事件"。
        #      收紧数字上限会砍掉内容而不改善完整度，属于凭直觉改规则。
        # 保留一条基于语料事实的弱提示（不做硬上限）：
        if is_comment:
            # 2026-12-05 补：这两条原本写在 _STANDING_RULES 里，但 _build_slim_prompt
            # 的签名没有 style_analysis，_STANDING_RULES 从来没进过提示词（蓝队实测确认）。
            # 它们是评述类最要紧的两条，补在这里。
            core += """
**数字可省**：评论是观点文章，语料里评述类编辑的摘要**中位不含数字**。
数字只在能支撑论点时才写，不要为了"有据可查"而堆数字。

**这条是观点文章，必须有观点**：要写出作者/栏目的核心判断是什么——不是"发生了什么"，
而是"作者认为这件事意味着什么、该往哪儿走"。通篇只转述事实、不表态，就不是评述。

**但观点必须是原文本来就有的**：作者的判断要能在原文找到对应表述，不能自己拔高、
不能替作者下他没下的结论。原文没说的"意义/价值/作用"，一句都不要加。"""
        if not is_comment:
            core += """- ❌ 替作者下结论、发议论 → 报道类只客观转述，可以写"某某认为/表示"，不写"应当""亟需"
"""

        # 2026-12-03 修正（真实日报 1500 条实测）：
        # 报道类 P50=118 / P75=151 / P90=187；评述类 P50=216 / P75=253 / P90=300。
        # 原来的 _soft_cap = max(h*1.4, 340) 给到 340 字，是编辑 P90 的 1.8 倍，
        # 提示词里还写着"编辑实际最长写到 600 字左右"——qwen4-max 照着这句在写，
        # 30 篇里 20 篇超 hi 线。上限收到 1.25 倍。
        # 2026-12-05 修（提示词工程师定位）：原来只传 max_length(=hi=P75) 进提示词，
        # target(=P50) 被丢弃 → 提示词让模型按 P75 写、还允许 +25%，
        # 这是"系统整体比编辑长"最直接的来源。现在改成 P50 为正文目标、P75 为上限。
        _tgt_num = 0
        _m_tgt = __import__('re').search(r'(\d+)', target_length or '')
        if _m_tgt:
            _tgt_num = int(_m_tgt.group(1))
        if _tgt_num and _tgt_num < max_length:
            # 正文目标=P50，上限=P75（与 _check_length_overflow 的 hi 对齐，
            # 避免"照提示词写就超闸门"白白多跑一次重写）
            _target_str = f"约 {_tgt_num} 字"
            _cap_str = f"{max_length} 字"
        else:
            # 没拿到 P50（老调用路径/外部直调）→ 退回旧口径，只给一个上限
            _target_str = f"约 {max_length} 字"
            _cap_str = f"{max(int(max_length * 1.25), 240)} 字"
        tail = f"""
**格式与篇幅**：
- 一段式，不换行，不要小标题
- 篇幅**{_target_str}**（编辑的真实中位数），**最多不超过 {_cap_str}**
- 写不下就砍次要信息，**不要靠加长来解决"说不清"**
- 不写门牌号、地址清单、出席人员名单、程序性流程

**材料**：
"""

        body = material if not is_points else material
        if article_title:
            tail += f"【标题】{article_title}\n"
        tail += body

        return ("你是一名就业领域的新闻编辑，负责把新闻原文压缩成一条简报摘要。\n"
                + core + tail)

    def _check_length_gap(cls, summary: str, lo: int):
        """生成后校验：摘要是否明显短于该档真实分布的下沿（P25×0.85）。

        为什么要这道闸（2026-11-30 实测）：模型**系统性写短**——200 条评测集里
        只有 40% 达到标准字数的 90%。只靠提示词里的"建议 N 字"压不住，
        必须在生成后检查并纠错重生成一次。

        阈值用真实分布的 P25×0.85，而不是拍脑袋的"目标 80%"：
        只有**明显低于多数真实条目**才触发，不会把合格但偏简洁的摘要拖去重生成。
        """
        try:
            floor = int(lo)
        except Exception:
            return False, ''
        if floor < 60:
            return False, ''
        n = len(re.sub(r'[^\u4e00-龥]', '', summary or ''))
        if n >= floor:
            return False, ''
        return True, (f"【系统纠错-字数不足】当前摘要仅 {n} 字，明显低于该类简报常见下限（约 {floor} 字）。"
                      f"请补足，但**只补两类**：① 事件的规模或成效（多少岗位/多少人/多少万元/达成什么结果）；"
                      f"② 原文自己的判断或目的（为什么做这件事）。\n"
                      f"⛔ **不要补**：执行参数（每月几小时、最长几年、补贴怎么算）、"
                      f"行情数据（同比增速、薪酬区间、排名占比）、过程描写、人物表态。"
                      f"这些编辑不写，补进去只会让摘要变长而不是变好。\n"
                      f"补足后仍须是一段式，不得注水、不得添加原文没有的事实与判断。")

    @staticmethod
    def _check_grounding(summary: str, source: str) -> tuple:
        """表述走样硬校验（2026-12-02）：摘要里的日期/动词/主语，必须在原文有据。

        为什么是硬校验而不是提示词：全新 32 篇实测 3 处走样——
        「4月10日」→「2025年4月10日」、「归集岗位」→「新增岗位」、「齐放表示」→「文章指出」。
        这类是模型"自以为在写完整"，提示词说"别编"它听不进去（旧长提示词早有同款约束仍犯），
        判据是纯字符串对照（判事实，不判好坏），零模型判断、零误伤正常改写。

        返回 (命中列表, 纠错说明)。命中列表为空表示通过。
        """
        if not summary or not source:
            return [], ''
        s, c = summary, source
        found = []

        # 剔除合法来源表述：「据XX发表评论性文章称」「刊发评论称」「刊文称」——
        # 这些是编辑标准写法，不是第三方措辞。先删掉，免得下面的主语正则误抓。
        _s_for_subj = re.sub(r'(?:发表)?评论性?文章称|刊发(?:的)?(?:评论|文章)称|刊文称', '', s)

        # ① 补年份/造日期：摘要的「YYYY年M月D日」原文没有 → 但原文的「M月D日」在
        for m in re.finditer(r'(20\d\d)年(\d{1,2})月(\d{1,2})日', s):
            full, md = m.group(0), f"{int(m.group(2))}月{int(m.group(3))}日"
            if full not in c and md in c:
                found.append(f"日期「{full}」原文只写「{md}」")

        # ② 换动词：摘要「新增/创造/提供 N个岗位」，原文同一数字在、但不是这个动词
        for m in re.finditer(r'(新增|创造|提供|开发)\s*([0-9]+(?:\.[0-9]+)?)\s*(万|亿)?\s*个?\s*(?:就业)?岗位', s):
            verb, num, unit = m.group(1), m.group(2), m.group(3) or ''
            if num not in c:
                continue  # 数字都没有 → 交给事实核对，这里不重复报
            # 原文有这个数字，但"动词+数字"这个组合没有 → 疑似把"归集"写成"新增"
            if verb + num not in c and not re.search(re.escape(verb) + r'[^。；]{0,6}' + re.escape(num), c):
                found.append(f"「{verb}{num}{unit}个岗位」原文无此说法")

        # ③ 第三方措辞（2026-12-02 用户硬规则：一律不许出现）
        #    「文章指出/文章发现/作者认为/本文认为」这类，是给作者自己的论述硬安一个主语。
        #    编辑标准摘要从不这么写——评述类开头用「据XX发表评论性文章称」交代来源后，直接论述。
        #    注意：
        #      a) 「…文章称」是合法来源表述（"据光明日报发表评论性文章称"），不算走样。
        #         初版把「文章称」也算走样，编辑标准摘要误伤 10/30 —— 故先把该合法前缀剔除。
        #      b) 「报告显示/数据显示」不在此列 —— 那是引述第三方数据，是正当来源表述，
        #         只在"原文根本没有这个报告"时才由 ③ 后面那条兜住（原文有则放行）。
        for m in re.finditer(r'(文章|该文|本文|原文|作者|笔者)'
                             r'(指出|认为|显示|表明|强调|表示|发现|提出|透露|坦言|主张|倡议|论述|写道)', _s_for_subj):
            combo = m.group(0)
            if combo not in c:
                found.append(f"「{combo}」原文无此说法")

        if not found:
            return [], ''
        found = list(dict.fromkeys(found))
        reason = (
            "【系统纠错-表述走样】你上次的输出里，这些说法在原文中找不到依据："
            + "、".join(f"「{x}」" for x in found[:5]) + "。\n"
            "规则：**照原文的说法写**——原文只写月日就不要补年份；原文说「归集」就不要写「新增」；"
            "原文是谁说的就写谁，不要改成「文章指出/报告显示」。"
            "原文没写的信息跳过不写是正确答案，不扣分。请只保留原文有依据的表述重新生成。")
        return found, reason

    # ============ 空壳框架句硬校验（2026-12-02）============
    @staticmethod
    def _check_frame_shell(summary: str, source: str) -> tuple:
        """抓「XX标志着…」「XX体现了…」这类空壳评价句——判据是纯字符串。

        为什么要硬校验（blue_quality 实测 30 篇）：框架动词
        （标志着/体现了/说明了/反映了/揭示了/暴露了/意味着/彰显了）
        系统 16/30 篇共 19 次，编辑标准只有 1 次（且那 1 次宾语出自原文）。19:1。
        其中「真空壳」19 篇、「有实质」5 篇，而 5 篇有实质的**全部是原文自身论点句的转述**。
        → 所以判据可以完全字符串化：**「动词 + 其后 6 字宾语」是否出现在原文**。
        实测：系统命中 17 句里 16 句不在原文、编辑 1 句在原文 → 零误伤。

        ⚠️ 不要用密度阈值（历史教训：评述类观点缺失检测用密度曾误杀 88%）。
        """
        if not summary or not source:
            return [], ''
        s, c = summary, source
        found = []
        _FRAME = r'(?:标志着|体现了|说明了|反映了|揭示了|暴露了|意味着|彰显了|展现了)'
        for m in re.finditer(_FRAME, s):
            verb = m.group(0)
            # 取「动词 + 其后 6 字」作为判据单位：够短，不会把整句拖进来
            seg = s[m.start():m.start() + len(verb) + 6]
            # 去掉标点后再比对（摘要里常有逗号，原文里可能没有）
            seg_key = re.sub(r'[，。；：、\s]', '', seg)
            c_key = re.sub(r'[\s]', '', c)
            if seg_key not in c_key:
                found.append(seg.rstrip('，。；：、'))
        if not found:
            return [], ''
        found = list(dict.fromkeys(found))
        reason = (
            "【系统纠错-空壳评价】以下句子是原文没有的评价，属于自己给新闻加壳："
            + "、".join(f"「{x}」" for x in found[:4]) + "。\n"
            "改法：**删掉「标志着/体现了/说明了」这个壳，只留后面的实际内容**；"
            "若删掉壳之后这句话里没有任何数字、引号、具名主体（也就是还是空的），**整句删掉**，"
            "用原文里一个具体的做法或数据补上这个位置。\n"
            "首句必须是可核对的事实（谁做了什么／什么数据／什么政策名），不要用评价句开头。")
        return found, reason

    # ============ 措施句缺失修补（2026-12-03）============
    # 实测依据（2274 条语料 + 120 条系统输出，2026-12-03）：
    # 用户实测发现系统摘要**把原文的措施骨架整条丢掉**，只留下一堆数字。
    # 典型形态：编辑写「建立人才需求预测与专业预警机制；构建…标准创制机制；健全产教融合平台
    # 规则体系」，系统输出 0 个措施词，全换成数字和机构沿革。
    # 量化核实：120 条系统输出里 19 条是「编辑有纯措施句、系统 0 个」，其中 15 条（79%）
    # 原文明确有措施表述 → 属写作层丢失，可以治；其余是编辑自己归纳的，不该强求。
    # ⚠️ 不在写作前做硬门（用原文预测"该不该有措施句"精确率仅 49%，会大面积误伤），
    #    改为**写作后检查 + 替换式修补**：纯字符串操作，零 LLM 调用、零成本、可回退。
    # ⚠️⚠️ 2026-12-03 离线回放结论（120 条，不调 LLM）：**方案有硬伤，默认关闭**
    #    （见文件顶部 _ENABLE_MEASURE_PATCH）。实测只为 6/120 触发、其中仅 2 条落在真正
    #    的问题集（19 条），且这 6 条替换全部删掉了摘要里的实质数据（如「一站式人才综合服务
    #    中心累计接待 400 余人次、入驻企业 25 家、营收 3.19 亿元」整句被换掉），4/6 换出来的
    #    句子还是半截话（「提升专业素养与服务。」）。根因：摘要里根本不存在「低信息量纯数字句」
    #    ——数字句几乎都挂着机构名或引语。收紧替换位判据后触发数塌到 ≤2 条，等于失效。
    #    代码保留以便在改进候选句/替换位判据后一键启用（MEASURE_PATCH=1）。
    # ⚠️⚠️⚠️ 2026-12-03 第二轮复核（逐条并列 19 条，零成本、未调 LLM）——**"19 条"这个指标本身失真**：
    #    19 条里 15 条系统其实写了同一项措施，只是①措辞不同（"推行/开办/打通/共建" 不在 25 词表内）
    #    ②与数字同句而被"纯措施句须不含阿拉伯数字"这一条判成 0。真正内容缺失只有 4 条：
    #    v4-036（整句删掉原文"下一步…渝疆联合人才交流…首选之城"）、v4-038（4 个地方案例只写 2 个）、
    #    v4-068（双条合并，太原"公共服务进校园"整条漏写）、v4-099（漏掉国办《意见》这一政策依据）。
    #    结论：缺失率 4/19≈21%，不值得动提示词（改提示词=每条都付成本，收益仅覆盖 21% 且其中 2 条
    #    是"长度取舍/漏子条"，与"措施句"无关）。故本轮**不改提示词、不启用本校验器**。
    #    教训：以后判"措施是否缺失"不能只看「纯措施句（无数字）」——数字与措施常常同句，会系统性高估缺失。
    _MEASURE_VERB = (r'强化|加大|健全|完善|推动|实施|建立|构建|打造|开展|落实|深化|拓展|优化|'
                     r'推进|培育|支持|鼓励|引导|组织|加强|提升|夯实|筑牢|畅通')
    _MEASURE_NOUN = (r'机制|体系|平台|制度|模式|通道|载体|基地|联盟|标准|规则|流程|举措|政策|'
                     r'服务|保障|环境|生态|格局|链条|闭环|框架|网络|阵地')
    # 豁免：统计/公报/行情/司法/融资类文章，本来就不该有措施句，不能硬塞
    # ⚠️ 与设计原稿的差异（2026-12-03）：「招聘会.{0,4}场」会误命中「招聘会现场」
    #    （中间只有「现」一个字，不含任何数字），故要求场前必须出现数字才算统计口径。
    _MEASURE_EXEMPT = re.compile(
        r'统计局|公报|同比|环比|融资|判赔|判决|薪资|薪酬|平均工资'
        r'|招聘会[^。；]{0,3}[0-9０-９][^。；]{0,3}场')

    @staticmethod
    def _split_sentences(text: str) -> list:
        """按。；切句，保留句末标点（便于原位替换）。"""
        if not text:
            return []
        return [s for s in re.findall(r'[^。；]+[。；]?', text) if s.strip()]

    @staticmethod
    def _pick_measure_candidate(content: str) -> str:
        """从原文里挑一句「含措施动词 + 措施名词、不含数字」的短语，压缩到 40 字内。

        只取「动词…名词」这一段最小完整措施（如「建立人才需求预测与专业预警机制」），
        而非整句——整句塞进摘要会超长，也会带进与主旨无关的枝节。
        """
        V, N = QwenClient._MEASURE_VERB, QwenClient._MEASURE_NOUN
        _pat = re.compile(r'(?:' + V + r')[^。；，、\n]{0,40}?(?:' + N + r')')
        _core = re.compile(r'机制|体系|平台|制度|模式|标准|规则')
        best, best_key = '', None
        for seg in re.split(r'[。；！？\n]', content or ''):
            if not seg or re.search(r'[0-9０-９]', seg):
                continue    # 带数字的句子不是措施句（数字交给事实核对）
            for cl in re.split(r'[，、]', seg):
                cl = cl.strip()
                if len(cl) < 8:
                    continue
                m = _pat.search(cl)
                if not m:
                    continue
                cand = m.group(0).strip('，、 ')
                if not (8 <= len(cand) <= 40):
                    continue
                # 排序key：机制/体系类核心名词优先（最像"举措"），其次取更长（信息更足）
                key = (1 if _core.search(cand) else 0, len(cand))
                if best_key is None or key > best_key:
                    best, best_key = cand, key
        return best

    @staticmethod
    def _find_measure_slot(summary: str) -> tuple:
        """在摘要里找「含 ≥2 个数字 且 无措施动词」的最低信息量句子，作为替换位。

        返回 (下标, 句子, 句身) 或 ()；首句（来源引导句）永不替换。
        """
        V = QwenClient._MEASURE_VERB
        sents = QwenClient._split_sentences(summary)
        best = ()
        best_key = None
        for i, s in enumerate(sents):
            if i == 0:
                continue        # 首句是「据XX报道，…」来源引导句，绝对不能动
            body = s.strip().rstrip('。；')
            if len(re.findall(r'[0-9０-９]', body)) < 2:
                continue        # 数字不足 2 个：信息密度不够低，不动
            if re.search(r'(?:' + V + r')', body):
                continue        # 本身已有措施动词，替换会把措施弄丢
            n_cn = len(re.sub(r'[^\u4e00-\u9fa5]', '', body))
            if n_cn < 4:
                continue        # 太碎（如「20%」），替换后句子不通
            key = (n_cn, -i)    # 汉字最少＝信息量最低；同分取靠后的（尾部通常最次要）
            if best_key is None or key < best_key:
                best, best_key = (i, s, body), key
        return best

    @staticmethod
    def _check_measure_presence(summary: str, content: str) -> tuple:
        """检测「原文有明确措施、摘要却 0 个纯措施句」，给出可替换的措施原句。

        2026-12-03 实现。返回 (是否触发, 原因说明, 可替换的措施原句)。
        - 触发同时要求「摘要里存在可替换的数字句」，否则放弃修补（宁可不补，不强行加长）。
        - 纯字符串判据，不调 LLM。

        ⚠️ 2026-12-03 实测否决：触发 6 条（120 条回放）仅 2 条命中真目标，且 6/6 都误删了实质数据
        （「一站式人才综合服务中心累计接待 400 余人次、入驻企业 25 家、营收 3.19 亿元」整类句子
        被换成半截话「提升专业素养与服务。」），故默认关闭（_ENABLE_MEASURE_PATCH=False）。
        复核还发现 19 条"目标"里 15 条只是措辞不同/数字与措施同句，缺失率仅 21%，不构成改提示词的理由。
        保留本方法 + tests/test_measure_presence.py 仅作将来方案改进后的验证基础，**不要直接打开开关**。
        """
        if not summary or not content:
            return False, '', ''
        V, N = QwenClient._MEASURE_VERB, QwenClient._MEASURE_NOUN
        _pat = re.compile(r'(?:' + V + r')[^。；\n]{0,30}?(?:' + N + r')')
        n_measure = len(_pat.findall(content))
        # 阈值 4 是 120 条实测最优：再低会大面积误触发（原文 1~3 个措施多半是行文用语，不是骨架）
        if n_measure < 4:
            return False, f'原文措施短语仅 {n_measure} 个（阈值 4）', ''
        if QwenClient._MEASURE_EXEMPT.search(content) or QwenClient._MEASURE_EXEMPT.search(summary):
            return False, '命中豁免（统计/公报/行情/司法类）', ''
        n_pure = 0
        for s in QwenClient._split_sentences(summary):
            if re.search(r'(?:' + V + r')', s) and not re.search(r'[0-9０-９]', s):
                n_pure += 1
        if n_pure:
            return False, f'摘要已有 {n_pure} 个纯措施句', ''
        cand = QwenClient._pick_measure_candidate(content)
        if not cand:
            return False, '原文找不到可用措施句', ''
        slot = QwenClient._find_measure_slot(summary)
        if not slot:
            return False, '摘要无可替换的数字句，放弃修补', ''
        return True, (f'原文措施短语 {n_measure} 个、摘要纯措施句 0 个；'
                      f'拟以「{cand}」替换数字句「{slot[2][:18]}」'), cand

    @staticmethod
    def _apply_measure_patch(summary: str, candidate: str) -> tuple:
        """把候选措施句原位替换进摘要的最低信息量数字句（返回 (新摘要, 被替换句)）。

        2026-12-03：只替换、不新增，长度不会变长（候选句 ≤40 字，且替换的是数字句）。
        """
        if not summary or not candidate:
            return summary, ''
        slot = QwenClient._find_measure_slot(summary)
        if not slot:
            return summary, ''
        i, sent, _body = slot
        sents = QwenClient._split_sentences(summary)
        if i >= len(sents) or sents[i] != sent:
            return summary, ''
        tail = '。' if sent.rstrip().endswith('。') else ('；' if sent.rstrip().endswith('；') else '。')
        sents[i] = candidate.rstrip('。；') + tail
        return ''.join(sents), sent.strip()

    # ============ 事实性硬校验（2026-12-02，元规则级要求：严禁编造）============
    @staticmethod
    def _check_fabrication(summary: str, source: str) -> tuple:
        """实体硬校验：摘要里出现的发言人/职务，必须在原文里真实存在。

        为什么用硬校验而不是让模型判断（2026-12-02 调研结论）：
        - 编造发言人本质是"这个字符串不在原文里"，纯字符串匹配即可命中，
          不需要模型判断、不需要额外 API、不会漏也几乎不会误报。
        - 实测 v4 有 9/50 编造：1202-2「院长莫荣表示」（原文无此人）、
          1201-11「县委组织部副部长表示」、1201-16「就业服务中心主任表示」。
        - 调研依据：让模型凭知识判断真伪极不可靠（CFEVER 上 GPT-4 零样本仅 47%），
          但"与给定原文比对"是可靠的（这正是本方法）。

        返回 (命中列表, 纠错说明)。命中列表为空表示通过。
        """
        if not summary or not source:
            return [], ''

        # 两种语序都要抓：
        #   ① 职务在前：「…研究院院长莫荣表示」② 职务在后：「湛江市人社局局长表示」
        #   ③ 无名职务：「县委组织部副部长表示」（编造职务）
        # 2026-12-03 补（用户实测漏网）：词表原来只有"院长/主任/教授"这类，漏了**评论员**。
        # 实例：「西安网特约评论员陈相认为，人才引进的诚意在于…」——"特约评论员"不在表里，
        # 整条人名正则匹配不上，校验直接放行。评述类里评论员是最常见的署名身份，
        # 必须补进来；顺带补齐学者/律师/委员/编辑/记者等常见署名。
        _ROLE = (r'(?:院长|主任|教授|研究员|局长|部长|书记|校长|总经理|负责人|副部长|副局长'
                 r'|主席|秘书长|所长|处长|科长|经理|总监'
                 r'|评论员|特约评论员|观察员|专栏作家|编辑|记者|主持人|主播'
                 r'|讲师|副教授|副研究员|高级工程师|工程师|经济师|分析师'
                 r'|律师|法官|检察官|委员|代表|理事|会长|副会长|社长|总编|主编)')
        _VERB = r'(?:表示|指出|认为|强调|坦言|呼吁|建议|介绍|分析|提醒|发布|通报|透露|回应|称|告诉记者|告诉|说)'
        # 常见姓氏（百家姓 + 高频姓）。本函数里有两处用到：
        #   ① ⑦ 裸人名形态：判断句首 2-3 字词是不是人名；
        #   ② ③ 形态的"人名尾部"探针：只用姓氏开头的尾巴当人名证据，
        #      否则「…国际大学负责人」的尾巴「大学」在任意文章里都能命中，等于没闸门（627 条实测）。
        _SURNAME = (
            '赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻'
            '柏窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉岑薛雷贺倪汤滕殷'
            '罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚邵汪祁毛禹狄米贝明'
            '臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄江童颜郭林徐邱骆'
            '高夏蔡田樊胡凌霍虞万支柯管卢莫房裘缪干解应宗丁宣邓郁单杭洪包诸左石崔吉钮'
            '龚程嵇邢滑裴陆荣翁荀羊惠甄曲封芮储靳汲邴糜松井段富巫乌焦巴弓牧隗山谷车侯'
            '宓蓬全郗班仰秋仲伊宫宁仇栾暴甘厉戎祖武符刘景詹束龙叶幸司韶郜黎薄印宿白怀'
            '蒲台丛鄂索咸籍赖卓蔺屠蒙池乔阴胥能苍双闻莘党翟谭贡劳逄姬申扶堵冉宰郦雍却'
            '璩桑桂濮牛寿通边扈燕冀郏浦尚农温别庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈'
            '廖庾终暨居衡步都耿满弘匡国文寇广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾敖融冷'
            '訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公')
        # （_SURNAME 见函数开头，供 ⑦ 裸人名与 ③ 人名尾部探针共用）
        _PATTERNS = [
            # ① 职务 + 2-4 字人名 + 表态（编造人名的高发形态）
            re.compile(r'([\u4e00-\u9fa5]{2,12}' + _ROLE + r')([\u4e00-\u9fa5]{2,4})\s*' + _VERB),
            # ② 2-4 字人名 + 职务 + 表态
            re.compile(r'([\u4e00-\u9fa5]{2,4}' + _ROLE + r')\s*' + _VERB),
            # ③ 无名人名、纯职务 + 表态
            re.compile(r'([\u4e00-\u9fa5]{4,16}' + _ROLE + r')\s*' + _VERB),
            # ④ 机构 + 表态（实测 1202-13「湛江市人社局表示」、1201-9「虹口区人力资源和社会保障局表示」
            #    都是编的：原文只有"区人社局"，全称是模型自己补的）
            re.compile(r'([\u4e00-\u9fa5]{3,20}?(?:人社局|人社局|社保局|教育局|财政厅|'
                       r'和?社会?保障局|人力资源.{0,8}局|发展改革委|管委会|就业中心|'
                       r'人才中心|服务中心|工会|团委|协会|研究院|研究所))\s*' + _VERB),
        ]

        # 2026-12-03 补：从"职务片段"末尾剥出纯职务词，供"该职务是否真在原文出现"的邻近校验用。
        # 例：「西安网特约评论员」→「特约评论员」；「人社局局长」→「局长」。
        _ROLE_END = re.compile(_ROLE + r'$')

        def _role_near_person(src: str, person: str, role: str, win: int = 60) -> bool:
            """职务词是否真的出现在原文里「人名附近」（前后 win 字窗口）。

            2026-12-03 新增，配合模式①的加严判断用。
            为什么不能只看"人名在不在原文"：「陈相」在原文里可能只是个车间工人，
            摘要却写成"人社局局长陈相表示"——人名真、职务假，编辑读起来一样是编造。
            """
            for hit in re.finditer(re.escape(person), src or ''):
                lo = max(0, hit.start() - win)
                if role in src[lo:hit.end() + win]:
                    return True
            return False

        def _person_speaks(src: str, person: str, win: int = 30) -> bool:
            """该人名在原文里是否**真的在表态**（名字后面接着表态动词）。

            2026-12-03 新增。起因是一次实打实的误判（语料 1052/1087 条）：
            摘要写「首都经济贸易大学劳动经济学院教授姜全保指出…」，原文是
            「姜全保对《财经》表示…」「姜全保分析…」「姜全保判断…」——
            人真、表态真，只是原文没在同一句里给职务。只靠"职务词要在人名附近"
            会把这种正常稿子判成编造，逼系统白重写一遍。
            判据修正为贴近"编造发言人"的定义：**这个人在原文里根本没说过话**才算编造。
            对照：「陈相是车间的一名普通工人，负责装配」——名字后面没有任何表态动词 → 拦。
            """
            for hit in re.finditer(re.escape(person), src or ''):
                if re.search(_VERB, src[hit.end():hit.end() + win]):
                    return True
            return False

        missing = []
        # ⑤ 模糊主语 + 表态（2026-12-02 补：正则拦住具体人名后，模型改用"XX专家表示"
        #    "国家公务员局表示"这类无法验证的模糊主语规避。实测 v6 残余 7 处多是这种。）
        #    判据：主语是"机构/单位 + 专家/负责人/工作人员"或纯机构名，但原文没有该机构+表态的组合。
        _VAGUE_RE = re.compile(
            r'([\u4e00-\u9fa5]{2,20}?(?:专家|学者|人士|工作人员|有关负责人|相关负责人|'
            r'业内人士|观察人士))\s*' + _VERB)
        for m in _VAGUE_RE.finditer(summary):
            subj = m.group(1)
            org = re.sub(r'(专家|学者|人士|工作人员|有关负责人|相关负责人|业内人士|观察人士)$', '', subj)
            if len(org) < 3:
                continue
            # 判据：原文里该机构后面必须真的跟过表态动词（允许中间夹 ≤30 字）
            if org in source:
                _pos = source.find(org)
                _win = source[_pos:_pos + len(org) + 40]
                if not re.search(_VERB, _win):
                    missing.append(subj)   # 机构真、表态假
            else:
                missing.append(subj)       # 机构都是编的

        # ⑤b 裸泛指主语 + 表态（2026-12-02 补）：正则 ⑤ 要求"专家"前有 2-20 个汉字，
        #    所以句首光秃秃的「专家指出，…」抓不到。实测 v3-30 就是这种：
        #    写"专家指出，实习的核心价值在于提高能力"，原文根本没提任何专家。
        #    判据最简：摘要出现裸的「专家/业内人士/有关负责人 + 表态动词」，
        #    而**原文里根本没有"专家"二字** → 确定是编的。
        for m in re.finditer(
                r'(?:^|[。；，])\s*(专家|业内人士|有关负责人|相关负责人|业内人士|观察人士)\s*' + _VERB,
                summary):
            subj = m.group(1)
            if subj not in source:
                missing.append(subj)

        # ⑤c 具名表态被降级为泛指（2026-12-02 补，实测 v3-06/25 残留）：
        #    原文明写「高艳指出」「张进建议」，摘要却写「专家建议」「专家强调」——
        #    事实是真的，但归属是假的（谁说的变成"专家"），编辑标准 0/30 这么写。
        #    判据：摘要用了裸泛指主语 + 表态，而**原文里有具名主体在表态**
        #    → 该写名字，不许降级成"专家"。
        _NAMED_SPEAKER_RE = re.compile(
            r'([\u4e00-\u9fa5]{2,4}(?:教授|主任|局长|院长|律师|博士|老师|经理|总监|委员|专家))'
            r'\s*(?:表示|指出|认为|强调|建议|提出|介绍|分析|提醒)')
        _has_named = bool(_NAMED_SPEAKER_RE.search(source))
        if _has_named:
            for m in re.finditer(
                    r'(?:^|[。；，])\s*(专家|业内人士|有关负责人|相关负责人|观察人士|学校负责人|学院负责人)'
                    r'\s*' + _VERB, summary):
                subj = m.group(1)
                if subj not in missing:
                    missing.append(f'{subj}(原文有具名发言人，应写名字)')

        for idx, pat in enumerate(_PATTERNS):
            for m in pat.finditer(summary):
                if idx == 0:
                    role_part, person = m.group(1), m.group(2)
                    # 2026-12-03 补：`{2,4}` 贪婪会把"等"字吞进人名。
                    # 实测 840/527 条：「…院长王健等建议」→ person 变成「王健等」，
                    # 原文只有「王健」→ 判成编造。真实稿子里"某某等"是极常见的合写方式，
                    # 剥掉尾部"等/等人/等一行"再比对。
                    person = re.sub(r'等(人|一行)?$', '', person)
                    if len(person) < 2:
                        continue
                    # 人名必须在原文出现（这是编造的核心判据）
                    if person not in source:
                        missing.append(f'{role_part}{person}')
                        continue
                    # 2026-12-03 加严：人名出现在原文 ≠ 没编造，职务也是编造对象。
                    # 实测案例：「西安网特约评论员陈相认为…」，原文只有「陈相」（是车间工人），
                    # 这里原本只看人名在不在原文，人名一在就整条放行，"特约评论员"这个职务是凭空补的。
                    # 判据：该职务词必须出现在原文里**人名附近**（前后 60 字窗口），
                    # 否则视为"职务编造"——人名真、职务假，同样是编造发言人。
                    # 2026-12-03 二次修正（第一次加严在这里误伤了 2 条真实稿子）：
                    #   语料 1052/1087 条摘要写「首都经济贸易大学劳动经济学院教授姜全保指出…」，
                    #   原文是「姜全保对《财经》表示…」「姜全保分析…」——人真、表态真，
                    #   只是原文没在同一句里给职务。若只卡"职务词要在人名附近"，这种正常稿会被判编造、
                    #   白重写一遍还改坏内容。所以补一条豁免：**只要此人在原文里确实在表态
                    #   （名字后面 30 字内接着表态动词），就认它是真实发言人**，职务写法差异不追究。
                    #   对照「陈相是车间的一名普通工人，负责装配」——名字后面没有表态动词 → 照拦。
                    _role_tok = _ROLE_END.search(role_part)
                    if (_role_tok
                            and not _role_near_person(source, person, _role_tok.group(0))
                            and not _person_speaks(source, person)):
                        missing.append(f'{role_part}{person}(原文无此职务)')
                    continue
                subj = re.sub(r'^(据|另|该|此|其中|同时)', '', m.group(1))
                if len(subj) < 2:
                    continue
                if subj not in source:
                    # 2026-12-03 修：原来直接拿 subj 末 4 字当"核心"去原文里找，
                    # 末 4 字往往就是职务词本身，只要原文出现该职务词就整条放行。
                    # 实测漏网：「陈相特约评论员认为」+ 原文只写了「本报特约评论员」，
                    # core 取到「约评论员」命中原文 → 陈相这个编造人名被放过。
                    # 改为：先剥出职务词，剩下的部分（人名）必须自己也在原文里。
                    # 注意：只有**确实以职务词结尾**的片段才做这层加严；④机构类
                    # （如「芜湖市人社局」）末尾不是职务词，仍走下面的 core 兜底，
                    # 否则会把"原文写的是市人社局、摘要写成芜湖市人社局"这类正常全称当编造。
                    _rm = _ROLE_END.search(subj)
                    if _rm:
                        _name = subj[:_rm.start()]
                        # 2026-12-03 二次修正，两条实测误报都出在这里：
                        #  (a) 183 条：摘要「某校园招聘负责人表示」，原文「校园招聘负责人表示」——
                        #      只多了个"某"字，先剥掉指代前缀再比。
                        #  (b) 1057 条：正则把动词一起吞进来，subj 成了
                        #      「医院人事科工作人员回应海峡都市报记者」，实体本身在原文里。
                        #      故只比**前缀**（前 4 字），别拿整段去要求一字不差。
                        _name = re.sub(r'^(某|该|本|此|上述|有关|相关|其他|部分)', '', _name)
                        if len(_name) >= 2:
                            _probe = _name if len(_name) <= 4 else _name[:4]
                            # 尾部 2 字 = 真正的人名（③ 形态下 _name 是"机构+人名"，
                            # 如「南方科技大学刘绪」，前缀是机构、尾巴才是人）。
                            # 实测 149 条就是靠这一条救回来的：原文只写「刘绪认为」，
                            # 摘要写「南方科技大学刘绪副教授认为」，机构+人名整串查不到，
                            # 但人确实在原文里。
                            # 必须卡"首字是姓氏"，否则「…国际大学负责人」的尾巴「大学」
                            # 在任何一篇稿子里都能命中，等于把闸门拆了（627 条实测就是这种）。
                            _tail = _name[-2:]
                            _tail_ok = _tail[0] in _SURNAME and _tail in source
                            if (_name not in source and _probe not in source
                                    and not _tail_ok):
                                missing.append(subj)
                                continue
                            if _name in source or _probe in source:
                                continue
                            # 2026-12-03 补：人名/实体本身在原文里，就不该再走下面的 core 兜底。
                            # 实测 149 条（「南方科技大学刘绪副教授认为」，原文写「刘绪认为」）、
                            # 527 条（「…所长张男星等建议」）都是这样被误判的：人名真、只是职务
                            # 写法与原文不同，core 取到「绪副教授」查不到就报编造。
                            # 既然人名在原文，是否编造的问题已经回答了。
                            if _tail in source or _name in source:
                                continue
                    core = subj[-4:] if len(subj) > 4 else subj
                    if core not in source:
                        missing.append(subj)

        # 2026-12-03 结论：模式③（无人名的纯职务，如「人社局局长表示」）的 core[-4:] 兜底
        # **故意保持宽松，不收紧**。实测依据（真实语料 2274 条全量）：
        #   · 全部条目里，"subj 不在原文、靠 core 末 4 字兜底救回"的只有 2 条（0.09%），
        #     且这 2 条都是真实实体（183 条「某校园招聘负责人」= 原文「校园招聘负责人」；
        #     1057 条「医院人事科工作人员回应海峡都市报记者」= 原文同句）。
        #   · 也就是说收紧它换不来任何漏网修复，只会凭空多拦 2 条真稿子。
        #   · 而"区人社局"升格成"市人社局"这类全称差异在报道里非常常见，正是 core 兜底要放过的。
        # 结论：这一形态留白。要抓它就得上"机构层级是否被升格"的专门判断，收益不抵误伤。
        #
        # 另外两个形态也**明确不做**（覆盖成本远高于收益）：
        #   ① 少数姓氏/外籍译名的裸人名（如「亚历山大」）：⑦ 的百家姓表覆盖不到，
        #      要补就得上海量姓氏表+译名规则，而 ⑦ 已经覆盖了绝大多数中文署名，边际收益极低。
        #   ② ⑦ 的尾部字漏判：为避免「苏州还」「房山区」这类误报，⑦ 排除了以
        #      中/方/和/州/区 等字结尾的词，代价是「王中」「李方」这类真名会漏。
        #      这是刻意的取舍——误拦要付"白重写一遍"的实钱，漏放只是少抓一条，宁缺勿滥。

        # ⑥ 句首/段首的「职务 + 人名 + 表态」（2026-12-03 补，用户实测漏网的另一半原因）
        #    ①②③ 三个模式都要求职务词**前面还有 2-16 个字**（如「西安网」+「特约评论员」），
        #    所以职务词正好落在句首时全部落空：
        #      ·「记者王五指出…」「编辑李四表示…」——职务在句首、前面 0 字，任何模式都不匹配；
        #      ·「专栏作家赵六认为…」——同理，直接放行（实测已复现）。
        #    「特约评论员陈相认为」当初能被①抓到，其实纯属巧合：{2,12} 吃掉了职务词自己的
        #    「特约」两字，把「评论员」当成了职务词。2 字/4 字职务在句首就没这个巧合了。
        #    所以这里补一条**边界锚定**的模式：句首或标点后紧跟职务词。
        #    负向先行 (?!VERB) 是为了避开「律师建议主动说明」这类"职务直接接动词"的句子
        #    （那里根本没有名字，别把「建议主动」当成人名 → 实测 1573 号语料就是这句）。
        _ROLE_LEAD_RE = re.compile(
            r'(?:^|[。；：！？])\s*(' + _ROLE + r')(?!' + _VERB + r')'
            r'([\u4e00-\u9fa5]{2,4}?)\s*' + _VERB)
        for m in _ROLE_LEAD_RE.finditer(summary):
            role, person = m.group(1), m.group(2)
            if person not in source:
                missing.append(f'{role}{person}')

        # ⑦ 无职务的裸人名 + 表态（2026-12-03 补）：模型发现带职务会被抓，就干脆不写职务，
        #    直接「陈相认为，政策很好」。这类在 ①②③⑥ 里一条都命中不了（前面没有职务词）。
        #    判据收紧到最不容易误报的三条：①句首/标点后 ②2-3 字且首字是常见姓氏
        #    ③该词在原文里根本没出现。真实语料 2274 条实测只命中 3 条（0.13%），
        #    且 3 条都是真名字（熊丙奇），原文确实查无此人 —— 不是误报。
        # （_SURNAME 见函数开头）
        # 这几个是"首字像姓氏但其实不是人名"的常见词，先排掉，避免误报
        _BARE_STOP = {'任何', '如何', '何时', '何况', '目前', '果然',
                      '文章', '报道', '报告', '数据', '本文', '全文', '报纸'}
        # 地名用字 / 虚词尾字：真实语料实测的误报是「苏州还」「房山区」「文章」三种，
        # 分别靠"含地名用字"和"以虚词结尾"两道闸排掉（「文章」靠上面的停用词表）。
        _PLACE_CHARS = '省市区县州府镇乡村岛路街道族盟旗'
        _BARE_TAIL = '还也又已将仍都就是的了在和与及或等中后前上下内外间时方面'
        _BARE_NAME_RE = re.compile(
            r'(?:^|[。；：！？])\s*([\u4e00-\u9fa5]{2,3}?)\s*' + _VERB)
        for m in _BARE_NAME_RE.finditer(summary):
            person = m.group(1)
            if person in _BARE_STOP:
                continue
            if any(ch in _PLACE_CHARS for ch in person):
                continue
            if person[-1] in _BARE_TAIL:
                continue
            if person[0] not in _SURNAME:
                continue
            if person not in source:
                missing.append(f'{person}(原文无此人)')

        # ⑧ 职务 + 人名 + 「在…」修饰语 + 表态（2026-12-03 补，team-lead 指出的未覆盖形态②）
        #    ①②⑥ 都要求"职务+人名"后面**紧跟**表态动词，中间一夹修饰语就全落空：
        #    实测 1101 条「中央社会工作部副部长赵世堂在国新办发布会上表示」、
        #    1311 条「华为监事会主席郭平在与新员工座谈时表示」、
        #    3188 条「人社部副部长俞家栋在国新办举行的新闻发布会上介绍」——
        #    这三条原文都有其人，所以加上这条模式在真实语料上**一条也不会多拦**（0 误伤），
        #    纯粹是堵住"编造的人名恰好写在这种句式里"这个盲区。
        #    以「在」为锚是刻意的：真实语料里这种句式 100% 带「在…时/会上/发布会上」，
        #    锚死「在」比放开成任意 1-12 字精确得多（放开会把「教授张三指出」误当新形态）。
        #    负向先行 (?<!副) 防重复命中：否则「副部长赵世堂」会被再匹配一次成「部长赵世堂」。
        _ROLE_GAP_RE = re.compile(
            r'(?<!副)(' + _ROLE + r')([\u4e00-\u9fa5]{2,4}?)在[\u4e00-\u9fa5]{0,12}?'
            + _VERB)
        for m in _ROLE_GAP_RE.finditer(summary):
            role, person = m.group(1), m.group(2)
            person = re.sub(r'等(人|一行)?$', '', person)
            if len(person) < 2:
                continue
            if person not in source:
                missing.append(f'{role}{person}')
                continue
            if (not _role_near_person(source, person, role)
                    and not _person_speaks(source, person)):
                missing.append(f'{role}{person}(原文无此职务)')

        if not missing:
            return [], ''

        uniq = list(dict.fromkeys(missing))
        reason = (
            "【系统纠错-事实核查】你上次的输出里出现了原文中**根本不存在**的发言人/职务："
            + "、".join(f"「{x}」" for x in uniq[:5])
            + "。这是编造，必须删掉。\n"
            "规则：**只能写原文里明确出现的发声者**。原文没有专家/负责人表态时，"
            "就不写「某某表示」，也不要自己造职务或姓名补位。请只保留原文有依据的内容重新生成。")
        return uniq, reason

    def _check_length_overflow(cls, summary: str, hi: int, lo: int = 0):
        """生成后校验：摘要是否过长。**不截断，改为让模型自己收紧重写。**

        为什么不用硬截断（2026-11-30 用户裁决）：硬上限会把「该写到的内容」直接砍掉，
        长文被过短压缩。收紧重写 = 与偏短补足对称的一对：偏短让它补足实质信息，
        过长让它删掉可删的细节（场景、修饰、次要举例），**核心事实与判断必须保留**。
        重写一次后仍超长就放行——宁可稍长，不可丢信息。

        hi ＝ 该档真实分布 P75（2026-12-03 从 P75×1.15 收窄到 P75）。
        lo ＝ 该档真实分布 P25（2026-12-03 新增，默认 0＝只给上限，旧行为不变）。
             为什么要下界：原来提示词只说"约 {cap} 字""删到够为止"，模型没有停手点，
             实测 v4-001 目标 243、实际删到 178（多删 65 字）——过冲会连带删掉编辑想留的事实，
             这是"纠错后完整度下降"的直接嫌疑。加了 {lo} 字这条下界后，
             模型知道"删到 {cap} 以内就停"，不必把整段内容削到最省。

        ⛔ **不要给这里加"新稿跌破 P25 就弃用、保留原稿"这类规则**（2026-12-03 用户裁决，
        理由已用数据否掉，别再提）：
          · 原怀疑"过删→完整度下降"，四维评分实测否定：lenproof（含重写）完整均分 0.933，
            旧版 v4main 仅 0.800；3 条触发项逐条比是 +0.33/0/0，**0 条下降**。
          · 更长反而更差：v4-001 旧版 218 字漏掉「招聘会 506 场/岗位 23.42 万个」整句，
            重写后的 178 字版本三句全覆盖——长度与完整度在此**负相关**。
          · 所以"弃用短稿、保住长稿"等于主动退回更差的状态。
        """
        try:
            cap = int(hi)
        except Exception:
            return False, ''
        if cap < 100:
            return False, ''
        # 2026-12-03 加：下界只在下界确实小于上限时生效，否则退化成旧行为（只给上限）
        try:
            floor = int(lo or 0)
        except Exception:
            floor = 0
        if floor <= 0 or floor >= cap:
            floor = 0
        n = len(re.sub(r'[^\u4e00-龥]', '', summary or ''))
        if n <= cap:
            return False, ''
        _span = f"{floor}~{cap} 字" if floor else f"约 {cap} 字"
        _bound = (f"⚠️ **删到 {cap} 字以内就停**，不要删到远低于 {floor} 字——低于 {floor} 字"
                  f"说明该留的事实也被删了。句数保持与原摘要相当，"
                  f"**不要为了凑到某个字数，把完整的一句事实也删掉**。\n") if floor else ''
        # 2026-12-03 加「超量提示」：只给区间/停手线还不够，模型不知道"要删多少"才安全。
        # 把超出量算成具体数字写在提示里（"只超出 30 字，删 1~2 句就够"），
        # 目的是把跌幅从实测的 -62/-121 收到 20~40 字，避免整段重写连带删掉事实。
        # ⚠️ 实测结论（2026-12-03，3 条手工草稿，别再指望靠改词把跌幅控准）：
        #   超 41 字 → 降 58；超 41 字 → 降 76；超 107 字 → 降 187（正好落到 P25 线上）。
        #   模型把提示里的两个数字当**锚点**：超得少就落上界附近，超得多就直接落下界。
        #   换句话说它把"字数"当目标函数在解，不是判断"这句能不能删"——加词/换措辞无效。
        #   要精确控幅只能靠确定性规则或指定删除位，不是这个提示词能解决的。保留现状。
        _excess = max(1, n - cap)
        return True, (f"【系统纠错-字数偏长】当前摘要 {n} 字，超出该类简报常见区间（{_span}）。\n"
                      f"本条只超出 {_excess} 字，删 1~2 句就够，不要整段重写。\n"
                      + _bound +
                      f"请按下面的**顺序**删（不是「收紧」，是**整句删掉**）：\n"
                      f"① 先删**纯程序性收尾句**——整句只是「下一步将…」「会议结束」「案件正在办理」"
                      f"这类**不含任何判断和事实**的句子；\n"
                      f"　 ⚠️ **不要删含价值判断/政策主张的末句**（「应当」「须」后面跟着的是"
                      f"作者的判断或政策要求时，那是要留的落点），只删只讲下一步动作、没有内容的。\n"
                      f"② 再删执行参数句：含「每月/每年/最长/不超过/按…核发/比例/时长/标准/另外」的句子"
                      f"——岗位怎么运转、补贴怎么算，编辑不写；\n"
                      f"③ 同一句里已经有规模数字（多少岗位/多少人/多少万元）时，删掉其余的行情数字"
                      f"（同比增速、薪酬区间、排名占比）；\n"
                      f"④ 删掉**岗位职责/业务描述**：含「协助开展…」「负责…」「专注于…」「重点服务…等群体」的句子"
                      f"——「这个岗位具体干什么活」编辑不写（1500 条真实日报里这类只有 13 处，且多在引语里）；\n"
                      f"⑤ 仍超长：把并列的做法合并成一句写共性，不再逐条列。\n"
                      f"⚠️ 只保留这三样：**做了什么事 + 规模或成效 + 为什么重要**。"
                      f"重写后仍是一段式，开头仍是完整来源表述，不许缩成一句话。")

    @staticmethod
    def _extract_topic_anchor(content: str, title: str, max_anchors: int = 5,
                              title_only: bool = False):
        """从原文标题与正文轻量抽取核心主旨锚点（规则版，不调 LLM）。

        用途：生成前把本篇真实核心主旨钉死，强制模型围绕它写，
        防止长文分块失锚、或回落到语料里最常见的『技能型大学/职业教育』范式去编。
        返回 3-5 个锚点字符串（引号关键词 / 标题实体 / 数字单位 / 正文高频实词）。
        """
        text = ((title or '').strip() if title_only
                else f"{(title or '').strip()}\n{(content or '').strip()}")
        anchors = []
        seen = set()

        def add(w):
            w = (w or '').strip()
            if not w or w in seen or len(w) > 16:
                return
            if any(w in a for a in anchors):
                return
            seen.add(w)
            anchors.append(w)

        # ① 标题里的引号关键词
        for m in _QUOTE_ANCHOR_RE.findall(title or ''):
            add(m)
        # ② 标题里的实体（XX大学/XX局/XX公司…），排除噪声词
        if title:
            _pat = r'[\u4e00-\u9fa5A-Za-z0-9]{2,5}(?:' + '|'.join(_ENTITY_SUFFIX) + ')'
            for tok in re.findall(_pat, title):
                if _ENTITY_NOISE.search(tok):
                    continue
                add(tok)
        # ③ 数字单位
        for m in re.findall(
                r'\d+(?:\.\d+)?\s?(?:万元|亿元|万|亿|多名|余人|人|名|个|所|年|月|%|平方米|公里|小时|天)',
                text):
            if len(anchors) >= max_anchors:
                break
            add(m)
        # ④ 正文高频实词（出现 ≥2 次，排除停用词）
        if not title_only:
            from collections import Counter
            words = re.findall(r'[\u4e00-\u9fa5]{2,4}', text)
            cnt = Counter(w for w in words if w not in _ANCHOR_STOP)
            for w, c in cnt.most_common(60):
                if len(anchors) >= max_anchors:
                    break
                if c < 2:
                    continue
                add(w)
        return anchors[:max_anchors]

    @staticmethod
    def _check_topic_consistency(summary: str, anchor: list, title: str = '') -> tuple:
        """**已停用（2026-12-05）**，永远返回 (False, '')。

        ## 为什么停用

        原判据是 `t not in ' '.join(anchor)`——**拿自动抽取的锚点当"原文"**。
        而锚点里 62%（146/234）是纯数字/年份，根本不是"主旨词"。

        实测（红蓝辩论 + 我核过）：

        - **14 条命中，14 条误报**；
        - **v3-13**：标题本身写着「…行业产教融合共同体」，它报"原文未涉及产教融合"；
        - **v4h-16**：标题「建好更要用好国家产教融合创新平台」，同样被判串文；
        - **编辑标准摘要 21/182（11%）** 被判"串用他文主旨"。

        ## 为什么不删函数

        3 处调用点。本项目历史上批量删代码导致过"全批降级"事故
        （见 tests/api_surface.py 头部注释）。
        让它返回 (False, '') 是零风险下线方式。

        ## 那"主旨跑偏"谁管

        审稿的语义审判能直接判「这句原文无此意」——
        比"对不上自动抽的锚点"可靠，因为判据是原文本身。
        """
        return False, ''

    # 评述类「有无观点」的判定词表（类属性）。
    # ⚠️ 词表含「应/要/需」时必须做负向预查，否则会误杀「应届/应用/需求/重要」——
    # 这是 2026-11-30 审计出来的关键修正，勿删负向括号部分。
    _VIEWPOINT_VERBS = (
        '折射', '反映', '揭示', '暴露', '警示', '呼唤', '戳破', '意味着', '照见',
        '恰恰是', '实则', '背后是', '倒逼', '凸显', '昭示', '警醒', '动摇', '冲击',
        '瓦解', '消解', '才是', '不应', '不能', '本应', '当', '须', '更需', '还需',
        '值得警惕', '警惕', '戳中', '挣脱', '跳出', '破除', '弱化', '落到',
        '应当', '应该', '必须', '亟需', '亟须', '亟待', '需要',
        '关键在', '关键在于', '关键是', '首要在于', '其次是', '既是', '并非',
        '本质上是', '本质是', '根源在于', '根本在于', '核心在于', '重点在于',
        '唯有', '容不下', '不容', '理应', '切莫', '切勿', '不可', '不该',
        '就在于', '重在', '建议', '指出', '认为', '表示', '强调',
    )
    # ⚠️ 2026-12-01 修假阳性：原来 `要(?!重|求|主|…)` 的负向预查看的是"要"**后面**的字，
    # 而「重要」「主要」「只要」的"要"在**词尾**、后面无字 → 预查通过 → 全部误命中。
    # 同理 `应(?!…)` 误命中「适应」「响应」「反应」「效应」。
    # 这是**假阳性**（把无观点句当有观点句），方向安全（不漏判成误杀），但会让
    # "评述类有没有观点"的检测变松。补**前置**负向修掉。
    # 实测：修掉 7 个误命中（重要/主要/只要/适应/响应/反应/效应），
    # 6 个真论断句（折射/要完善/应加强/必须/亟需/需要）全部保持命中，
    # 对今天 10 条输出的判定结果零变化。25/26→26/26 测试通过。
    _VIEWPOINT_VERB_RE = re.compile(
        '|'.join(re.escape(v) for v in _VIEWPOINT_VERBS)
        + r'|(?<![响适反效供相])应(?!届|用|急|变|运|有|对|付|是|试|该)'
        + r'|(?<![重主只必紧显])要(?!重|求|主|必|素|摘|领|闻|届|用|是)'
        + r'|需(?!求|所)'
    )

    @staticmethod
    def _split_summary_sentences(summary: str) -> List[str]:
        """把摘要切成句（先按分号、再按句末标点），去掉空段。

        评述类"有没有观点""观点是不是只在末尾"这类判定都要先分句。
        原先 `_check_comment_viewpoint` 与 `_viewpoint_hint` 各写一遍同样的分句逻辑，
        抽成一处，避免两处将来改得不一致（2026-11-30）。
        """
        parts = []
        for seg in re.split(r'[；;]', summary or ''):
            parts.extend([p.strip() for p in re.split(r'[。！？!?\n]', seg) if p.strip()])
        return parts

    @classmethod
    def _check_comment_viewpoint(cls, summary: str, article_title: str,
                                 article_type: str) -> tuple:
        """**已停用（2026-12-05）**，永远返回 (False, '')。

        ## 为什么停用

        它靠 `_VIEWPOINT_VERBS` 论断动词表判断"评述类有没有观点"。
        实测（红蓝辩论 + 我核过）：

        - **19 条命中里只有 1 条是真的**（v3-24）；
        - **论断换个说法就落在表外**：v4-073「更是」、v4-075「透支」、
          v4-078「关键不在…而在」、v4-082「不是…而是」—— 全是真判断，全被判"没观点"；
        - **编辑标准摘要自己也有 3 条被判"无观点"**（v4-080/v4-089/v4h-28）——
          连编辑写的都不认，说明这个判据本身不成立。

        ## 那"评述类没有观点"谁管

        **审稿的第四问（反向核对）**：问「原文作者的核心论断在这条摘要里出现了吗」。
        注意方向：这里必须反过来问——
        「摘要→原文」查不出缺失（纯事实罗列的每句都能指到原文），
        「原文→摘要」才查得出。

        实测：v3-24 加上第四问后判出【缺失】，v4-073/105/v3-30 判"有观点"，4/4 正确。

        ## 保留函数体的原因

        3 处调用点。本项目历史上批量删除导致过"全批降级"，
        让它返回 False 是零风险下线方式。
        """
        return False, ''

    @classmethod
    def _viewpoint_hint(cls, summary: str, article_type: str) -> str:
        """「尾巴-only」结构提示（只提示，不重写）。

        判据：论断动词全篇只出现 1 次、且位于末句、且句子 ≥4 句
        → 可能是「事实铺垫 + 尾巴一句观点」的假评论结构，提示人工看一眼。
        ⚠️ 属结构判断（主观），按元规则不做硬闸，只作提示。
        """
        if article_type != '评述类' or not summary:
            return ''
        parts = cls._split_summary_sentences(summary)
        if len(parts) < 4:
            return ''
        hit_idx = [i for i, p in enumerate(parts) if cls._VIEWPOINT_VERB_RE.search(p)]
        if len(hit_idx) == 1 and hit_idx[0] == len(parts) - 1:
            return ('观点可能过于靠后：全篇只有末句出现论断表达，前面几句都是事实罗列，'
                    '读起来偏报道（仅供人工核对）。')
        return ''

    @classmethod
    def _build_summary_prompt(cls, material: str, style_analysis: str, topic: str,
                              news_source: str, article_type: str,
                              target_length: str, max_length: int,
                              article_title: str = "", is_points: bool = False,
                              format_spec: str = "", url: str = "",
                              comment_subtype: str = None,
                              summary_spec: str = "",
                              topic_anchor: list = None,
                              raw_content: str = "",
                              title_hint: str = "",
                              exclude_urls: set = None,
                              exclude_titles: set = None,
                              core_claim: str = "",
                              trim_hint: str = "") -> str:
        """构造摘要生成提示词（LLM 模式共用）。material 为原文或已提取的要点。

        raw_content：原始正文（长文分块时 material 是要点，观点句须从原文提取）。
        """
        # ── 精简模式（2026-12-02 落地）──
        # 实测依据：原提示词 11493 字（是原文的 5.9 倍），模型只能抓最显眼的人名/数字/名单，
        # 漏掉专家表态与机制做法。22 篇 A/B：精简版 14 篇改善、6 持平、2 判据偏差。
        # 典型：1201-28 基线写「恩斯特重申了数据并讨论了影响」（不说结论），
        #       精简版写出「恩斯特强调应优先降低青年失业率…建议年轻人与技术合作…」。
        # 开关：config.SLIM_PROMPT=1 启用（默认启用，可用环境变量回退）。
        if _use_slim_prompt():
            return cls._build_slim_prompt(
                material=material, news_source=news_source, article_type=article_type,
                max_length=max_length, article_title=article_title,
                raw_content=raw_content, is_points=is_points,
                core_claim=core_claim, trim_hint=trim_hint,
                target_length=target_length)

        # ══════════════════════════════════════════════════════════════
        # 以下是**长版提示词（备用路径，约 310 行）**，只在 SLIM_PROMPT=0 时执行。
        # 2026-12-05 处置：**保留，不删**。
        #
        # 为什么保留而不当死代码清掉（蓝队建议删，我否了）：
        #   ① 它是唯一能回退的完整提示词。删了之后 slim 出问题就没退路。
        #   ② 它含 `summary_spec` / `format_spec` / `feedback_rules` / `title_hint`
        #      这几块的注入逻辑——将来要把这些参数接回 slim 时，可以直接从这里搬。
        #   ③ 删 310 行代码的风险（本项目历史上的"全批降级"）大于收益。
        #
        # ⚠️ 但必须知道：**它现在的内容从未进过模型**，里面写的规则一律不生效。
        #   如果将来要改规则，改 `_build_slim_prompt`，不要改这里。
        # ══════════════════════════════════════════════════════════════
        # 字数建议区间（参考值，非硬性上限）——按原文长度估算。
        length_range = cls._length_range(raw_content or material or '', article_type)
        # 评述类细分：报刊 / 社交媒体。优先使用分类器显式传入的类型，
        # 未传入时按来源特征判定（避免仅用 '刊文' in 来源 这类不可靠字符串猜测）。
        if article_type == '评述类':
            if comment_subtype not in ('报刊', '社交媒体'):
                try:
                    from backend.classifier import _classify_comment_subtype
                    comment_subtype = _classify_comment_subtype(news_source)
                except Exception:
                    comment_subtype = '社交媒体'
            article_type_llm = "评论类-报刊" if comment_subtype == '报刊' else "评论类-社交媒体"
        else:
            article_type_llm = "事件类"

        enhanced = style_analysis or ""
        prompt = f"""请根据以下范文的行文逻辑与语言风格，为这篇新闻撰写摘要与标题（标题须按下方「标题规则」从【新闻原文】重新组织为【主体：事件】格式，不得照抄原始标题）。
（重要：下方范文仅用于学习「行文逻辑与语言风格」，不要照搬其版式、字体或换行；报告的固定格式以本提示词「固定报告格式」一节为准。）

【范文风格分析】
{enhanced}

【舆情监控领域（仅背景上下文，不代表本篇主旨）】{topic}
【新闻来源】{news_source}
【文章类型】{article_type_llm}
**重要说明**：
- 评论类-报刊：标题用【XX刊文：...】格式，来源表述用"据XX刊文称"
- 评论类-社交媒体：标题用【XX评述：...】格式，来源表述用"据XX发表评论性文章称"
- 事件类：标题用【省级行政区：...】或【主体：...】格式，来源表述用"据XX报道"

【标题规则（最高优先级，标题格式与真实舆情日报完全一致，必须严格执行）】
{title_hint}
标题 = 【主体前缀】+【原始标题原文】。**事件部分必须逐字沿用【原始标题】，一个字都不得改写、
不得精简、不得另起**，你只在前面补一个"主体前缀"：
1. 报道类（事件类）→【主体：原始标题】
   · 主体 = 本条新闻的归属主体，按以下优先级择一（必须出自【新闻原文】，不得臆造、不得张冠李戴）：
     ① 事件发生地的省级行政区（如「湖南」「辽宁」「重庆」「天津」「江苏」）；
     ② 事件主体机构（如「清华大学」「上海纽约大学」「中国经济网」）；
     ③ 事件中的核心人物（如「黄仁勋」）；
     ④ 报道媒体（如「日媒」）。
   · 若原文确实无法确定任何主体，则**不加前缀**，直接输出【原始标题】原文。
2. 评述类 →【媒体名评述：原始标题】或【媒体名刊文：原始标题】（报刊类用「刊文」，社交媒体/新媒体用「评述」）
   · 媒体名 = 【新闻来源】所给的来源媒体名（只写媒体名，不写「头条号/公众号」等平台前缀）；
   · 事件部分沿用【原始标题】原文——原文标题承载的核心论断（如「戳破了就业市场的履历洁癖」）必须原样保留。
3. 标题中不得重复摘要正文里的句子；【】由你在 title 字段内自行包裹。

【当前真实日期】{datetime.now().strftime('%Y年%m月%d日')}（模型须以此为准，不得自行假定其他年份）。
【忠实原文硬性约束】（适用于所有类型，最高优先级）
- 仅可使用【新闻原文】明示的事实、数据、人物、时间、机构；不得推断、补充、引申或生成原文没有的内容；信息不足时宁可省略，绝不杜撰。
- 文中所有年份、日期必须与【新闻原文】逐字一致；原文未明确写出的年份一律不得写入。
- 绝对禁止写出早于当前日期的「预计 / 将 / 到 / 目标 / 计划」类未来表述（例如『预计到2025年』——2025年已是过去，此类写法必为编造错误）；涉及未来时间必须原文确有对应表述，否则宁可省略该时间状语。
- 主旨守恒：本篇标题与摘要的【主旨】必须严格以【新闻原文】内容为准，不得因「舆情监控领域」或任何外部主题而将原文改写成其他主题（如原文讲暑期实践/实习/暑期工/职业试错，则摘要就写暑期实践，不得改写成就业/高质量就业/找工作；原文未出现的「高质量就业」「稳就业」等政策性表述一律禁止自行添加）。
- 若【新闻原文】明显为空、过短（少于30字）或仅为网页导航/菜单/评论等无关文本，请直接说明「原文内容不足，无法生成」，不要编造任何内容，也不要用「据XX报道」等来源表述去虚构事件。
"""
        # 摘要写作规范（用户对照「原文↔摘要」提炼，最高优先级，覆盖下方其他写作细则）
        if summary_spec:
            prompt += (
                "\n## 〇、摘要写作规范（最高优先级·覆盖下方一切写作细则）\n"
                "以下规范由人工对照「原文与摘要」逐篇提炼，是你撰写摘要的最高准则；"
                "若与下方其他要求冲突，一律以本规范为准。请严格按其「必保留 / 必删减 / "
                "报道类写法 / 评述类写法 / 防幻觉清单」执行。\n"
                + summary_spec + "\n"
            )

        # —— 主旨锚定（生成前强制，防长文失锚 / 串文）——
        if topic_anchor:
            anchor_md = "\n".join(f"  · {a}" for a in topic_anchor)
            prompt += (
                "\n【主旨锚定（最高优先级·生成前强制）】\n"
                "本篇摘要必须严格围绕【新闻原文】的核心主旨展开。经对原文标题与正文抽取，"
                "本篇核心主旨锚点如下，摘要的每一句话都必须能在【新闻原文】中找到对应：\n"
                f"{anchor_md}\n"
                "【硬性约束】严禁将主旨偏离或偷换成其它主题；尤其不得把本文主旨替换成"
                "系统语料中常见的『技能型大学/职业教育/产教融合』等无关主题；"
                "若某主题未在【新闻原文】出现，摘要中绝不可出现该主题。\n"
            )

        if is_points:
            # 2026-12-04 修（三份外部诊断共同指认，实测核实后确认）：
            # 原文写的是「必须保留原文全部数字、人物、机构、时间、地点，不得遗漏关键要点」。
            # 这条与编辑的真实行为**直接冲突**，而且是算术上做不到的：
            #   · 长文原文中位 1681 字，含约 14 个数字 + 8 个机构名，
            #     而编辑摘要只有 188 字（压缩比 11%）。
            #     要在 188 字里保留 22 个实体 = 每 8.5 字一个实体，物理不可能。
            #   · 实测编辑的真实保留率：数字 43.8%（报道）/ 9.3%（评述）。
            # 模型面对「全部保留」和「压到 200 字」只能二选一 —— 它选择了写长。
            # 这就是系统比编辑稳定长 40~70 字、而不是"模型啰嗦"的真正原因。
            # 注意：本条只改**写作层的喂料口径**；map 阶段同款条款已于 2026-12-02 改过
            #（见 _map_extract_points 的注释），此处是它的残留同构条款。
            prompt += (f"\n【已提取的多段要点（请据此整合为一篇一段式摘要，勿新增未提及事实）】\n"
                       f"【取舍口径】原文实体远多于摘要容量（典型 14 个数字 + 8 个机构 → 188 字），"
                       f"**不要试图全部保留**。只留承载结论的那几个：\n"
                       f"  · 数字：只留能证明「这件事有多大/多快/多有效」的 2~3 个；\n"
                       f"  · 机构：同一件事涉及多个部门的，按编辑习惯压成「多部门」「相关部门」；\n"
                       f"  · 姓名职务：只有表态本身就是新闻时才留具体人名，其余不写；\n"
                       f"  · 时间：留一个能定位事件的时间点即可。\n"
                       f"【必须保留的】原文的核心结论、判断、做法名称（用原文叫法）——这些比数字重要。\n"
                       f"{material}\n")
        else:
            if article_title:
                prompt += f"【原始标题】{article_title}\n"
            if url:
                prompt += f"【原文URL】{url}\n"
            prompt += f"【新闻原文】\n{material}\n"

        # ⚠️ 重心判定条款：2026-12-02 试过「按正文篇幅比例写」，实测 5 篇真实路径：
        #    760 改善（日本内容回到主体），但 3060/3010/1185/3160 全部退步——
        #    3060 多写编辑砍掉的个案、3010 变成"首先其次"列点、3160 评述被写成事件报道。
        #    净效果 = 治1篇伤3篇，已回滚。教训：粗放的"按篇幅"判据会同时放大该压缩的个案与并列做法。
        #    若要再做，必须先有"标题主客是否倒置"的可靠检测，只对倒置篇目生效。

        # 原文版式语义说明（2026-12-02 落地）
        # 依据：实测 1202-1 等篇，原文是小标题式排版——
        #   小标题「规范算法劳动规则，提升劳动规则透明度和公平性。」
        #   其下正文「落实算法取中原则、赋予工会监督和算法合理性审查权限、严禁诱导注册个体工商户…」
        # 模型逐字抄了小标题，把下面的具体内容全部当"展开说明"删掉了。
        # 这不是"不敢写具体"，是不知道原文的小标题是个分类标签。故告知版式事实，不提要求。
        prompt += (
            "\n【原文的写法（读之前先知道这个）】\n"
            "这类评论/报道常这样组织一段话：**先一句概括主题的短句，紧接着一句具体做法**。例如原文写：\n"
            "　「规范算法劳动规则，提升劳动规则透明度和公平性。围绕任务分配、绩效考核、劳动报酬等核心环节，"
            "落实算法取中原则，明确用工主体的解释义务，赋予工会监督和政府部门算法合理性审查权限。」\n"
            "第一句是**主题**，第二句才是**这篇稿子真正的信息**（具体怎么做）。\n"
            "**摘要要写的是第二句里的具体做法，不是第一句的主题概括。**\n"
            "如果只抄了「规范算法劳动规则，提升透明度和公平性」这类主题句、把后面紧跟着的具体做法"
            "（算法取中原则、工会监督权、算法审查权限、严禁诱导注册个体工商户、职业伤害保障扩面）"
            "当成'展开说明'删掉，读者就只知道'要规范'，不知道'怎么规范'——这等于没写。\n"
            "同理，原文末尾的署名行、作者身份、备案信息、相关推荐、版面目录，都不属于正文，不要写。\n"
        )

        # 文章类型专属护栏
        if article_type == '评述类':
            prompt += (
                "\n【类型要求·评述类（最高优先级）】本文是评述/评论类，摘要必须是「论点主导」的评论，"
                "绝非事实罗列或事件报道。硬性要求：\n"
                "⓿ **取舍第一原则（凌驾下面所有条目）：论据让位于判断。** 原文里的历史沿革、"
                "研究数据、案例经过、专家例证——这些通常只是**论据**，只用于支撑，不展开叙述；"
                "摘要要写的是**从论据里提炼出的判断与主张**。典型错误：原文讲「1770-1910年工业革命"
                "工人工资停滞」是用来支撑「AI会加剧收入分化」这个判断的论据，摘要该写判断，"
                "不该复述工业革命。同理，事实、数据、专家原话最多占全文 1-3 句，"
                "其余篇幅必须留给判断句与主张句。\n"
                "⚠️ **但有一种例外：当个案本身就是要评论的事实时，必须写。**（2026-12-02 依据编辑实测校准）"
                "如果某个具体人/机构的遭遇正是这篇文章要评论的对象或核心论据的硬证据，砍掉它判断就悬空了，"
                "必须保留并给足分量。例：评格力技校开学时，编辑保留「湖南中考620分考生放弃普高重点班」"
                "「吉利从高中毕业生遴选19人」「TCL特招AI原生工程师」三个具名个案——因为它们本身就是"
                "「企业亲自下场抢人」这个判断的铁证。**判据：删掉这个个案，你的判断还站得住吗？"
                "站得住→删或概括；站不住→留并展开。**\n"
                "⚠️ **但判断必须是原文的判断，不能是空泛套话**：提炼时要贴着原文的立场与依据，"
                "**严禁用「具有重要意义」「需要引起重视」「应加强引导」这类通用空话来充数**，"
                "也不得把原文没有的观点安到作者或专家头上。\n"
                "① 开篇据{src}发表评论性文章称（或刊文称），随后先给【现象/事实引子（1-2句）】"
                "或【作者总判断】起手（真实日报评述类 68% 是先给现象、13% 是直接下判断；"
                "**禁止用口号式收束句起手**，如「必须…」「势在必行…」开头是错的）；\n"
                "   · 现象引子要写成「现象 + 转折」的句子，如「近年来我国职业教育在产教融合方面取得显著成效，"
                "**但**大部分产教融合仍以高校为中心，未能充分对接产业逻辑」——"
                "既有事实、又有张力，随后才好引出论断；\n"
                "② 事实只做『引子』：原文中的事件经过、数据、政策，**合计最多 1-2 句**带过即可，"
                "绝不可用分号把一堆事实/数据/政策硬拼成主体（这是新闻报道写法，严禁）；\n"
                "③ 主体用【论断动词】串联作者的分论点骨架——如『折射出/反映出/揭示/意味着/呼唤/警示/"
                "戳破/凸显/恰恰说明』等，让每一句都表达作者的判断或态度，而非中立陈述；\n"
                "④ **总判断取自原文开篇处的判断句，不是原文末尾的建议句**——"
                "原文最后那句「为此建议实施…」是建议段，属分论点之一，不能当开篇总判断；\n"
                "⑤ **分论点必须填『主张/做法』（该做什么、该改变什么），不得填『状态描述』"
                "（现在是什么样）**：✅「建立红黄绿专业预警与动态退出机制，刚性去产能」"
                "❌「学科专业产能与产业需求严重脱节，部分毕业生面临毕业即失业风险」——"
                "后者是把现象复述一遍，等于没评述；\n"
                "⑥ 每个分论点都要带原文的**具体支撑**（机制/举措/例证/目标，如原文的"
                "「红黄绿预警」「秦云就业监测」「工程师学院」「双导师+项目制」「就业实训金」"
                "「打通最后一公里」），**严禁把原文做法压缩成几个标签短语了事**"
                "（❌「通过建立…机制、深化…对接、改革…体系等措施」这种空壳）；\n"
                "⑦ **严禁照搬原文『一是/二是/三是』的序号结构去罗列现象**——"
                "原文的序号是问题/建议的目录，不是评述的分论点；\n"
                "⑧ 仅可转述【新闻原文】中人物/作者明确说出的观点、判断与数据，所引事实须来自原文，不得杜撰；\n"
                "⑨ 禁止在原文论述之外另起宏观政策建议、官方呼吁或总结性对策"
                "（例『应重点关注XX』『应对XX挑战』『不容忽视』『尤为关键』『把XX作为优先目标』）；\n"
                "⑩ **末句必须是主张/收束/展望，绝不能是事实、也不能只是轻判断**——"
                "真实日报评述类 90% 的末句非事实，落点四型择一：前后呼应型 / 展望未来型 / "
                "生发拓展型 / 动员激励型。❌错误收尾：『这反映出…』『2026年高校毕业生预计45.26万人』"
                "（落在事实或轻判断上，等于没有结论）；✅正确收尾：『…唯有深化产业链—专业链对接，"
                "才能实现毕业即上岗。』；内容落在原文的落点/目标句（如『实现按需调整』『打通最后一公里』）"
                "或基于原文判断自提炼，不要另造口号；\n"
                "⑪ **过渡句是评述的看家本领**：转折（但/然而/却/实则/不是…而是）、"
                "对策（为此/必须/亟需/破解/唯有）、并列（一方面…另一方面）、递进（而且/更重要的是）"
                "要用起来——真实日报评述类转折用词 38%~50%、对策 28%~50%。"
                "缺少转折与对策连接词，评述就退化成平铺的事实罗列；\n"
                "⑬ 红线（不合格样例一）：❌ 错误——『…成为民间热词；…投档线超过985；…定位小而精；…纲要提出…；"
                "…推行小班化；…师资不逊色；…对用人偏见形成冲击』（通篇分号罗列事实，零作者论断）。"
                "✅ 正确——『…折射出高校办学要跳出身份标签束缚；也反映出考生正挣脱传统标签桎梏；"
                "这更呼唤弱化身份标签、营造平等竞争环境』（事实一句带过，主体是论断）。"
                "⑭ 红线（不合格样例二·最常见）：❌ 错误——"
                "『X省高校毕业生预计达45.26万人，2025年规模43.77万人，尽管落实率较高但结构性矛盾依然突出。"
                "一是学科专业产能与产业需求严重脱节，部分毕业生面临毕业即失业风险；"
                "二是就业质量呈现两极分化，强校与省属本科差距明显；"
                "三是人才培养模式滞后于新质生产力需求，企业普遍反映毕业生理论强、实践弱。"
                "为此建议实施三大工程，通过建立…机制、深化…对接、改革…体系等措施，提升人才供给质量。』"
                "——❌前3句全在复述事实与现象，观点被压到最后一句，且三大工程只剩空标签；\n"
                "✅ 正确——『…结构性矛盾十分尖锐，供给侧改革亟待深化。问题不在岗位总量，"
                "而在专业供给与产业需求错配：…必须建立红黄绿专业预警与动态退出机制，刚性去产能…；"
                "…唯有深化产业链—专业链对接，打造产教融合陕西样板，才能实现毕业即上岗。』"
                "——事只用1-2句带过，主体是主张与做法，且带原文的具体机制。\n"
                "若摘要读起来像『新闻报道』即不合格，必须重写为『论点主导』型。\n"
                "（注：「应当/应该/必须/需要/关键在于/根源在于」等规范论断动词属合格评论用语；"
                "「一是…二是…三是」式骨架也可用，但每项必须填『主张/做法』，"
                "不得用现象描述充数——骨架是形式，填什么才是实质。）\n"
            )
        else:
            prompt += ("\n【类型要求·报道类（最高优先级）】本文为报道类：禁止作者本人发表评论性、"
                       "判断性、主观态度表述，但可客观转述被报道方（如「XX建议…」「XX表示…」「XX指出…」）"
                       "的观点与表态，须忠于原文引述、不得自行下结论或引申。\n"
                "⓿ **取舍第一原则（凌驾下面所有条目）：删旁枝，不删主干。** 原文里的风险提示、"
                "漏洞名、行业动态、研究报告——这些**通常**是背景与旁枝，可略；"
                "摘要只保留「事件是什么 + 谁在做什么 + 核心机制 + 主角一句引语」。"
                "⚠️ **判断主干的依据是「它在原文里是不是核心事实」，不是「它属于哪类题材」**（2026-12-02 修正）："
                "不能因为一段内容讲的是他国情况、历史沿革或研究报告，就一律当成旁枝删掉——"
                "只要它是原文的重点事实、全文结论由它推出，就该写。反之，即便它是原文某个具体个案，"
                "若只是用来举例说明的，就压缩成一句或略去。"
                "（注意：这里说的是\"留不留\"，不是\"按原文篇幅等比放大\"——原文里反复展开的机制、"
                "并列的做法，仍按本类摘要惯例压缩概括，不要把篇幅当配额。）"
                "典型错误：原文写「某银行发布AI安全岗招聘 + 附了一段PHP漏洞风险提示」，"
                "摘要应只写招聘这件事与主角判断，**不得把风险提示写进来**。"
                "反例（更隐蔽的错）：原文 51% 篇幅在讲日本就业冰河期的教训、全文判断由它推出，"
                "却因为「他国情况」四个字把它压成一句——这是把结构判断错当成了题材黑名单。\n"
                       "⚠️ **但主干必须落到具体事实**：谁、何时、做了什么、说了什么，要按原文写实；"
                       "**严禁用「出台了一系列政策和管理办法」「采取了多项措施」「取得显著成效」这类"
                       "模糊概括来代替原文的具体事实**——原文说了什么机构、什么举措就写什么，"
                       "原文没说的一律不写。**但要按编辑的写法组织句子：一个长句里可以装「主体+动作+数据+机制」，不要拆成好几个短句。**\n"
                       "【报道类摘要＝原文的信息骨架，不是细节搬运】（依据真实日报语料统计："
                       "标准摘要只保留原文约44%的数字、约12%的机构名，且措辞须概括化）——硬性要求：\n"
                       "① **只留骨架数字**：事件规模的主数字（多少家企业、多少个岗位、首批几家、累计多少人）"
                       "与时间；**必须删掉延伸性数据**——荣誉/产出/投入类数字（基金项目数、成果转化数与金额、"
                       "带动产业金额、平均年龄、培训人次、批次、机构家数、获奖数等）与主题无直接关系，一律不写；\n"
                       "② **必须删掉枚举**：行业领域枚举（轻工纺织制鞋、先进材料、汽车零部件…）、"
                       "参与单位名单（11家外省公司、若干高校）、领域清单（人工智能、先进制造、低空经济…）"
                       "一律压缩成「覆盖多个行业」「多方参与」这类概括说法；\n"
                       "③ **保留机制与做法**：原文里的工作模式、闭环链条、架构、抓手（如"
                       "「需求摸排—技能培训—岗位匹配—就业跟踪」全链条闭环、「党建＋」模式、"
                       "「1+N+X」架构、「百万英才汇南粤」等）——这是报道的价值所在，必须保留并概括；\n"
                       "④ **保留事件主角**：牵头单位、主办方、当事人与负责人职务姓名（如「华中科技大学…牵头」"
                       "「省人社厅副厅长李一丹表示」）要写；次要参与者、协作方名单不写；\n"
                       "⑤ **必须概括化（注意边界）**：把原文的长句、叙述性描写、场面铺陈合并成简洁表述，"
                       "不要把报道原话整段搬过来（原文「120家企业4000多个岗位！清新夜场招聘会助力'家门口'就业」"
                       "应写成「…大型招聘会，共有120家企业参会，提供4000余个岗位」）。"
                       "**⚠️ 但「概括」的对象是叙述和场面，不是「具体做法」**——"
                       "原文里的具体举措、机制名称、制度安排（如「落实算法取中原则」「赋予工会监督和政府算法合理性审查权限」"
                       "「严禁诱导劳动者注册个体工商户」「红黄绿预警」），**要照原词写出来，不许抽象成「规范规则」「加强监管」「提升水平」**。"
                       "判据：**读者读到你的摘要，能不能知道「具体怎么做」？只能知道「要做什么方向」，就是没写够。**\n"
                       "⑥ **场景细节可略**：现场布置、专区设置、氛围描写等不影响事件实质的细节不写；\n"
                       "⑦ **末句可给一句收束**：写清这件事的意义、影响或下一步（如「为××提供有力支撑」"
                       "「标志着××迈出关键一步」「下一步将××」）——是**事件本身的意义**，不是记者评论"
                       "（真实日报报道类 21% 的末句是这类收束句）。\n")

        # 固定报告格式（用户单独投喂的格式样例，最高优先级）
        format_block = ""
        if format_spec:
            format_block = (
                "\n## 三、固定报告格式（最高优先级，必须严格照搬）\n"
                "以下为用户提供的标准报告格式样例，其中的【】括号位置、字体、换行方式必须原样复用，"
                "不得自行更改排版。\n"
                "【关键】你本次只需生成【一条】舆情简报（不是整期合集）；下方样例仅用于展示【单条】报告的排版版式"
                "（标题行 → 摘要段 → 单独一行 URL），请严格按此版式生成一条即可，不要输出多条合集。\n"
                + format_spec + "\n"
            )

        # 动态 few-shot：从全量语料库（2278 条原文→标准摘要）检索同题材真实范例。
        # 抽象规则说"该写成什么样"，真实范例直接展示"这类文章从原文到摘要怎么写"，
        # 后者教学效果更强（2026-11-30 用户认可方向，已落地）。
        fewshot_block = ""
        try:
            from backend.fewshot import retrieve as _fs_retrieve, format_fewshot_block as _fs_fmt
            _ex = _fs_retrieve(raw_content or material or '',
                               article_type,
                               # top_k=3（2026-11-30）：实测 top_k=4 时 few-shot 占提示词 29.8%，
                               # 与「类型要求」(29.1%) 等重——与"规则是主干、范例只是参考"的定位不符，
                               # 且挤压规则注意力。降回 3 条，让规则重新占主导。
                               top_k=3,
                               title=article_title or '',
                               exclude_urls=exclude_urls,
                               exclude_titles=exclude_titles)
            if _ex:
                fewshot_block = ("\n## 四、真实简报范例（动态检索·同题材 · **只作参照，具体感在此**）\n"
                                 + _fs_fmt(_ex) + "\n"
                                 "【地位说明】上面的类型要求与规则是**主干，决定你怎么写**；"
                                 "这些范例只是**参照**，提供「这类文章写出来大概是什么样子」的具体感。\n"
                                 "· 范例展示的是同一类文章的真实写法：它的开头、句序、收尾、篇幅可以参考；\n"
                                 "· 但范例是**具体的一篇**，它自身可能有偏好或个别缺陷，"
                                 "**规则优先于范例**——两者不一致时一律按规则写；\n"
                                 "· 严禁照抄范例里的事实与表述。\n")
        except Exception:
            fewshot_block = ""

        prompt += f"""【严格要求】
## 一、标题（= 主体前缀 + 原始标题原文，事件部分一字不改）
- 报道类：【主体：原始标题原文】；评述类：【媒体名评述/刊文：原始标题原文】。标题里请自行用【】包裹。
- 主体/媒体名必须出自【新闻原文】，不得臆造；无法确定主体时输出【原始标题】原文（不加前缀）。
- 事件部分必须逐字沿用【原始标题】，不得改写、不得精简、不得另起。
- 标题不得重复摘要正文里的句子。
## 二、摘要正文要求
1. 必须一段式，不能有换行
2. 目标字数：{target_length}（建议区间 {length_range}）。
   **这是要真照着写的字数，不是"至少写这么多"。**
   写超了就要删——**删的时候删次要信息（并列的数字、举例、流程细节），不要删判断和结论**。
   编辑的真实做法是：原文再长，摘要也就这么多字，靠的是取舍，不是全装进来。
3. 新闻来源表述（整篇只出现一次）：主流媒体"据{news_source}报道"；报刊"据XX刊文称"；社媒"据XX发表评论性文章称"
4. 摘要开头不要再用【】（标题已带【】）
5. 客观准确、保持范文风格；并将原文 URL 作为单独一行置于摘要下方，不得改写或省略
6. 禁用空话套话：不得自行添加「引发广泛关注/备受瞩目/具有重要意义/为…提供有力支撑」等原文未出现且范文罕用的铺陈性表述；**每句话都要有实质内容，宁可一句写长（把事实、数据、判断装在一句里），也不要拆成几句空话。**
{format_block}
{fewshot_block}
【输出格式】严格返回JSON：{{"title": "（= 主体前缀 + 原始标题原文，自行用【】包裹，如「【湖南：岳阳樓区2025年春风行动专场招聘】」或「【经济日报刊文：把促进青年就业摆在更突出位置】」）", "summary": "摘要正文（一段式）", "url": "将上方【原文URL】原样填入此处，不得改写或省略；若未提供URL则填空字符串"}}"""
        return prompt

    def _map_extract_points(self, chunk: str, anchor: list = None) -> str:
        """map 阶段：对单个 chunk 提取**能支撑主旨的实质信息（1-2 条）**。失败返回空串。
        anchor：本篇主旨锚点，强制每块要点围绕真主旨，避免分块失锚导致主旨漂移。

        2026-12-02 第二次修（blue_quality 实测）：原来要求"3-5 条"，等于要求每块都有产出，
        材料层就没有**可丢弃项**，正文只能全覆盖——这是"系统 23/30 篇比编辑长"的结构原因。
        改为"1-2 条 + 允许返回'无'"：让 map 阶段自己完成取舍，正文才可能只留 3-4 句。
        """
        prompt = (f"以下是某篇就业新闻的一个片段。请提炼**能支撑全篇主旨的实质信息**，"
                  f"**2-3 条**，每条一句话、不超过 40 字。\n")
        if anchor:
            prompt += (f"【主旨锚定】本篇核心主旨为：{'、'.join(anchor)}。"
                       f"要点必须围绕该主旨展开，不得偏离到其它主题。\n")
        prompt += ("【允许不提取】如果这个片段只是背景铺垫、人物故事、举例说明、"
                   "或与主旨无关，**直接回答「无」**，不要硬凑要点。\n")
        # 2026-12-02 修（实测根因）：原指令要求"必须保留原文全部数字"，导致 map 阶段
        # 数字保留率 100%、输出几乎等长于原文（1092 字原文→约 1092 字要点），
        # 要点池 = 原文复述器。写作层再怎么要求"少写数字"都无效——这就是此前
        # 提示词治数字连续 4 次失败的真正原因（供给端没变，只改消费端）。
        # 改为：只保留支撑主旨的那一个规模数字，变化率/增速/薪酬/排名一律不提取。
        prompt += (
            "【硬性约束】仅可使用片段明示的事实、人物、时间、机构；不得推断或补充原文没有的内容。\n"
            "【抽取什么】只抽这四类：①核心做法/机制（用原文叫法）②关键判断或表态（谁说了什么结论）"
            "③事件规模（如「N个岗位」「缺口N万人」，**一段最多留 1 个**）④事情的性质/成因/后果。\n"
            "【不要抽什么】⛔ 变化率与增速（「同比增长22.2%」「暴增211.2%」）、薪酬区间与均值（「年薪29.19万」）、"
            "排名与占比（「位居第一」「占比74.6%」）、简历漏斗比例（「80份筛1份」）"
            "——这些是数据稿原料，不是简报内容。\n"
            # 2026-12-03 修：原来把「举办20余场」「培训30000人次」也列入排除，实测过头了。
            # 语料 1885 条报道类里，编辑写"场次"占 4%、"人次"占 6%（而增速 1%、薪酬 0%、占比 0%）。
            # v4-001 编辑写的"招聘会506场、服务企业1.72万家、岗位23.42万个、1.59万人次"
            # 正是这一类，被 map 阶段滤掉后写作层根本写不出来——"供给端没给，消费端写不出"。
            "（但「举办N场」「服务N人次」这类**活动规模**要抽，编辑会写：场次 4%、人次 6%。）\n"
            "【长度硬限】每条要点不超过 40 字。若某条写不下，说明你在复述原文，请继续压缩。\n"
            "【并列合并】同类并列（同一段举了三个以上同类例子）合并成一条写共性，不逐个罗列。\n\n"
                  f"片段：\n{chunk}\n\n要点：")
        return self.llm_call(prompt) or ""

    # ============ 摘要生成 ============
    def generate_summary(self, article_data: Dict, style_analysis: str, topic: str,
                         feedback_rules: List[str] = None,
                         article_type: str = "报道类",
                         comment_subtype: str = None,
                         exclude_urls: set = None,
                         exclude_titles: set = None) -> Dict:
        """
        生成单篇摘要。
        - 有 Key：LLM 生成；长文(>1200字)走 map-reduce（分块提取要点→汇总），不再 [:3000] 硬截断丢尾部。
        - 无 Key：模板模式（同样支持分块，保证不丢关键尾部信息）。
        article_data: {content, source, title, url}
        """
        # 防幻觉护栏：原文明显过短/为空，绝不编造，直接说明内容不足（视频读不到时尤其关键）
        if len((article_data.get('content') or '').strip()) < 30:
            return self._insufficient_content(article_data, article_type)

        # ── 正文清洗（2026-12-02，判断闸门 v8 的 R2a→R1→R3）──
        # 目的：把"标题行/署名/版面目录/段首标签句"从正文流里去掉，
        # 让模型只看得见具体做法。实测 50 篇可用样本：保留率中位 1.0、最低 0.932、误删 0。
        # 注意 R4（一页多稿切除）本轮未启用——只触发 1 篇且误切风险大，留待单独验证。
        _raw_content = article_data.get('content') or ''
        try:
            from backend.clean_text import strip_noise, is_body_missing
            _cleaned, _clean_stat = strip_noise(_raw_content, article_data.get('title', ''))
            if _clean_stat['kept_ratio'] < 0.5:
                # 洗多了：放弃清洗，用原文（元规则五：失败可见）
                logger.warning("[清洗-回退] 保留率仅 %.2f，改用原文 %s",
                               _clean_stat['kept_ratio'], article_data.get('url', ''))
            else:
                if any(_clean_stat[k] for k in ('r1_page', 'r2_byline', 'r3_label', 'icp')):
                    logger.info("[清洗] %s 版面%d 署名%d 标签%d icp%d 保留%.3f",
                                article_data.get('url', ''), _clean_stat['r1_page'],
                                _clean_stat['r2_byline'], _clean_stat['r3_label'],
                                _clean_stat['icp'], _clean_stat['kept_ratio'])
                article_data = dict(article_data)
                article_data['content'] = _cleaned

            # R5 正文缺失：付费墙/版面目录/空正文 → 直接判不足，不硬生成
            if is_body_missing(article_data.get('content') or ''):
                logger.warning("[正文缺失] %s 清洗后无有效正文，不生成",
                               article_data.get('url', ''))
                return self._insufficient_content(
                    article_data, article_type,
                    reason='抓到的内容不是文章正文（付费墙/版面目录/推荐列表）')
        except (AttributeError, NameError, ImportError, UnboundLocalError):
            raise
        except Exception as _e:
            logger.warning("[清洗-异常] %s: %s", type(_e).__name__, _e)

        # 防幻觉护栏二（2026-12-02 新增）：抓到的是"付费墙提示/版面目录"
        # 实测案例 1201-10、1201-24：正文 294 字全是「阅读付费版面提示 + 第1版…第16版 + 激活阅读卡」，
        # 一个字正文都没有，却配着标题正常生成——等于凭空编造。字数护栏 30 字挡不住这种。
        _pw_content = article_data.get('content') or ''
        if re.search(r'阅读付费|激活阅读卡|尊敬的读者|订阅.{0,4}数字报|付费阅读', _pw_content):
            logger.warning("[付费墙沉默] %s 抓到的是付费提示，不生成",
                           article_data.get('url', ''))
            return self._insufficient_content(
                article_data, article_type,
                reason='抓到的正文是「付费墙提示/版面目录」，不是文章内容')

        if self.template_mode:
            return self._template_generate(article_data, feedback_rules, article_type)

        # ---- LLM 模式 ----
        article_content = article_data.get('content', '')
        news_source = article_data.get('source', '未知来源')
        article_title = article_data.get('title', '')
        url = article_data.get('url', '') or ''

        # —— 信源归一化（2026-11-30）：来源写成裸域名时不能当媒体名透传 ——
        # 旧逻辑只查了域名表，查不到就把 URL 原样写进正文，出现
        # 「据zjrb。zjol。com。cn发表评论性文章称」。现在三级兜底：
        # 域名表 → 原文开头抽媒体名 → 才认未知来源。
        try:
            from backend.source_resolver import normalize_source, is_url_like, detect_media_source
            # 2026-12-05 加：来源是人名时也要归一化。
            # 实测踩坑（c2-18）：source_raw = 「潘圆,宁迪,王国强」（三个作者名），
            # 原逻辑只处理裸域名，人名直接透传成「据潘圆，宁迪，王国强发表评论性文章称」。
            # 同类情况语料库里还有 16 条，URL 全是 s.cyol.com（中国青年报）。
            _looks_person = bool(re.fullmatch(r'[\u4e00-\u9fa5]{2,4}',
                                              (news_source or '').strip())
                                  or re.fullmatch(r'[\u4e00-\u9fa5]{2,4}(?:[，,、][\u4e00-\u9fa5]{2,4})+',
                                                  (news_source or '').strip()))
            if is_url_like(news_source) or _looks_person:
                # 先试 URL 判定（最可靠：采集时的真实发布地址）
                _by_url = detect_media_source(url) if url else ''
                # URL 判定返回裸域名 = 域名表没配，不可用
                if _by_url and not re.fullmatch(r'[a-z0-9.\-]+\.[a-z]{2,6}', _by_url, re.I):
                    logger.info("[信源归一·URL] %r → %r", news_source, _by_url)
                    news_source = _by_url
                else:
                    _norm = normalize_source(news_source, url, article_content, article_title)
                    if _norm and not re.fullmatch(r'[\u4e00-\u9fa5]{2,4}',
                                                  _norm.strip()):
                        logger.info("[信源归一] %r → %r", news_source, _norm)
                        news_source = _norm
                    elif _looks_person:
                        # 人名且无法从 URL/正文判定 → 不能当媒体名用
                        logger.warning("[信源归一] %r 是作者名且无法判定媒体，按未知来源处理",
                                       news_source)
                        news_source = '未知来源'
        except Exception:
            pass

        original_length = len(article_content)
        target_length, max_length = self._target_len(article_content, article_type)
        _len_plan = self._length_plan(article_content, article_type)

        # few-shot 排除集：本条自身（生产防"抄自己的标准答案"）+ 评测集全体（防泄漏）
        _ex_urls = set(exclude_urls or set())
        if url:
            _ex_urls.add(url)
        _ex_titles = set(exclude_titles or set())
        if article_title:
            _ex_titles.add(article_title)

        # —— 标题合格度检测（默认沿用原标题；不合格时才允许模型改写）——
        _t_level, _t_reason = _title_quality(article_title)
        allow_rewrite = (_t_level == 'suspect')
        title_hint = ''
        if allow_rewrite:
            title_hint = (f"【标题重写指示】原标题「{article_title}」经检测存在以下问题：{_t_reason}。"
                          f"请**完全重写**标题——不得保留原标题的任何字眼，改为直接写出"
                          f"「具体主体：具体事件」（如「××省人力资源和社会保障厅：部署离校未就业毕业生精准帮扶」），"
                          f"主体与事件都必须出自【新闻原文】；不要用「热点/观察/浅谈/漫谈」这类通用词起手，"
                          f"也不要只写「…工作/…情况/…动态」的空壳。"
                          f"若原文实在无法支撑更明确的标题，就原样保留原标题。")
            logger.info("[标题质量] 原标题被判不合格，允许改写: %r (%s)", article_title, _t_reason)

        # —— 主旨锚定（A）：抽取本篇核心主旨，生成前钉死 + 生成后校验（B）——
        anchor = QwenClient._extract_topic_anchor(article_content, article_title)
        logger.info("[生成] 标题=%r 来源=%s 原文字数=%d 主旨锚=%s url=%s 正文前200=%r",
                    article_title, news_source, original_length, anchor, url,
                    (article_content or '')[:200])

        # 拼接反馈规则（最高优先级）。标题类规则单独成段——它只对标题生成有意义，
        # 混进摘要规则里会被误当成摘要写法要求（2026-11-30 按维度分组）。
        enhanced = style_analysis or ""
        _sum_rules = [r for r in (feedback_rules or []) if '·标题】' not in r]
        _tit_rules = [r for r in (feedback_rules or []) if '·标题】' in r]
        if _sum_rules:
            enhanced += "\n\n## 用户反馈优化规则（最高优先级·针对摘要正文）\n" + "\n".join(
                f"{i}. {r}" for i, r in enumerate(_sum_rules, 1))
        if _tit_rules:
            enhanced += "\n\n## 用户反馈优化规则（最高优先级·仅针对标题）\n" + "\n".join(
                f"{i}. {r}" for i, r in enumerate(_tit_rules, 1))
        # 常驻规则（等价于永久 feedback 规则，最高优先级）：根治主旨漂移 + 套话编造
        if _STANDING_RULES:
            enhanced += "\n\n## 常驻规则（最高优先级·永久生效）\n" + "\n".join(
                f"{i}. {r}" for i, r in enumerate(_STANDING_RULES, 1))

        # 报告固定格式（用户另行投喂的格式样例；无则不影响现有逻辑）
        format_spec = load_format_spec()
        # 摘要写作规范（用户对照原文↔摘要提炼；无则不影响现有逻辑）
        summary_spec = load_summary_spec()

        # ── 先一句话抓重点（2026-12-04 新增，用 CLAIM_FIRST=0 关闭）──
        # 名字为什么改成「抓重点」而不是「形成判断」（2026-12-04 用户指出后修正）：
        #   报道类**不该要求写判断**——实测 1885 条报道类编辑摘要：
        #     只有 7% 含评论性判断（应当/意味着/折射），68% 只写事实定性，
        #     24% 两者都没有。要求报道类"写判断"会逼它加"破解求职难""打通全链条"
        #     这类原文没有的评论（实测两种问法对比已确认）。
        #   所以按类型问不同的问题：
        #     报道类 → 问「最重要的一件事是什么」（概括事实，谁做了什么/达成什么）
        #     评述类 → 问「你的判断是什么」（评述本来就要判断）
        # 为什么需要这一步（实测依据）：
        #   模型完全有能力一句话说清一条新闻最重要的事——
        #   实测 v4-051 它自己给出「职教培养与需求脱节，将按需重配招生名额」，
        #   比原做法（把"4.5倍和5.7倍、分别需10.2万7.3万1.2万"并列摆出来）准得多。
        #   问题从来不是能力不足，是**我们没让它先做这一步**，直接要求"精简"，
        #   它就只能按顺序挑信息，挑到什么写什么。
        # 做法：先用一次轻量调用问出重点，再把它作为写作骨架塞进提示词。
        #   成本：约 +0.02 元/条（输入短、输出 20 字）。
        #   失败不影响主流程：拿不到就按原路径走（宁可退化，不可阻塞）。
        _core_claim = ''
        if _claim_first_enabled() and article_content and len(article_content) >= 200:
            try:
                if article_type == '评述类':
                    _ask = ("读完下面这篇评论，用一句话（25字以内）说清作者的**核心判断**是什么。\n"
                            "必须是观点/主张，不是事实复述。\n"
                            "例：不写「文章谈了AI对就业的影响」，写「AI不减少岗位，抬高了技能门槛」。\n\n")
                else:
                    _ask = ("读完下面这篇新闻，用一句话（25字以内）说清它**最重要的一件事**是什么。\n"
                            "这句话是**概括**——谁做了什么、达成了什么，不是评论、不要加判断。\n"
                            "也不要罗列数字。\n"
                            "例：不写「补贴1000元、覆盖2.2万人、申报期10月8日至20日」，\n"
                            "　　写「广东向2.2万名职工发放学历补贴，每人1000元」。\n\n")
                _cr = self._chat([{"role": "user", "content":
                    _ask + "原文：\n" + article_content[:4000]}], timeout=60)
                if _cr.ok and _cr.text.strip():
                    _core_claim = _cr.text.strip().split('\n')[0].strip().strip('*').strip()
                    _core_claim = _core_claim[:60]
            except Exception as e:  # noqa: BLE001
                logger.warning("[先判断] 失败，按原路径走：%s", e)
                _core_claim = ''

            # ── 读者视角的取舍清单（2026-12-05 加，用户点破"取舍该 Agent 管"）──
            #
            # ## 为什么加这个
            #
            # 原来的 core_claim 只说"最重要的一件事是什么"，然后让模型"用事实支撑它"。
            # 但实测（f2 京东家政）暴露了问题：模型认为原文讲了 1-6 件事，
            # 其中 1/2/3/4/6 **都能"说成"在支撑落点**——于是全写了。
            # 编辑只写了 1 和 2。
            #
            # ## 真正的判据不是"支不支持落点"
            #
            # 编辑的标准是：**"读者需不需要知道这件事"**。
            # 更准确地说是："这件事对判断'这事有多大、意味着什么'有没有帮助"。
            #
            # 实测：换这个问法后，模型砍到 139 字，比编辑还准，砍掉的 9 类理由全部成立
            # （"技术多先进不改变就业体量""企业内部作业规范，领导不需要判断"）。
            #
            # ⚠️ 注意它不是"加规则"，是"给视角"——让 Agent 站在读简报的人的位置上看稿子。
            _trim_hint = ''
            if _reader_view_enabled() and article_content and len(article_content) >= 400:
                try:
                    _rt = self._chat([{"role": "user", "content":
                        "你是报社编辑，要把这篇稿子压成简报条目。\n\n"
                        "原文：\n" + article_content[:4000] + "\n\n"
                        "**关键：读者是看简报的领导，一天要看几十条。"
                        "他不关心这家单位怎么把事做得更好，只关心「这事对就业意味着什么、有多大」。**\n\n"
                        "请把原文的内容分成两组：\n"
                        "A. **读者判断「这事有多大、意味着什么」必须知道的**"
                        "（核心事实、规模数据、政策/机制名称、谁做的、解决什么问题）\n"
                        "B. **只说明「这件事办得不错」的**"
                        "（技术怎么先进、流程怎么规范、标准怎么细、设施怎么全、人物故事、配套活动、企业战略表述）\n\n"
                        "B 组的内容，摘要里**一律不写**——写得再具体也不写，因为它不改变读者对这件事的判断。\n\n"
                        "按这个格式答（不要写别的）：\n"
                        "A（必须有）：<每项一行，不超过5项>\n"
                        "B（不要写）：<每项一行，不超过8项>"}], timeout=120)
                    if _rt.ok and _rt.text.strip():
                        _trim_hint = _rt.text.strip()[:800]
                        logger.info("[取舍清单] 已生成 %d 字", len(_trim_hint))
                except (AttributeError, NameError, ImportError, UnboundLocalError):
                    raise
                except Exception as _te:  # noqa: BLE001
                    logger.warning("[取舍清单] 失败，按原路径走：%s", str(_te)[:100])
                    _trim_hint = ''

        # 长文 map-reduce；短文直接生成
        if original_length > 1200:
            chunks = self._split_into_chunks(article_content, max_chars=1200, overlap=150)
            points = []
            for i, ch in enumerate(chunks):
                p = self._map_extract_points(ch, anchor)
                points.append(p if p.strip() else ch)   # 要点失败则用原文兜底，保证信息不丢
            combined = "\n\n".join(
                f"【片段{i+1}要点】\n{p}" for i, p in enumerate(points))
            prompt = self._build_summary_prompt(
                combined, enhanced, topic, news_source, article_type,
                target_length, max_length, article_title=article_title, is_points=True,
                format_spec=format_spec, url=url, comment_subtype=comment_subtype,
                summary_spec=summary_spec, topic_anchor=anchor,
                raw_content=article_content, title_hint=title_hint,
                exclude_urls=_ex_urls, exclude_titles=_ex_titles,
                core_claim=_core_claim, trim_hint=_trim_hint)
        else:
            prompt = self._build_summary_prompt(
                article_content, enhanced, topic, news_source, article_type,
                target_length, max_length, article_title=article_title, is_points=False,
                format_spec=format_spec, url=url, comment_subtype=comment_subtype,
                summary_spec=summary_spec, topic_anchor=anchor,
                raw_content=article_content, title_hint=title_hint,
                exclude_urls=_ex_urls, exclude_titles=_ex_titles,
                core_claim=_core_claim, trim_hint=_trim_hint)

        try:
            _first_err = ''
            r0 = self._chat([{"role": "user", "content": prompt}], timeout=60)
            if not r0.ok:
                _first_err = f'status={r0.status} {r0.error}'
                logger.error("[首次生成失败] title=%r %s", article_title, _first_err[:200])
            if r0.ok:
                text = r0.text
                title, summary = self._parse_json(text, article_title)
                # 兜底：解析后摘要过短（<25字）说明模型输出异常或被截断，
                # 此时若直接进入后处理，会产出「据」这种只剩引导句的残缺摘要
                # （实测 2026-11-30 出现过）。这里先重生成一次完整输出。
                if len(re.sub(r'[^\u4e00-\u9fa5]', '', summary or '')) < 25:
                    logger.warning("[输出过短，重新生成] title=%r 当前 %d 字 url=%s",
                                   article_title, len(summary or ''), url)
                    try:
                        # ⚠️ 必须改 prompt：LLM 温度为 0、输出确定，
                        # 用同一个 prompt 重跑会得到完全相同的短输出，兜底等于没做。
                        _fix_prompt = (prompt + "\n\n【输出不完整，请重新完整输出】"
                                       "\n你上一次的摘要正文不完整（几乎为空）。"
                                       "请重新完整输出一条摘要，"
                                       f"正文约 {int(re.search(r'(\d+)', target_length).group(1))} 字，"
                                       "包含开头的事件与核心信息，结尾完整成句。"
                                       "只输出 JSON：{\"title\": \"...\", \"summary\": \"...\"}")
                        _r2 = self._chat([{'role': 'user', 'content': _fix_prompt}], timeout=90)
                        if _r2.ok:
                            t2, s2 = self._parse_json(_r2.text, article_title)
                            if len(re.sub(r'[^\u4e00-\u9fa5]', '', s2 or '')) >= 25:
                                title, summary = t2, s2
                            else:
                                logger.error("[输出过短且重生成仍失败] title=%r url=%s", article_title, url)
                        else:
                            logger.error("[输出过短重生成失败] title=%r err=%s", article_title, (_r2.error or '')[:160])
                    except Exception as _e:
                        logger.error("[输出过短重生成异常] title=%r err=%s", article_title, str(_e)[:120])

                # 防幻觉：年份一致性 + 套话/主旨漂移 + 自由发挥 + 主旨一致性 + 评述类观点缺失 五校验 —— 命中任一项则纠错重生成一次
                bad_years = self._detect_year_hallucination(summary)
                bad_cliche = self._detect_cliche_drift(summary, article_content)
                bad_topic, topic_reason = self._check_topic_consistency(summary, anchor, article_title)
                bad_view, view_reason = self._check_comment_viewpoint(summary, article_title, article_type)
                bad_len, len_reason = self._check_length_gap(summary, _len_plan['lo'])
                # 2026-12-03：同时传 P25 作为重写下界，防止模型删过冲（旧签名只有 hi）
                bad_over, over_reason = self._check_length_overflow(
                    summary, _len_plan['hi'], _len_plan['p25'])
                # ── 事实核对（2026-12-02 新增，元规则级要求：严禁编造）──
                # 实测 v4 有 9/50 编造：1202-2「院长莫荣表示」（原文无此人）、
                # 1201-11「县委组织部副部长表示」、1201-16「就业服务中心主任表示」等。
                # 做法：一次调用逐句核对，命中则纠错重生成一次。
                bad_fact, fact_reason = self._check_fabrication(summary, article_content)
                # 表述走样硬校验（补年份/换动词/换主语）：判事实，进纠错链
                bad_ground, ground_reason = self._check_grounding(summary, article_content)
                # 空壳评价句硬校验（标志着/体现了/说明了…）：判事实，进纠错链
                bad_frame, frame_reason = self._check_frame_shell(summary, article_content)
                # 核心概念核对已于 2026-12-01 退役（连同 _check_concept_coverage）。
                # 理由：① 触发率实测 0/20——每篇多一次 LLM 调用，几乎纯成本；
                # ② 该判定本身不稳定（同一条两次调用结论会翻转、what 会漂），
                #    无法当自动闸门，只能当提示，而提示价值=准确率×稀有度，准确率不够；
                # ③ 它想解决的"漏核心区分"，曾由观点清单覆盖，但该清单已于同日
                #    整体拆除（两批 A/B 净负）。这件事现在明确交给编辑人工核对。
                _concept_hint = ''
                # 2026-12-03 加，用于验证纠错重写有效性：观测「偏长收紧重写」是否真的触发、
                # 重写前后各多少字。**只加观测，不改任何判定/取舍逻辑**。
                # 背景：hi 从 P75×1.15 收窄到 P75 后，120 条历史输出理论上应有 84 条超标，
                # 但旧数据只用 ×1.15 跑过、仅 12 条触发，所以从没有数据验证过「重写能不能压下来」。
                _len_over_retried = False      # 是否因偏长触发过收紧重写
                _chars_before_retry = 0        # 重写前字数（汉字数）；未触发为 0
                _chars_after_retry = 0         # 重写后**最终采用稿**的字数；未触发为 0
                # 2026-12-05（红蓝辩论结论）：空壳评价**不再触发整篇重写**，只留告警。
                # 依据：它 13 条命中 12 条是真的（准确率高），但整篇重写是全流程最贵的动作，
                # 而且重写会**把审稿改好的东西冲掉**（v4-086 就这样从 237 涨到 272）。
                # 蓝队实测：审稿召回 2/3（抓到 v3-01、v3-17，漏 v3-02），
                # 所以闸门要留；但"命中就重写"的代价大于收益。
                # 现在：仍然检测、仍然进日志（便于人工核），但不进重写触发条件。
                if bad_frame:
                    logger.warning("[空壳评价·仅告警] 标题=%r 摘要前120=%r 原因=%s",
                                   article_title, summary[:120], frame_reason[:100])
                if (bad_years or bad_cliche or bad_topic or bad_view or bad_len
                        or bad_over or bad_fact or bad_ground):
                    reasons = []
                    if bad_fact:
                        # 事实性优先：编造的发言人必须第一个纠正
                        reasons.append(fact_reason)
                    if bad_ground:
                        # 表述走样同属事实层，紧跟发言人校验之后
                        reasons.append(ground_reason)
                    if bad_years:
                        reasons.append(
                            f"你上次的输出中出现了原文未提及、且逻辑错误的年份："
                            f"{'、'.join(str(y) + '年' for y in bad_years)}。"
                            f"『预计到/将到』之类表述所指向的年份若早于当前年份即为编造，"
                            f"请严格仅使用【新闻原文】中实际出现的年份重新生成，不得编造任何年份、日期或数据。")
                    # ⚠️ 2026-12-05：`if bad_cliche` / `if bad_topic` / `if bad_view`
                    # 三个分支已删除——对应闸门都改成了「永远返回 False」，
                    # 这三段是永久死代码（代码工程师审计指出）。
                    # 保留函数本体（tests/test_rules.py 与 api_surface 自检依赖），
                    # 但这里不必再为它们准备纠错话术。
                    if bad_len:
                        reasons.append(len_reason)
                    if bad_over:
                        reasons.append(over_reason)
                    fix_prompt = prompt + "\n\n【系统纠错指令】\n" + "\n".join(reasons)
                    _prev_summary, _prev_title = summary, title
                    _prev_len = len(re.sub(r'[^\u4e00-\u9fa5]', '', summary))
                    # 2026-12-03 加：偏长重写一开始就记基准字数（默认"没压下来"）
                    if bad_over:
                        _len_over_retried = True
                        _chars_before_retry = _prev_len
                        _chars_after_retry = _prev_len
                    try:
                        _r2 = self._chat([{"role": "user", "content": fix_prompt}], timeout=60)
                        if _r2.ok:
                            t2, s2 = self._parse_json(_r2.text, article_title)
                            # 年份幻觉/编造发言人是真硬伤，零容忍。
                            # 表述走样：第三方措辞（文章指出/作者认为）零容忍——纯字符串判据、
                            # 万一误报也只是换一种说法，代价极低；而"不比原来差"会让模型把
                            # "文章指出"换成"文章认为"就过关（实测 v3-30 正是如此）。
                            # 补年份/换动词仍用"不比原来差"——一次重写难清零，要求清零会丢弃重写版、
                            # 保留走样原版，纠错等于白发（实测 B 组残留即此因）。
                            _ground_new_all = self._check_grounding(s2, article_content)[0]
                            # 空壳评价句：允许"减少"而非清零——它不涉真伪，只是"有没有内容"，
                            # 一次重写难清零，要求清零会丢弃重写版、保留原版（同走样的教训）。
                            _frame_new = self._check_frame_shell(s2, article_content)[0]
                            # 编造引语：原来这里要求"重写后完全不能有编造"，一旦还有一处就整块
                            # 丢弃、保留原版——原版才是编造的那一份（"清零陷阱"的翻版）。
                            # 实测 v3-03 重写后仍写"学校负责人表示"，原版同样编造，结果保留了坏稿。
                            # 改为"不比原来多"：编造是硬伤，但一次重写清不干净时，少的比多的好。
                            _fab_new = self._check_fabrication(s2, article_content)[0]
                            _hard_ok = (not self._detect_year_hallucination(s2)
                                        and len(_fab_new) <= len(bad_fact)
                                        and not any('文章指出' in g or '作者认为' in g or '本文认为' in g
                                                    or '文章发现' in g for g in _ground_new_all)
                                        and len(_ground_new_all) <= len(bad_ground))
                            # 2026-12-05：空壳评价不再参与重写判定（它已降级为告警），
                            # 所以重写复核里的 `len(_frame_new) <= len(bad_frame)` 也一并去掉——
                            # 否则因"偏长/偏短"触发的重写会被一个不相关的空壳计数误拦。
                            _soft_ok = (not self._detect_cliche_drift(s2, article_content)
                                        and not self._check_topic_consistency(s2, anchor, article_title)[0]
                                        and not self._check_comment_viewpoint(s2, article_title, article_type)[0])
                            if t2 and s2 and _hard_ok and (_soft_ok or bad_len or bad_over):
                                title, summary = t2, s2
                                # 字数纠错：若补足版反而更短，则保留原版（更长、更贴近标准）
                                if bad_len:
                                    _n_new = len(re.sub(r'[^\u4e00-\u9fa5]', '', s2))
                                    if _n_new < _prev_len:
                                        summary, title = _prev_summary, _prev_title
                                # 字数纠错（偏长）：若收紧版反而没变短甚至更长，保留原版——
                                # 与偏短分支对称，绝不因纠错而丢信息。
                                if bad_over:
                                    _n_new = len(re.sub(r'[^\u4e00-\u9fa5]', '', s2))
                                    # 2026-12-03 加，用于验证纠错重写有效性：
                                    # _n_new = 模型重写稿字数；_chars_after_retry = 最终采用稿字数。
                                    # 两者不同即"重写没变短，按原逻辑弃用、保留原版"。
                                    if _n_new >= _prev_len:
                                        summary, title = _prev_summary, _prev_title
                                        _chars_after_retry = _prev_len
                                    else:
                                        _chars_after_retry = _n_new
                                    logger.info(
                                        "[偏长纠错] title=%r 重写前 %d 字 → 重写稿 %d 字（%s）",
                                        article_title, _prev_len, _n_new,
                                        '采用' if _chars_after_retry == _n_new else '弃用·保留原版')
                    except Exception:
                        pass
                # 纠错后仍主旨漂移（兜底）：记录告警，便于定位是抓空还是模型飘
                if self._check_topic_consistency(summary, anchor, article_title)[0]:
                    logger.warning("[主旨漂移未纠正] 标题=%r 锚=%s 摘要前120=%r",
                                   article_title, anchor, summary[:120])
                # 纠错后仍评述类观点缺失（兜底）：记录告警
                if self._check_comment_viewpoint(summary, article_title, article_type)[0]:
                    logger.warning("[评述类观点缺失未纠正] 标题=%r 摘要前120=%r",
                                   article_title, summary[:120])
                # ── 措施句缺失修补（2026-12-03，替换式、不调 LLM）──
                # 实测：120 条系统输出里 19 条「编辑有纯措施句、系统 0 个」，其中 15 条原文有措施。
                # 放在纠错链之后、后处理之前：纠错链会整段替换 summary，过早修补会被覆盖；
                # 后处理会做格式规整，修补放在它之前能让替换句一并走格式规整。
                _measure_injected = False
                _measure_replaced = ''
                if _measure_patch_enabled():
                    try:
                        _m_hit, _m_reason, _m_cand = self._check_measure_presence(summary, article_content)
                        if _m_hit:
                            _m_new, _measure_replaced = self._apply_measure_patch(summary, _m_cand)
                            if _measure_replaced and _m_new != summary:
                                summary = _m_new
                                _measure_injected = True
                                # 2026-12-03（impl_lenverify 提的口径问题）：触发偏长纠错的那批，
                                # _chars_after_retry 在本块之前就定格成「重写稿字数」，不含本次修补；
                                # 未触发的那批却在结果 dict 里取修补后的最终字数 → 两组口径不一致。
                                # 这里同步一次，保证开关打开后两组都等于「最终采用稿字数」。
                                if _len_over_retried:
                                    _chars_after_retry = len(re.sub(r'[^\u4e00-\u9fa5]', '', summary))
                                logger.info("[措施句修补] title=%r 换入「%s」→ 换掉「%s」",
                                            article_title, _m_cand, _measure_replaced[:30])
                            else:
                                logger.info("[措施句修补放弃] title=%r 原因=%s", article_title, _m_reason)
                    except (AttributeError, NameError, ImportError, UnboundLocalError):
                        raise   # 编程错误必须冒泡（同上面的规矩），不能静默吞掉
                    except Exception as _me:
                        logger.warning("[措施句修补异常] title=%r err=%s", article_title, str(_me)[:120])
                # 标题定稿（对齐真实日报单条版式）：模型只允许在真实标题前加"主体/地区"前缀，
                # 事件部分必须逐字沿用真实标题；模型若改写/编造则回退真实标题（守住标题忠实底线）。
                title = self._finalize_title(title, article_title, news_source,
                                             article_type, article_content,
                                             allow_rewrite=allow_rewrite)
                # ── 审稿环节（2026-12-04 移到闸门之后）──
                # 为什么必须在九道闸门之后：
                #   原来审稿在闸门之前跑，闸门一旦触发"重写整篇"，就把审稿改好的东西全冲掉。
                #   实测 v4-073：审稿已把「价值不在赚钱」改成「不只在赚钱，更在于」，
                #   但闸门重写后-variants又回到「不在赚钱」。
                #   **审稿是最后一道关，必须在所有自动重写之后执行。**
                # ══════════════════════════════════════════════════════════════
                # 审稿三步（2026-12-04 重新设计，用户拍板）
                # ══════════════════════════════════════════════════════════════
                #
                # 用户的设计：
                #   **「正则和审判，还有语义审判，分成两步。
                #    每一点都是 AI 全身心地去投入。」**
                #
                # 为什么拆开而不混做：
                #   我原来的顾虑是"逐句对质 + 形式可疑点会让 AI 分散注意力"。
                #   用户的解法不是权衡，是**拆开，各自全神贯注**。
                #
                #   ① 正则扫 → 只标可疑点，不调 AI、不改一个字
                #      试过让正则自己判对（收紧规则），结果是灾难：
                #      「企业代表表示」→「企业代表示」（125 条被改坏）
                #      根子：正则没有上下文，看见「表表」不知道前面是「代」。
                #      skill 里正则在能跑，是因为后面有 Agent 兜底——正则是提示器，不是判官。
                #
                #   ② AI 形式审判 → 只看那几个疑点，全身心判真假
                #      **按需触发**：没标出疑点就不调，实测触发率 <1%，成本几乎不涨。
                #
                #   ③ AI 语义审判 → 逐句对质，全身心判"原文有没有依据"
                #      不列错误类型（列不全），只问原文哪一句支持。
                #
                _gen_before_review = summary
                if _review_enabled() and summary:
                    # 存初稿：同一次运行内对比初稿与改后稿。
                    # 跨运行对比不可靠——模型有随机性，实测 A/B 组 37 条里 0 条相同。
                    _gen_before_review = summary

                    # ── ① 正则标记（不调 AI）──────────────────────────
                    _flags = []
                    try:
                        from backend.hard_rules import flag_all as _hard_flag
                        _flags = _hard_flag(summary)
                        if _flags:
                            logger.info("[形式·标记] %d 处可疑：%s",
                                        len(_flags), ','.join(f['type'] for f in _flags))
                    except (AttributeError, NameError, ImportError, UnboundLocalError):
                        raise
                    except Exception as _fe:  # noqa: BLE001
                        logger.warning("[形式·标记] 异常：%s", str(_fe)[:120])

                    # ── ② 形式审判（按需，只有标出疑点才调）────────────
                    if _flags and _review_fix_enabled():
                        try:
                            _flag_txt = '\n'.join(
                                "%d. 【%s】…%s…\n   机器认为：%s\n   要判断的是：%s"
                                % (i, f['type'], f['snippet'], f['hint'], f['confirm'])
                                for i, f in enumerate(_flags, 1))
                            _fr = self._chat([{"role": "user", "content":
                                "你是资深报社校对。这条摘要被机器标出了几处**形式疑点**，"
                                "请逐处判断：是真错，还是正常用法。\n\n"
                                "摘要全文：\n" + summary + "\n\n"
                                "机器标出的疑点：\n" + _flag_txt + "\n\n"
                                "⚠️ 判断原则：\n"
                                "1. **机器只懂字面，不懂词**。像「企业代表表示」——机器看到「表表」以为是重复字，"
                                "实际是「代表」+「表示」，**绝对不能删**；"
                                "「模式式」才是真多打了一个字。同类还有「据中国青年报报道」的「报报”。\n"
                                "2. **拿不准就写「不改」**——改错比不改更糟。\n"
                                "3. 只改确认有错的，其余一字不动，不要重写全文。\n"
                                "4. 全都不是错，就只回两个字：无问题。\n\n"
                                "格式（每处疑点一条）：\n"
                                "【疑点N】判断：改 / 不改\n"
                                "原因：一句话\n"
                                "（若要改）改成：<能直接替换的写法>"}], timeout=90)
                            if _fr.ok and _fr.text.strip():
                                _form_notes = _fr.text.strip()
                                if not _form_notes.startswith('无问题') and '改成：' in _form_notes:
                                    _fr2 = self._chat([{"role": "user", "content":
                                        "下面这条摘要被校对指出了几处形式问题。"
                                        "**只改被确认有问题的地方，其余一字不动。**\n\n"
                                        "原摘要：\n" + summary + "\n\n"
                                        "校对意见：\n" + _form_notes + "\n\n"
                                        "要求：标记「不改」的绝对不动；是替换不是添加；字数接近。\n"
                                        "只输出修改后的摘要正文。"}], timeout=90)
                                    if _fr2.ok and _fr2.text.strip():
                                        _f2 = _fr2.text.strip()
                                        _h1 = len(re.sub(r'[^\u4e00-\u9fa5]', '', summary))
                                        _h2 = len(re.sub(r'[^\u4e00-\u9fa5]', '', _f2))
                                        if _h2 >= 25 and abs(_h2 - _h1) <= max(20, int(_h1 * 0.2)):
                                            summary = _f2
                                            logger.info("[形式·已修] %d→%d 字", _h1, _h2)
                                        else:
                                            logger.warning("[形式·修改被丢弃] 字数偏离 %d→%d", _h1, _h2)
                                else:
                                    logger.info("[形式·审判] 机器疑点经判断均非错误")
                        except (AttributeError, NameError, ImportError, UnboundLocalError):
                            raise
                        except Exception as _fe2:  # noqa: BLE001
                            logger.warning("[形式·审判] 异常，保留原稿：%s", str(_fe2)[:120])

                    # ── ③ 语义审判（逐句对质）──────────────────────────
                    try:
                        # 2026-12-05 加（红蓝辩论结论）：**反向核对**，只对评述类。
                        # 上面那套对质是「摘要这句 → 原文有没有」，查的是"添加/扭曲"；
                        # 它查不出"缺失"——纯事实罗列的评述稿，每句都能指到原文，
                        # 对质必然回"无问题"（实测 v3-24 就这么漏掉了）。
                        # 所以要反过来再问一次：「原文的论断 → 摘要有没有」。
                        # 蓝队实测补这一问后 4/4 判对（v3-24 判"没有"，v4-073/105/30 判"有"）。
                        # ⚠️ 只对评述类加：报道类的任务本来就是只转述事实。
                        _rv_reverse = ""
                        if article_type == '评述类':
                            _rv_reverse = (
                                "**再加一项反向核对（本文是评述类，必查）**：\n"
                                "上面的问题都是「摘要里每句有没有原文依据」。现在反过来问一次——\n"
                                "**「原文作者的核心论断（他的主张、判断、结论），在这条摘要里出现了吗？」**\n"
                                "  · 出现了 → 正常，不用报\n"
                                "  · **没出现（摘要通篇只转述事实、数据、政策，一句作者观点都没有）"
                                "→ 这是缺失，必须报**\n\n"
                                "通篇只转述事实的评述稿不合格。若属这种情况，按下面格式**单独**写一条：\n"
                                "【缺失】原文核心论断未体现\n"
                                "依据：<原文那句论断，引原句>\n"
                                "改成：<按原文论断补一句判断，能直接接在摘要后面>\n\n"
                                "⚠️ 判「缺失」要严：原文本身就没有判断（纯政策通稿、通篇数字）时，"
                                "不要硬说它该有观点。\n\n")
                        _rv = self._chat([{"role": "user", "content":
                            "你是资深新闻编辑。下面这条摘要要见报，请**逐句核对它有没有原文依据**。\n\n"
                            "摘要：\n" + summary + "\n\n原文：\n" + (article_content or '')[:4000] + "\n\n"
                            "做法：把摘要拆成句子，**一句一句**问自己——\n"
                            "「这句里说的意思，原文哪一句支持它？」\n"
                            "· 能指到原文某一句 → 这句没问题\n"
                            "· **指不到，或者原文说的是另一回事 → 这句有问题**\n"
                            "特别注意：原文说的和摘要说的**方向相反**（原文肯定、摘要否定；"
                            "原文并列、摘要取舍；原文是个案、摘要写成普遍；原文推测、摘要写成定论）——"
                            "这也属于「指不到」，因为原文没有这个意思。\n\n"
                            "对每个有问题的句子，按这个格式写（**最多 3 条，按严重程度排序**）：\n"
                            "【第N条】\n"
                            "位置：<照抄摘要里那几个字>\n"
                            "依据：<原文是怎么说的，引原句；如果原文压根没有这层意思，写「原文无此意」>\n"
                            "改成：<按原文的意思应该怎么写，写到能直接替换>\n\n"
                            "⚠️ 不要写分析、不要写论证、不要评价文笔。只列位置/依据/改成。\n"
                            "⚠️ 所有句子都有原文依据，就只回两个字：无问题。\n\n"
                            + _rv_reverse +
                            # 2026-12-04 用户指正：v4-090 的 source 字段就是「头条号“红辣椒评论”」，
                            # URL 是 toutiao.com，文章确实发在那个头条号上。
                            # 据此判"应写红网"是多管闲事。同类情况评测集里有 3 条。
                            "🚫 **不要改来源的写法，来源不归你管。**\n"
                            "　 摘要开头的「据XX报道/刊文称/发表评论性文章称」由采集时的来源信息决定，\n"
                            "　 那才是文章的实际发布位置。原文文末的「出品｜XX」「XX栏目」「本文为XX原创」\n"
                            "　 只是转载时带过来的版权声明，**不能据此反推来源**。\n"
                            "　 除非原文通篇没有任何发布平台痕迹且来源明显写成了人名/域名，否则不要动它。"}], timeout=120)
                        if _rv.ok:
                            _review_notes = (_rv.text or '').strip()
                            _no_issue = (_review_notes.startswith('无问题')
                                         or '【第1条】' not in _review_notes)
                            if _review_fix_enabled() and not _no_issue:
                                _rf = self._chat([{"role": "user", "content":
                                    "下面这条摘要被编辑指出了问题。**只改被指出的地方，其余一字不动。**\n\n"
                                    "原摘要：\n" + summary + "\n\n"
                                    "编辑意见：\n" + _review_notes + "\n\n原文：\n" + (article_content or '')[:4000] + "\n\n"
                                    "要求：\n"
                                    "1. **每一条都必须改到**；\n"
                                    "2. **是替换，不是添加**——把原来那句删掉再换成新的，"
                                    "不要新旧两句都留着（实测曾写成「据头条号X称，据红网X称」双重来源）；\n"
                                    "3. 只改涉及问题的句子，其他句子原样保留，不要重写全文；\n"
                                    # 2026-12-05 实测（v4-086）：改稿把「就业难在结构而非总量」（16字）
                                    # 换成「稳就业面临多重挑战，结构性就业矛盾凸显，须以…」（24字），
                                    # 删错是对的，但补得比原文长，还把"结构性就业矛盾凸显"写了两遍。
                                    # 根子：它只知道"删掉什么"，不知道"这个位置该多长"。
                                    "4. **改完的句子不能比原来长**：删掉一个判断，就用最短的方式"
                                    "接上原句的语势（比如直接删掉那半句，不要另起一句新的）；"
                                    "不要因为删了一个论断就补一句更长的概括；\n"
                                    "5. 全文总字数与原摘要接近（±5 字），不要越改越长；\n"
                                    "6. 给了「改成」的，**照它改**，不要换一种说法。\n"
                                    "只输出修改后的摘要正文，不要任何解释、不要标题。"}], timeout=120)
                                if _rf.ok and _rf.text.strip():
                                    _fixed = _rf.text.strip()
                                    _hz_old = len(re.sub(r'[^\u4e00-\u9fa5]', '', summary))
                                    _hz_new = len(re.sub(r'[^\u4e00-\u9fa5]', '', _fixed))
                                    if _hz_new >= 25 and abs(_hz_new - _hz_old) <= max(30, int(_hz_old * 0.35)):
                                        summary = _fixed
                                        logger.info("[语义·定点修改] %d→%d 字", _hz_old, _hz_new)
                                        # 2026-12-05 实测（v4-073）：改稿把「不在赚钱」换成
                                        # 「如果只看收入好像不划算，但还有另一层意义」——
                                        # 意思对了，但字数从 226 涨到 272，超了计划上限 244。
                                        # 35% 偏离阈值拦不住（只涨 20%）。
                                        # 处理：超上限就再压一次，而不是丢弃——丢弃会退回错的版本。
                                        _hi_cap = _len_plan.get('hi') or 0
                                        if _hi_cap and _hz_new > _hi_cap:
                                            try:
                                                _sq = self._chat([{"role": "user", "content":
                                                    "把下面这条摘要压缩到 " + str(_hi_cap - 5) + " 字以内。\n\n"
                                                    + summary + "\n\n"
                                                    "要求：\n"
                                                    "1. **只删次要信息**（并列的数字、举例、流程细节、修饰语），"
                                                    "保留判断句和结论；\n"
                                                    "2. 不要改变任何事实，不要把判断改没了；\n"
                                                    "3. 不要重写，就在原文上删；\n"
                                                    "只输出压缩后的摘要正文。"}], timeout=90)
                                                if _sq.ok and _sq.text.strip():
                                                    _s2 = _sq.text.strip()
                                                    _h3 = len(re.sub(r'[^\u4e00-\u9fa5]', '', _s2))
                                                    if 25 <= _h3 <= _hi_cap:
                                                        summary = _s2
                                                        logger.info("[语义·超限压缩] %d→%d 字（上限%d）",
                                                                    _hz_new, _h3, _hi_cap)
                                                    else:
                                                        logger.warning("[语义·压缩失败] %d 字，保留原修改", _h3)
                                            except (AttributeError, NameError, ImportError, UnboundLocalError):
                                                raise
                                            except Exception as _se:  # noqa: BLE001
                                                logger.warning("[语义·压缩异常] %s", str(_se)[:100])
                                    else:
                                        logger.warning("[语义·修改被丢弃] 字数偏离 %d→%d，疑似重写",
                                                       _hz_old, _hz_new)
                    except (AttributeError, NameError, ImportError, UnboundLocalError):
                        raise
                    except Exception as _e:  # noqa: BLE001
                        logger.warning("[语义·审判] 失败，保留原稿：%s", str(_e)[:120])

                    # ── ④ 取舍重写（2026-12-05 第二次改，从"修剪"改成"重写"）──────
                    #
                    # ## 为什么从"修剪"改成"重写"
                    #
                    # 第一版是"在这条摘要上做取舍"——实测无效：
                    # f2 京东家政的稿子里，「AI识别操作流程」照样在，而它正是该删的。
                    # 原因：**修剪时模型的注意力在"哪些能删"，不在"读者到底要什么"**，
                    # 它倾向于保留已有内容（沉没成本）。
                    #
                    # 实测有效的问法是**重写**：直接问"这篇文章压成一条简报，
                    # 你会怎么写？读者一天看几十条，他只关心这事有多大"。
                    # 同一个模型，这个问法下把 f2 压到 139 字，砍掉的 9 类理由全部成立
                    # （"技术多先进不改变就业体量""企业内部作业规范，领导不需要判断"）。
                    #
                    # 差别在哪：**修剪是"减法"，模型舍不得；重写是"从零开始"，模型不留恋。**
                    if _trim_enabled():
                        try:
                            # ══════════════════════════════════════════════════
                            # 2026-12-05 三次实测后**回退**：字数参数保持原样（只传 max_length）。
                            #
                            # 试过三版，全部比"不改"差：
                            #   ① cap 设成 P50        → 中位比 1.00→0.86，报道类 0.81（砍过头）
                            #   ② 下界提到 P50×0.75   → 0.89
                            #   ③ 下界放宽到 P50×0.65 → 0.92，但评述类掉到 0.85
                            # 而"只改 slim 提示词里的字数表述"那一版是 1.00 / 报道1.05，是唯一持平的。
                            #
                            # 教训：**这一步（拿原文重写）对字数很敏感，但它判断"该留什么"
                            # 比判断"该写多长"准得多。用字数参数去拧它，会把信息一起拧掉**
                            # （c2-08 把"需注意7万月薪…"整段删了，c2-13 从 197 砍到 137）。
                            # 所以：字数交回给 slim 提示词管，这一步只管取舍，不管长度。
                            # ══════════════════════════════════════════════════
                            _cap = max_length or 200
                            _goal = 0
                            # 来源表述必须原样保留——重写最容易把「据XX报道」写丢或写错。
                            # 从原摘要里截取开头的来源短语，直接告诉模型"照抄这个开头"。
                            _m_lead = re.match(r'^(据[^，。]{2,40}?(?:报道|刊文称|发表评论性文章称|发文称)[，,])', summary or '')
                            _lead_prefix = _m_lead.group(1) if _m_lead else ''
                            _tr = self._chat([{"role": "user", "content":
                                "你是报社夜班编辑。下面这篇原文要压成一条 **"
                                + str(_cap) + " 字左右** 的简报摘要，给每天看几十条简报的领导看。\n\n"
                                "原文：\n" + (article_content or '')[:4000] + "\n\n"
                                "**读者只关心一件事：这事对就业意味着什么、有多大。**\n"
                                "他不关心这家单位怎么把事做得更好——技术多先进、流程多规范、"
                                "标准怎么细、设施怎么全、人物故事多感人，这些都不改变他对"
                                "「这事有多大」的判断，**一律不写**。\n\n"
                                "要写的是：核心事实（谁做了什么）、规模数据、政策或机制名称、"
                                "解决什么问题。\n\n"
                                "另外：\n"
                                "1. **缩写词要解释**（「1131」「双高」这类，读者看不懂等于没写）；\n"
                                "2. 并列的名单（一串专家、一串项目名）最多留一两个；\n"
                                "3. **不许编**：原文没有的事、人、数据一律不写；\n"
                                "4. 开头按这个格式：\n"
                                + ("   " + _lead_prefix + "\n" if _lead_prefix else "") +
                                "5. 一段式，不换行。\n\n"
                                # 2026-12-05 补（提示词工程师指出）：这一段是全流程最后一关，
                                # 它拿原文整篇重写并替换 summary，所以 slim 里那些文风规则
                                # （首句/句数/并列合并/末句落点/原文叫法）**全靠这里再讲一遍**，
                                # 否则前面 3400 字的雕琢被这一遍冲掉。
                                "**文风（很重要，前面几遍写对了这里别写坏）**：\n"
                                "· 首句写这条新闻最要紧的那一件事，不要空壳评价句"
                                "（不写「XX标志着…」「XX体现了…」「这说明了…」）；\n"
                                "· **句数**：报道类 3 句左右、评述类 4 句左右，"
                                "宁可少说一句，不要拿评价句凑数；\n"
                                "· **并列同类一律合并**：三个专家说同一件事 → 只写一句，不列三遍名字；\n"
                                "· 机制/做法的名称**用原文的叫法**，不要概括成「建立机制」「多措并举」；\n"
                                "· **末句**落在要点上，不要停在「下一步将…」「会议结束」这类程序性话语；\n"
                                + ("· 这是评论文章：**必须保留作者的核心判断**，不能重写成纯事实播报。\n"
                                   if article_type == '评述类' else
                                   "· 这是新闻报道：只转述事实，不要自己下结论、发议论。\n")
                                + "\n直接输出摘要正文，不要解释、不要标题。"}], timeout=150)
                            if _tr.ok and _tr.text.strip():
                                _t_new = _tr.text.strip()
                                # 去掉模型可能加的解释性前缀（"摘要："之类）
                                _t_new = re.sub(r'^(摘要[:：]|以下是[^\n]{0,20}[:：])\s*', '', _t_new)
                                _hz_t1 = len(re.sub(r'[^\u4e00-\u9fa5]', '', _t_new))
                                _hz_t0 = len(re.sub(r'[^\u4e00-\u9fa5]', '', summary))
                                # 接受条件（2026-12-05 修正）：
                                # · 下界按 **P50×0.75** 算 —— 低于它说明砍太狠会丢信息。
                                #   第一版用 _cap(P75)*0.55，对 P50=176 的档松到 120 字都收，
                                #   结果 c2-05 从 151 砍到 120 被放行（实测 20 条全线偏短）。
                                # · 上界按 P75×1.05。
                                # 接受条件（回退到初始口径）：
                                # · 不能短到丢信息（低于上限的 55% 说明砍太狠）
                                # · 不能超上限 15%
                                _lo_ok = _hz_t1 >= max(60, int(_cap * 0.55))
                                _hi_ok = _hz_t1 <= int(_cap * 1.15)
                                if _lo_ok and _hi_ok:
                                    summary = _t_new
                                    logger.info("[取舍·重写] %d→%d 字（上限%d）",
                                                _hz_t0, _hz_t1, _cap)
                                else:
                                    logger.warning("[取舍·重写被丢弃] %d 字不在 [%d,%d] 区间，保留原稿 %d 字",
                                                   _hz_t1, max(60, int(_cap * 0.55)),
                                                   int(_cap * 1.15), _hz_t0)
                        except (AttributeError, NameError, ImportError, UnboundLocalError):
                            raise
                        except Exception as _te:  # noqa: BLE001
                            logger.warning("[取舍·重写] 异常，保留原稿：%s", str(_te)[:120])

                _res = self._post_process(title, summary, news_source, max_length,
                                           article_type, url=url, content=article_content)
                # 2026-12-03 加，用于验证纠错重写有效性：把「偏长重写」的观测值透出到结果里，
                # 让 run_verify3 等跑批脚本能统计"触发几条、平均压掉多少字"。
                # 未触发时：length_overflow_retried=False，chars_before_retry=0（不适用），
                # chars_after_retry=本条最终字数——这样"触发组/未触发组"的字数可直接对比。
                # 2026-12-03 改：**两组同源**——一律取定稿 `summary` 的字数，不再从重写分支里
                # 搬中间值。原因：只要上游还有任何后置步骤（如 impl_measure 的措施句修补），
                # "触发组取重写分支的中间值、未触发组取最终值"就会口径不一，两边都不可比。
                # 现在这个字段只有一个赋值源，谁再加后置步骤都不影响。
                # 口径：纠错/修补之后的定稿字数，不含 _post_process 里的定向删句。
                # 审稿前的初稿（2026-12-04，仅 REVIEW=1 时有值）。
                # 为什么放在这里而不是 _post_process 里：_post_process 是另一个函数，
                # 拿不到 generate_summary 的局部变量 _gen_before_review。
                # 为什么必须存：跨运行对比不可靠（模型有随机性，实测 A/B 两组
                # 37 条里 0 条相同、字数差中位 19 字），只有同一次运行内才可比。
                if _gen_before_review:
                    _res['gen_before_review'] = _gen_before_review
                _res['length_overflow_retried'] = bool(_len_over_retried)
                _res['chars_before_retry'] = int(_chars_before_retry)
                _res['chars_after_retry'] = len(re.sub(r'[^\u4e00-\u9fa5]', '', summary))
                # 措施句注入标记（2026-12-03）：便于统计触发率与按需回退。
                # ⚠️ 与上面 chars_after_retry 的交互：若将来打开 MEASURE_PATCH=1，未触发偏长纠错的
                # 那批会用「修补后的 summary」算字数（差值 = 候选句与被换数字句的长度差，≤40 字）；
                # 默认关闭时两者完全一致，不影响 impl_lenverify 的长度分布统计。
                _res['measure_injected'] = bool(_measure_injected)
                _res['measure_replaced'] = _measure_replaced or ''
                # 原标题本身不合格（太抽象/太散）时，把原因透给前端提示人工改写
                _res['title_warning'] = _t_reason if _t_level == 'suspect' else ''
                # 三类"主观判断"只给人工提示，不自动重写（元规则：规则只挡硬伤）
                _hints = []
                if _concept_hint:
                    _hints.append(_concept_hint)
                _vp = self._viewpoint_hint(summary, article_type)
                if _vp:
                    _hints.append(_vp)
                if _hints:
                    _res['content_warning'] = '；'.join(_hints)
                return _res
        except (AttributeError, NameError, ImportError, UnboundLocalError):
            # ⚠️ 2026-12-01（红队评审结论）：这四类**是我们自己的代码错**，不是 API 失败。
            # 原来它们被下面的 `except Exception` 接住 → 静默降级成模板模式，
            # 症状是"输出变成了原文截取"，而日志里只有一句 degraded——看不出是代码 bug。
            # 今天两次真实事故都栽在这里：
            #   ① 批量删代码误删 `_check_topic_consistency` → 全批 10/10 降级
            #   ② 误删 `_VIEWPOINT_VERBS` → 静默失效，连降级都没有
            # 所以：编程错误必须**冒泡**，让接口层 500、让批次整体失败。
            # 这符合项目规矩"失败必须可见"——宁可红着脸报错，也不静默出一批废稿。
            raise
        except Exception as e:
            # ⚠️ 2026-11-30：原来这里是 `except Exception: pass` —— **静默降级**，
            # 导致 API 欠费/限流时系统悄悄输出模板模式的结果，外部完全看不出，
            # 评测时会把模板模式误当成 LLM 输出、据此得出错误结论（本次就踩了：
            # 误判"字数校验不生效、截断没生效"，真因是百炼账户欠费 Arrearage）。
            # 现在：① 记录原因到日志 ② 结果里带 degrade_reason ③ 接口层统计降级条数。
            _reason = f'{type(e).__name__}: {str(e)[:160]}'
            logger.error("[LLM 调用失败，降级模板模式] title=%r url=%s 原因=%s",
                         article_title, url, _reason)
            _res = self._template_generate(article_data, feedback_rules, article_type)
            _res['degraded'] = True
            _res['degrade_reason'] = _reason
            return _res
        # 走到这里说明首次调用没拿到可用结果。
        # 2026-12-02：_chat 失败时**不抛异常**（返回 LLMResult），所以要显式带上原因，
        # 否则欠费/限流会在这里变成一句无从追查的"未知失败"。
        _llm_err = locals().get('_first_err') or ''
        _reason = (_llm_err or 'LLM 未返回可用结果').strip()[:200]
        logger.error("[LLM 调用失败，降级模板模式] title=%r url=%s 原因=%s",
                     article_title, url, _reason)
        _res = self._template_generate(article_data, feedback_rules, article_type)
        _res['degraded'] = True
        _res['degrade_reason'] = _reason
        return _res

    @staticmethod
    def _insufficient_content(article_data: Dict, article_type: str,
                              reason: str = '') -> Dict:
        """原文内容不足时返回明确提示，绝不编造（关键防幻觉护栏）。

        reason：2026-12-02 新增。付费墙、版面目录等"抓到了但没内容"的情形，
        用自己的原因说明，不要笼统说"少于30字"。
        """
        url = article_data.get('url', '') or ''
        title = (article_data.get('title') or '').strip() or '素材内容不足'
        if reason:
            msg = (f'⚠️ 已停止生成以避免编造：{reason}。'
                   '请补充原文，或在「手动粘贴字幕/文稿」框粘贴正文后重试。')
        else:
            msg = ('⚠️ 该素材原文内容不足（少于30字），已停止生成以避免编造。'
                   '请补充原文，或在「手动粘贴字幕/文稿」框粘贴视频字幕/简介后重试。')
        return {'title': title, 'summary': msg,
                'full_text': f"{title}\n{msg}",
                'article_type': article_type, 'url': url, 'insufficient': True}

    # ============ 解析与后处理（复用 api_client 逻辑）============
    @staticmethod
    def _parse_json(text: str, default_title: str):
        """从 LLM 返回中解析 JSON；失败用回退解析"""
        m = re.search(r'\{[^{}]*\}', text, re.DOTALL)
        if m:
            try:
                j = json.loads(m.group())
                return j.get('title', '').strip(), j.get('summary', '').strip()
            except Exception:
                pass
        return QwenClient._fallback_parse(text, default_title)

    @staticmethod
    def _fallback_parse(text: str, default_title: str):
        """JSON 解析失败时的回退（复用 api_client._fallback_parse）"""
        lines = [l.strip() for l in text.split('\n') if l.strip()]
        title = default_title
        summary_parts = []
        in_summary = False
        for line in lines:
            if any(k in line for k in ['标题', 'title']):
                if ':' in line or '：' in line:
                    title = line.split(':', 1)[-1].split('：', 1)[-1].strip().strip('"').strip("'")
                    continue
            if any(k in line for k in ['摘要', 'summary', '正文']):
                in_summary = True
                if ':' in line or '：' in line:
                    c = line.split(':', 1)[-1].split('：', 1)[-1].strip()
                    if c:
                        summary_parts.append(c)
                continue
            if in_summary or (not title.startswith('http') and len(line) > 20):
                summary_parts.append(line)
        summary = ''.join(summary_parts).strip() or text.strip()
        return title, summary

    # ============ 编造/归属错误兜底：删掉那个分句（2026-12-02）============
    @staticmethod
    def _strip_fabricated_attribution(text: str, source: str) -> str:
        """把"专家表示，…""XX负责人指出，…"这类**原文没有该发言主体**的分句整句删掉。

        为什么必须做确定性删除：实测纠错链重写后，模型会把「张某某认为」改成「专家表示」
        就过关（"不比原来多"判据被绕过），但归属依然是假的——原文根本没有专家说过这话。
        编辑标准 30 篇里 0 篇用裸泛指主语，都是用具体人名。所以：
        · 原文里没有"专家/负责人/业内人士"这类词，摘要里出现 → 该分句删掉
        · 原文里有具名表态（高艳指出/张进建议），摘要却写"专家建议" → 该分句删掉
          （信息没错但归属丢了，删掉比留着假归属好；具名内容本应由模型写人名，删了是惩罚）

        ⚠️ 只删"主语+表态动词+宾语"这**一个**分句，不动其他句子。
        """
        if not text or not source:
            return text

        _VERB = (r'(?:表示|指出|认为|强调|建议|提出|介绍|分析|提醒|呼吁|坦言|透露)')
        _VAGUE = (r'(专家|业内人士|有关负责人|相关负责人|观察人士|学校负责人|学院负责人|'
                  r'企业负责人|部门负责人|项目负责人|校长|院长|主任|局长)')
        _orig = text

        def _drop(m):
            subj = m.group(1)
            # 原文真的写了这个主体（且后面确实在表态）→ 放行
            if subj in source:
                pos = source.find(subj)
                if re.search(_VERB, source[pos:pos + len(subj) + 40]):
                    return m.group(0)
                # 原文有这个主体但没表态 → 归属假，删
                return ''
            # 原文根本没有这个主体：删掉。
            # 原文有具名发言人时也删——写"专家建议"丢了谁说的，属于归属错误，
            # 宁可少这一句，也不留一个查不到出处的归属。
            return ''

        # 分句定位：不能依赖前一个字符（"据XX报道，专家建议…"里"专家"前面是逗号，
        # 但来源前缀本身也有逗号，用 (?<=[。；]) 会漏）。改用"句首或任意标点之后"。
        text = re.sub(
            r'(?:(?<=[。；，])|^)\s*' + _VAGUE + r'\s*' + _VERB + r'[^。；]*[。；]?',
            _drop, text)
        # 收拾可能出现的空句、连续标点
        text = re.sub(r'。{2,}', '。', text)
        text = re.sub(r'^[。；，\s]+', '', text)
        text = text.strip()
        # 保底：删完只剩残句（<80 字 或 比原文少一半以上）→ 放弃删除，保留原稿。
        # 实测 v3-06 从 98 字删到 37 字，只剩"据中国青年报报道，同时，这些建议旨在…"，
        # 比留着假归属还糟——删句是修小毛病，不能把稿子删残。
        # 80 字这条线：v3-03（125→97）该删就删，删完仍是完整意思；
        # v3-06（98→37）删完只剩半句，必须放弃。
        if len(re.sub(r'[^\u4e00-\u9fa5]', '', text)) < 80 or \
                len(text) < len(_orig) * 0.4:
            return _orig
        return text

    # ============ 定向清除第三方措辞（2026-12-02 用户硬规则）============
    @staticmethod
    def _strip_third_person_attribution(text: str) -> str:
        """把「文章指出，」「作者认为，」这类主语短语直接删掉，保留其后的判断句。

        用户明确要求：文章指出 / 文章发现 / 作者认为 / 本文认为 这类第三方措辞一律不许出现。
        它们的作用是给作者自己的论述硬安一个主语；删掉主语，后面那句判断本身成立。
        例：「…体现了政策的精准度。文章认为，从"无法可依"到"有据可循"，新规是重要进步。」
          → 「…体现了政策的精准度。从"无法可依"到"有据可循"，新规是重要进步。」

        为什么不用模型重写：实测重写后模型会把「文章指出」换成「文章认为」照样过关。
        纯字符串删除是确定性操作，零幻觉、零成本、可验证。

        ⚠️ 必须保护合法来源表述：「据XX发表评论性文章称」「刊文称」——这些不是第三方措辞。
        """
        if not text:
            return text

        # 主语：文章/该文/本文/原文/作者/笔者/这篇(文章/报道)；不含「报告」「数据」——
        # 那是正当的第三方数据引述（"报告显示"），不属本条禁令范围。
        _SUBJ = r'(?:这篇|该|本)?(?:文章|报道|作者|笔者)'
        _VERB = r'(?:指出|认为|发现|强调|表示|提出|分析|直言|坦言|提醒|呼吁|主张|倡议|建议|呼吁|论述|写道)'

        # ① 主语在句首或标点后：「。文章认为，」/「，作者指出：」→ 连标点一起收，只留判断句
        text = re.sub(r'(?<=[。！？；])' + _SUBJ + _VERB + r'\s*[，,：:]\s*', '', text)
        # ② 主语在句中（前面不是句末标点时，保留前面的逗号）
        text = re.sub(r'[，,]\s*' + _SUBJ + _VERB + r'\s*[，,：:]\s*', '，', text)
        # ③ 句首无标点的情形
        text = re.sub(r'^' + _SUBJ + _VERB + r'\s*[，,：:]\s*', '', text)

        # 兜底：反复套用（模型爱写"文章认为，文章指出，"这种叠用）
        for _ in range(3):
            _n = re.sub(r'(?<=[。！？；])' + _SUBJ + _VERB + r'\s*[，,：:]\s*', '', text)
            _n = re.sub(r'[，,]\s*' + _SUBJ + _VERB + r'\s*[，,：:]\s*', '，', _n)
            if _n == text:
                break
            text = _n

        # 收拾残留：连续逗号、句首逗号
        text = re.sub(r'，+', '，', text)
        text = re.sub(r'^[，,]\s*', '', text)
        return text.strip()

    # ============ 全中文符号规范化（覆盖输出与一键复制）============
    @staticmethod
    def _normalize_chinese_punct(text: str) -> str:
        """将标题/摘要中的 ASCII 标点统一转为中文全角符号，引号做配对转换。
        保护 URL / 小数 / 比例 / 时间，绝不破坏（否则会乱码或断链）。
        作用点：_post_process（LLM 模式）与 _template_generate（模板模式）的输出，
        保证后端落库的 title/summary 即为全中文符号，前端一键复制直接继承。
        """
        if not text:
            return text
        # 1) 保护 URL（http/https/www 起，连续非空白），避免在 URL 内改符号
        urls = re.findall(r'https?://[^\s]+|www\.[^\s]+', text)
        _url_ph = []
        for i, u in enumerate(urls):
            ph = f'\x00U{i}\x00'
            text = text.replace(u, ph, 1)
            _url_ph.append((ph, u))
        # 2) 保护 小数 / 比例 / 时间（含 . 或 : 且两侧为数字），避免 188.9→188。9、77:1→77：1
        _protected = []
        def _protect(m):
            ph = f'\x00N{len(_protected)}\x00'
            _protected.append((ph, m.group(0)))
            return ph
        text = re.sub(r'\d+(?::\d+){1,2}(?:\.\d+)?|\d+\.\d+', _protect, text)
        # 3) 引号配对转换：ASCII " 与 ' 交替转成中文 “ ” / ‘ ’；已存在中文引号不动
        def _conv_quotes(s, ascii_q, left_cn, right_cn):
            out, depth = [], 0
            for ch in s:
                if ch == ascii_q:
                    out.append(left_cn if depth % 2 == 0 else right_cn)
                    depth += 1
                else:
                    out.append(ch)
            return ''.join(out)
        text = _conv_quotes(text, '"', '“', '”')
        text = _conv_quotes(text, "'", '‘', '’')
        # 3b) 引号配对校正（2026-12-03 修）：
        #     _conv_quotes 按「出现顺序奇偶」分配左右，前提是 ASCII 引号成对。
        #     但模型输出常常残缺（实测 v4-072 只输 3 个引号，语义需要 4 个），
        #     奇偶一乱，全角引号就左右颠倒，出现「从”陪聊“滑向」。
        #
        #     处理策略（保守，不猜）：
        #       ① 数量为偶数 → 按顺序重排成「“ ” “ ”」，一定正确；
        #       ② 数量为奇数 → **删掉最后一个**。因为无法知道它该闭合在哪，
        #          猜错会造出跨句的假引号（比少一个引号更糟）；
        #          删掉最后一个通常正好是那个"没有配对的开口"。
        def _fix_quote_pairs(s, left_cn, right_cn):
            pos = [i for i, ch in enumerate(s) if ch in (left_cn, right_cn)]
            if not pos:
                return s
            drop = set()
            if len(pos) % 2 == 1:
                drop.add(pos[-1])          # 奇数 → 丢最后一个
                pos = pos[:-1]
            out, n = [], 0
            for i, ch in enumerate(s):
                if i in drop:
                    continue
                if ch in (left_cn, right_cn):
                    out.append(left_cn if n % 2 == 0 else right_cn)
                    n += 1
                else:
                    out.append(ch)
            return ''.join(out)
        text = _fix_quote_pairs(text, '“', '”')
        text = _fix_quote_pairs(text, '‘', '’')
        # 4) 省略号 / 破折号
        text = re.sub(r'\.{3,}', '……', text)
        text = re.sub(r'(?<!-)-{2}(?!-)', '——', text)
        # 5) 其余 ASCII 标点 → 中文
        _repl = {
            ',': '，', ';': '；', ':': '：', '?': '？', '!': '！',
            '.': '。', '(': '（', ')': '）', '[': '【', ']': '】',
            '<': '《', '>': '》',
        }
        text = ''.join(_repl.get(ch, ch) for ch in text)
        # 6) 还原受保护的小数/比例/时间、URL（顺序无关，占位符互不重叠）
        for ph, val in _protected:
            text = text.replace(ph, val)
        for ph, u in _url_ph:
            text = text.replace(ph, u)
        return text

    @staticmethod
    def _norm_title_cmp(s: str) -> str:
        """标题比对归一化：去空白与各类引号差异（LLM 可能把直角引号转成弯引号）。"""
        return re.sub(r'[\s　"\'“”‘’「」『』]', '', s or '')

    @classmethod
    def _title_faithful(cls, title: str, content: str) -> bool:
        """校验改写后的标题是否忠于原文：其中的机构名与数字必须能在原文找到。"""
        if not content:
            return True
        t = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', title or '')
        c = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', content)
        orgs = re.findall(r'[\u4e00-\u9fa5]{2,10}(?:大学|学院|公司|集团|银行|医院|研究院|厅|局|委|部|中心)', title or '')
        for o in orgs:
            if o not in content:
                return False
        nums = re.findall(r'[0-9０-９]+(?:\.[0-9]+)?', title or '')
        for n in nums:
            if n not in content and n.replace('0', '') not in content:
                return False
        # 标题主干词必须能在原文找到（避免"移花接木"）。
        # ⚠️ 2026-11-30 修正：原实现要求「标题前 10 字整体包含于原文」，
        #   实测 2278 条真实标题里 **69.6% 会被判不忠实** —— 改写过的标题本就不会整体照搬，
        #   这条规则一直在误杀合格改写、把标题无谓回退成原标题。
        #   改为 4-gram 覆盖率（真实标题实测 P25=29%、P50=71%），
        #   取 0.25 只拦「几乎没有词能对上」的明显编造。
        core = t
        if len(core) >= 6:
            grams = {core[i:i + 4] for i in range(len(core) - 3)}
            if grams:
                hit = sum(1 for g in grams if g in c)
                if hit / len(grams) < 0.25:
                    return False
        return True

    @classmethod
    def _finalize_title(cls, llm_title: str, real_title: str, news_source: str,
                        article_type: str, content: str = '',
                        allow_rewrite: bool = False) -> str:
        """标题定稿（对齐真实日报单条版式），返回「前缀+事件」（不含【】）。

        原则（保住"标题忠实"这条底线）：**事件部分一律用抓取到的真实标题，模型只允许在前缀
        位置加分**。具体：
          · LLM 生成的标题若 = 真实标题 + 一小段前缀（主体/地区），采纳它；
          · 否则（模型改写、精简、编造）一律回退真实标题——宁可少个前缀，也不让标题凭空变形。
        再按类型定前缀：评述类用【媒体名+类别：】，报道类用【主体/地区：】（并做冗余剔除与
        省级上提，见 _normalize_subject_prefix）。
        """
        src = (news_source or '').strip()
        # 2026-12-03 补：抓取到的标题常把多级栏目堆在一起，先折叠再进后续逻辑。
        # 实例：「西安网评述：西安网网评：西安网网评：西安网评：引才承诺不是橡皮泥…」
        # 只折叠「≥2 段连续前缀」的堆叠，单段前缀（正常刊文格式）不动。
        if real_title:
            real_title = _collapse_repeated_title(real_title)
        real = QwenClient._clean_title_raw(real_title, src) if real_title else ''
        # 抓报纸电子版页面时，标题常是报纸名本身（「工人日报」「中工网」），
        # 这类不能当事件标题用——否则会产出「中工网评述：工人日报」这种空标题。
        if real and QwenClient._title_unusable(real, src):
            real = ''
        cand = (llm_title or '').strip()
        if cand.startswith('【') and '】' in cand:
            cand = cand[cand.find('【') + 1: cand.find('】')].strip()
        # 去掉模型自带的媒体名+类别前缀（后面统一按类型重加）
        for _p in ([src + '评述：', src + '报道：', src + '刊文：', src + '：'] if src else []) \
                + ['评述：', '报道：', '刊文：', '评论：']:
            if cand.startswith(_p):
                cand = cand[len(_p):].strip()
                break

        # 拆出「模型加的前缀」与「事件部分」
        prefix, event = '', ''
        if cand and len(cand) >= 4:
            if not real:
                event = cand
            else:
                nr, nc = cls._norm_title_cmp(real), cls._norm_title_cmp(cand)
                # 采纳条件：真实标题逐字包含于模型标题（仅多出前缀），且前缀不长于 8 字
                if nr and nr in nc and len(cand) - len(real) <= 8:
                    idx = cand.find(real)
                    if idx == -1:
                        idx = len(cand) - len(real)   # 引号等差异导致定位失败时按长度切分
                    prefix = cand[:idx].strip().rstrip('：:').strip()
                    event = cand[idx:]
        if not event:
            event = real or cand
        if not event:
            return ''
        # 事件部分仍是报纸名/站点名（如「工人日报」）→ 从正文提炼一个像样的标题
        if QwenClient._title_unusable(event, src) and content:
            _cp = cls._core_phrase(content[:400])
            if _cp:
                event = _cp

        # —— 原标题不合格时（太抽象/太散/无明确主旨），允许模型整体改写 ——
        # 前提：模型标题必须比原标题更合格、忠于原文、且是"真改写"（没换内容只加前缀不算）。
        # 若模型没给出合格改写：**不加前缀、保持原标题不动**，由前端提示人工改写——
        # （否则会出现「陕西：春雷响」这种给不合格标题硬加前缀的更糟结果）
        _no_prefix = False
        if allow_rewrite and real:
            _lv_cand, _ = _title_quality(cand)
            _lv_real, _ = _title_quality(real)
            _real_core = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', real)
            _stale = False
            if len(_real_core) >= 3:
                _stale = _real_core in re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', cand)
            if cand and cand != real and not _stale and _lv_cand == 'ok' \
                    and _lv_real == 'suspect' and cls._title_faithful(cand, content):
                event = cand
            else:
                _no_prefix = True   # 模型没能真改写 → 保持原标题，等人工改

        # —— 报道类：定「主体/地区」前缀 ——
        if article_type != '评述类':
            if _no_prefix:
                return event          # 原标题不合格且模型未真改写 → 原样保留，交人工
            prefix = _normalize_subject_prefix(prefix, event, content)
            if not prefix:
                prefix = _extract_region_subject(real, (content or '')[:300])
            # ⚠️ 2026-12-01 修 bug：原文标题**本身已带「地区：」前缀**时不得再加一层。
            # `_extract_region_subject` 会从 real 开头把那个地区名再抽一遍，
            # 于是拼出「内蒙古：内蒙古：包头市…」「陕西：陕西：新城区…」。
            # 实测抽 10 条里 4 条中招（含市级/区级前缀的标题全部重复）。
            # 判据只用"开头 2~8 字 + 冒号且是省级名/与待加前缀同名"，不碰无前缀标题。
            # ⚠️ 2026-12-01 修第二个 bug：标题主语是「多地/全国」这类泛指时**不加地方前缀**。
            # 实测：「多地推出免费过渡住宿，让青年求职有『落脚地』」被加了「南昌：」前缀
            # ——正文讲南昌，但标题主语是"多地"，加前缀把综述型新闻窄化成一地消息，
            # 标题自相矛盾。判据是字面事实（标题里有没有泛指词），可以硬判。
            if re.search(r'多地|全国|各地|多省|跨省|多城|多个城市|多个省份', event):
                return event
            _pm = re.match(r'^([\u4e00-\u9fa5]{2,8})[：:]', event)
            if _pm:
                _p0 = _pm.group(1)
                if (_p0 == prefix or _p0 in _PROVINCES
                        or any(_p0.startswith(_pv) for _pv in _PROVINCES)):
                    return event
            return f"{prefix}：{event}" if prefix else event

        # —— 评述类：定「媒体名+类别」前缀 ——
        _mname = _clean_media_name(src)
        _kind = _pick_category(_mname, event, raw_source=src)
        if event.startswith(f"{_mname}{_kind}："):
            return event
        return f"{_mname}{_kind}：{event}"

    @staticmethod
    def _apply_gates(title: str, summary: str, url: str, content: str) -> tuple:
        """闸门二 + 闸门三：先做格式确定性修复，再做要素溯源分级。

        返回 (修复后摘要, 闸门信息)。gate_blocked 只在数字要素对不上原文时为真——
        数字是确定性硬伤，必须人工放行；机构/人名存疑只提示不拦截，避免因简称差异
        把正常条目全挡住。
        """
        fv = validate_format(title, summary, url)
        summary = fv['summary']
        findings = check_facts_detailed(summary, content) if content else []
        blocked = any(f.get('level') == 'critical' for f in findings)
        if blocked:
            level = 'critical'
        elif findings or not fv['format_ok']:
            level = 'warning'
        else:
            level = 'ok'
        return summary, {
            'format_ok': fv['format_ok'],
            'format_warning': fv['format_warning'],
            'format_fixed': fv['format_fixed'],
            'fact_warnings': [f['message'] for f in findings],
            'fact_findings': findings,
            'gate_blocked': blocked,
            'gate_level': level,
        }

    @staticmethod
    def _post_process(title: str, summary: str, news_source: str,
                      max_length: int, article_type: str, url: str = "",
                      content: str = "") -> Dict:
        """正则后处理兜底（复用 api_client 522-598 行逻辑）"""
        summary = summary.replace('\n', '').replace('\r', '')

        # 清理双重【】
        if title.count('【') > 1:
            inner = title.replace('【', '').replace('】', '')
            title = '【' + inner.strip() + '】'
        # 标题纯标题化：剥去【】及「媒体名+类别」来源前缀，仅留正文标题
        # （【】来源格式由前端复制层按 source 统一包裹，保证复制格式一致）
        src = (news_source or '').strip()
        pt = title
        if pt.startswith('【') and '】' in pt:
            pt = pt[pt.find('【') + 1: pt.find('】')]
        _cands = []
        if src:
            _cands += [src + '评述：', src + '报道：', src + '刊文：', src + '：']
        _cands += ['评述：', '报道：', '刊文：', '评论：']
        for _p in _cands:
            if _p and pt.startswith(_p):
                pt = pt[len(_p):].strip()
                break
        # 栏目前缀固定清单（专家观点/时评/评论员等栏目署名，须还原真实标题）
        for _p in _COLUMN_PREFIXES:
            if pt.startswith(_p):
                pt = pt[len(_p):].strip()
                break
        # 兜底：循环剥任意「≤15字非冒号串 + 评述/报道/刊文/评论 + ：」前缀（含作者名/媒体名多层前缀）
        while True:
            _new = re.sub(r'^[^：]{1,15}(评述|报道|刊文|评论)：', '', pt).strip()
            if _new == pt:
                break
            pt = _new
        title = pt
        # ===== 标题定稿（对齐真实日报单条版式）=====
        # 评述类：统一补回【媒体名+类别：】前缀（如「经济日报刊文：…」）。
        #   后端 title 自带日报式前缀，前端复制层与 docx 导出层才一致
        #   （此前只有前端复制层补前缀，导出的稿子缺前缀，与日报版式不符）。
        #   媒体名用清洗后的纯媒体名（日报写「经济日报刊文」，不写「头条号"经济日报"」）。
        # 报道类：保留 LLM 给出的【主体/地区：事件】前缀——上面的剥离逻辑只剥
        #   「媒体名+类别」与栏目署名，不会剥掉地区/机构前缀，故此处原样保留。
        if article_type == '评述类':
            _mname = _clean_media_name(src)
            _kind = _pick_category(_mname, pt, raw_source=src)
            title = f"{_mname}{_kind}：{pt}" if pt else f"{_mname}{_kind}"
        # 摘要来源表述规整：确保开头带「据{src}刊文称/发表评论性文章称/报道」
        _is_epaper = src in _EPAPER_NAMES or '刊文' in src or '电子报' in src or '日报' in src
        if article_type == '评述类':
            _lead = f"据{src}刊文称" if _is_epaper else f"据{src}发表评论性文章称"
        else:
            _lead = f"据{src}报道"
        _s = (summary or '').strip()
        if _s:
            if _s.startswith('据'):
                # 已带「据」开头：无论 LLM 写了报道/刊文称/发表评论性文章称，统一替换为
                # 当前类型应有的来源动词（评述类→发表评论性文章称/刊文称；报道类→报道），
                # 避免「评述标题 + 报道开头」这类前后不一致（LLM 可能给评述类写成「据XX报道」）。
                _body = re.sub(r'^据[^，。]{1,40}?(?:报道|刊文称|发表评论性文章称|评述)[，。]?', '', _s).strip('，。 ')
            else:
                _body = _s
            # B 修复：剥离引导句剥离后仍残留在正文开头的孤儿引号（模型引用原文首句自加的左引号，
            # 此前全代码无引号清理步骤，导致「称，"据」式游离引号残留）。来源自带配对引号位于 _lead，不在此处。
            while _body and _body[0] in '"\'“”‘’「」『』':
                _body = _body[1:].strip('，。 ')
            summary = f"{_lead}，{_body}" if _body else _lead
        # 摘要开头若带【】，移除（标题已有）
        if summary.startswith('【'):
            end = summary.find('】')
            if end != -1:
                summary = summary[end + 1:].strip()
        # 全中文符号规范化（覆盖输出与一键复制）：标题与摘要统一转中文标点/引号，
        # 保护 URL/小数/比例/时间后 ASCII 标点→中文（含来源名 "XX" 配对引号）。详见 _normalize_chinese_punct。
        title = QwenClient._normalize_chinese_punct(title)
        summary = QwenClient._normalize_chinese_punct(summary)

        # 定向清除第三方措辞（2026-12-02 用户硬规则）：把「文章指出，」「作者认为，」这类
        # 主语短语直接删掉，后面那句判断本身是完整的，删掉后语义不变。
        # 为什么用字符串删除而不是靠模型重写：实测 30 篇里 4 篇残留，纠错链重写后仍有
        # （模型把「文章指出」换成「文章认为」就过关）。删主语是确定性操作，零幻觉、零成本。
        summary = QwenClient._strip_third_person_attribution(summary)
        # 编造/归属错误兜底（2026-12-02）：纠错重写后仍残留的"专家表示""XX负责人指出"，
        # 直接把该分句删掉。为什么用确定性删除：实测重写往往把"张某某认为"改成"专家表示"
        # 就过关（"不比原来多"判据被绕过），而编造归属是硬伤，不能留。
        summary = QwenClient._strip_fabricated_attribution(summary, content)

        # 清理重复来源标记：仅移除「据XX报道 / XX刊文称」等来源前缀的重复出现，
        # 保留正文里合法的「报道指出 / 据报道显示」等用词，避免破坏语义。
        source_patterns = [
            (r'据[^报道]*?报道', '报道'),
            (r'[^\n，]{2,15}刊文称', '刊文称'),
            (r'[^\n，]{2,15}发表评论性文章称', '发表评论性文章称'),
        ]
        for pat, _ in source_patterns:
            matches = list(re.finditer(pat, summary))
            for mt in reversed(matches[1:]):
                summary = summary[:mt.start()] + summary[mt.end():]
        for kw in ['刊文称', '发表评论性文章称']:
            if summary.count(kw) > 1:
                for mt in reversed(list(re.finditer(r'，[^\n，]{2,15}' + kw, summary))):
                    summary = summary[:mt.start()] + summary[mt.end():]

        # 末尾完整性（2026-12-01 重做）
        # 原实现：仅当最后一个句号落在全文 80% 之后才截到句号，否则原样放过。
        # 实测后果：**每条批次都有 35%~60% 的摘要结尾不带标点**
        #   （r7 9/20、r10 7/20、r12 9/20、r13 12/20），导出到 Word 时是半截话。
        # 但"截到最后一句完整的话"这个做法不能照搬——若最后一句占全文比例较高，
        # 那一刀会砍掉大量已写内容，违反"绝不因纠错丢信息"。
        # 所以这里**只补句号、绝不截断**；"是不是真写断了"交给
        # format_validator 的结尾检查告警 + 人工核对（机器做能确定的事，人做判断）。
        if summary and summary[-1] not in '。！？.…':
            summary = summary.rstrip('，、；：,;: \t\u3000') + '。'
        # ⚠️ 2026-11-30 用户裁决：**不做硬性字数上限**——硬截断会把"该写到的内容"
        # 直接砍掉（长文被过短压缩）。现在只保留极端失控兜底：
        #   常规（≤软阈值 max_length）→ 一律放行；
        #   略超 → 交给上游 `_check_length_overflow` 触发一次「收紧重写」；
        #   极端（完全失控）→ 才截断，且截在句号边界。
        # 2026-12-02 修正兜底线：原 max(600, max_length*4) 在长文档可达 1116 字，
        # 实测出现 765/895 字的失控输出（v3-20/v3-21），完全没被拦。
        # 编辑真实分布（30 篇）：P90=311、最长 432 字。所以兜底线取 max(450, max_length*2)——
        # 450 已高于编辑历史最长记录，不会误杀合格长稿，只砍真正的失控。
        _hard_cap = max(450, max_length * 2)
        if len(summary) > _hard_cap:
            cut = _hard_cap
            last_punct = max(summary.rfind('。', 0, cut), summary.rfind('！', 0, cut),
                             summary.rfind('？', 0, cut))
            if last_punct > cut * 0.7:
                summary = summary[:last_punct + 1]
            else:
                summary = summary[:cut]
            logger.warning("[长度兜底截断] 原文%r 触发极端失控截断", title[:30])

        # ===== 闸门二 + 三：格式修复 + 要素溯源分级（数字硬伤标记拦截）=====
        summary, _gate = QwenClient._apply_gates(title, summary, url, content)
        # 拼接最终文本：标题行 → 摘要段 → 单独一行 URL（来源链接，url 为空则不加该行）
        if url:
            full_text = f"{title}\n{summary}\n\n{url}"
        else:
            full_text = f"{title}\n{summary}"
        _res = {'title': title, 'summary': summary, 'full_text': full_text,
                'article_type': article_type, 'url': url,
                **_gate}
        return _res

    @staticmethod
    def _detect_year_hallucination(summary: str) -> List[int]:
        """防幻觉：检测摘要中『未来取向动词 + 早于今年的年份』这类明显编造（如『预计到2025年』）。
        仅当未来动词后紧跟的年份 < 今年才判定，避免误伤原文正常引用。返回异常年份列表（去重）。"""
        cur = datetime.now().year
        bad = set()
        pat = re.compile(r'(?:预计|目标|将|计划|到|有望|拟|截止|至|到\s*底)\D{0,12}?(20\d\d)\s*年')
        for m in pat.finditer(summary or ''):
            try:
                y = int(m.group(1))
            except ValueError:
                continue
            if y < cur:
                bad.add(y)
        return sorted(bad)

    @staticmethod
    def _detect_cliche_drift(summary: str, original_content: str) -> bool:
        """**已停用（2026-12-05）**，永远返回 False。

        原判据：`_CLICHE_PATTERNS`（16 词）+ `_FREE_FAB_PATTERNS`（6 正则），
        命中且原文未出现 → 判"编造套话"。

        实测（红蓝辩论 + 我核过）：
        · 16 词里 5 个是议题词或正常词（高质量就业/青年就业/青年群体就业/科技革命/产业变革）；
        · 3 条命中 3 条误报：v3-18「开发青年就业见习岗位4700个」是事实句被判套话，
          v4-105「青年就业焦虑」这五个字就在标题里；
        · 6 条正则 3 条从未触发。

        它想解决的"写了原文没有的套话"，审稿的逐句对质已覆盖（问"原文哪一句支持"），
        判据从"我列的词"变成"原文有没有"，更准。

        ⚠️ 保留函数体不删：3 处调用点，本项目历史上批量删代码导致过"全批降级"。
        """
        return False

    @staticmethod
    def _clean_title_raw(real: str, news_source: str = '') -> str:
        """还原真实标题：剥去【】、媒体名前缀、栏目前缀，仅留正文标题。
        用于替代 LLM 自由生成的标题，保证标题忠于原文（用户决策：忠实用真实标题）。"""
        t = (real or '').strip()
        # ① 剥首尾【】
        if t.startswith('【') and '】' in t:
            t = t[t.find('【') + 1: t.find('】')].strip()
        t = t.strip('【】').strip()
        # ①.5 剥「栏目/文体标识｜」前缀（如「社情民意｜深化陕西高等教育供给侧改革…」）：
        #     这类前缀是原文的栏目名，日报标题里不出现。仅当分隔符后紧跟文字时才剥，
        #     避免误伤「重庆|：荣昌…」这类本身含竖线的标题。
        t = re.sub(r'^[\u4e00-\u9fa5]{2,6}[｜|]\s*(?=[\u4e00-\u9fa5"“])', '', t).strip()
        # ①.6 剥站点名前缀（抓取页面标题常带 www.peopleapp.com / m.toutiao.com 之类）
        t = re.sub(r'^(?:[a-z]+\.)?(?:[a-z0-9-]+\.)+(?:com|cn|net|org|gov\.cn|app)(?=[\u4e00-\u9fa5])',
                   '', t).strip()
        # ①.7 剥标题末尾的报纸名（版面页抓到的标题形如「更需警惕的是隐形违法招聘 人民日报」）
        t = re.sub(r'\s+[\u4e00-\u9fa5]{2,6}(?:日报|晚报|时报|周报|刊报|新闻网|广播电视报)$', '', t).strip()
        # ② 媒体名前缀
        src = (news_source or '').strip()
        cands = []
        if src:
            cands += [src + '评述：', src + '报道：', src + '刊文：', src + '：']
        cands += ['评述：', '报道：', '刊文：', '评论：']
        for p in cands:
            if p and t.startswith(p):
                t = t[len(p):].strip()
                break
        # ③ 栏目前缀固定清单（专家观点/时评/评论员等栏目署名）
        for p in _COLUMN_PREFIXES:
            if t.startswith(p):
                t = t[len(p):].strip()
                break
        # ④ 兜底正则（媒体/作者多层前缀）
        while True:
            _new = re.sub(r'^[^：]{1,15}(评述|报道|刊文|评论)：', '', t).strip()
            if _new == t:
                break
            t = _new
        return t

    # ============ 模板模式生成（无 Key 降级）============
    def _template_generate(self, article_data: Dict, feedback_rules: List[str],
                           article_type: str) -> Dict:
        """无通义千问 Key 时的降级生成：基于来源与原文生成规范化简报"""
        content = article_data.get('content', '')
        source_raw = article_data.get('source', '未知来源')
        raw_title = article_data.get('title', '')
        url = article_data.get('url', '') or ''

        # 头条号 → 真实媒体映射
        m = re.search(r'头条号["\']([^"\']+)["\']', source_raw)
        if m:
            source = resolve_toutiao_media(m.group(1))
        else:
            source = source_raw

        # 取正文代表句作为摘要素材（分块：取前 N 块代表句 + 末尾块一句，保证不丢关键尾部信息）
        body = re.sub(r'^#.*$', '', content, flags=re.M)  # 去掉可能的标题行
        # 去掉正文开头已有的「据XX报道/刊文称」前缀，避免与生成前缀重复
        body = re.sub(r'^据[^，。]{1,30}?(?:报道|刊文称|发表评论性文章称|评述)[，。]?', '', body)

        chunks = self._split_into_chunks(body, max_chars=1200, overlap=150) if len(body) > 1200 else [body]
        head_picked = []
        for i, ch in enumerate(chunks[:2]):
            cs = [s.strip() for s in re.split(r'[。！？!?\n]', ch) if len(s.strip()) > 6]
            head_picked.extend(cs[:2])      # 前两块各取 2 句代表
        # 末尾块首句即关键尾部信息（单块长文取末句），预留预算优先保留
        tail_sent = ""
        last_cs = [s.strip() for s in re.split(r'[。！？!?\n]', chunks[-1]) if len(s.strip()) > 6]
        if last_cs:
            tail_sent = last_cs[0]
            if tail_sent in head_picked and len(last_cs) > 1:
                tail_sent = last_cs[-1]      # 与头部重复则改用末句
        # 字数预算：与 LLM 模式共用同一条实测曲线（平台+缓增+封顶），
        # 模板模式不再固定取 380 字（那比标准摘要长 30~80 字）。
        _tgt_str, _tgt_max = self._target_len(content, article_type)
        _mm = re.search(r'(\d+)', _tgt_str)
        _tgt = int(_mm.group(1)) if _mm else 150
        _lead_reserve = 22          # 给「据XX报道，」等引导句留位
        _lead_budget = max(60, _tgt - _lead_reserve)
        if head_picked or tail_sent:
            # 预留尾部预算，确保尾部关键信息不被从头截断丢掉
            tail_budget = max(40, int(_lead_budget * 0.35))
            head_budget = _lead_budget - tail_budget
            head_part = ''.join(head_picked)[:head_budget]
            lead = (head_part + tail_sent)[:_lead_budget]
        else:
            lead = content[:_lead_budget]

        # 标题忠实化（与 LLM 模式一致：直接用抓取到的真实标题，不截断/不另起）
        title_core = QwenClient._clean_title_raw(raw_title, source) if raw_title else ''
        # 抓取到的标题常常是报纸版面名/站点名（如「工人日报」「中工网」），这类不能当标题用
        if title_core and QwenClient._title_unusable(title_core, source):
            title_core = ''
        if not title_core:
            title_core = self._core_phrase(lead)
        # 后端 title 一律为「前缀+事件」（不含【】）：前端复制层与 docx 导出层各自包【】，两条路幂等。
        if article_type == '评述类':
            _mname = _clean_media_name(source)
            _kind = _pick_category(_mname, title_core, raw_source=source)
            title = f"{_mname}{_kind}：{title_core}" if title_core else f"{_mname}{_kind}"
            if '刊文' in source or '电子报' in source:
                summary = f"据{source}刊文称，{lead}。"
            else:
                summary = f"据{source}发表评论性文章称，{lead}。"
        else:
            # 报道类：日报惯例为【地区/主体：事件】。优先从标题、再从正文提取省级行政区；
            # 提取不到则不加前缀（日报中约 15% 条目本就是无前缀的纯事件标题）。
            # 标题若已自带「XX：」前缀则不再叠加，避免出现「湖南：湖南：…」。
            _region = '' if '：' in title_core else _extract_region_subject(title_core, body)
            title = f"{_region}：{title_core}" if (_region and title_core) else title_core
            summary = f"据{source}报道，{lead}。"

        # 全中文符号规范化（覆盖输出与一键复制）
        title = QwenClient._normalize_chinese_punct(title)
        summary = QwenClient._normalize_chinese_punct(summary)

        # 应用反馈规则（极简：把规则回声进摘要无效，这里仅保证格式；规则在 LLM 模式生效）
        # ===== 闸门二 + 三：格式校验 + 要素溯源（与 LLM 模式一致）=====
        summary, _gate = self._apply_gates(title, summary, url, content)
        if url:
            full_text = f"{title}\n{summary}\n\n{url}"
        else:
            full_text = f"{title}\n{summary}"
        return {'title': title, 'summary': summary, 'full_text': full_text,
                'article_type': article_type, 'template_mode': True, 'url': url, **_gate}

    @staticmethod
    @staticmethod
    def _title_unusable(title: str, source: str = '') -> bool:
        """标题是否为"报纸版面名/站点名"这类不可用标题。

        抓取报纸电子版页面时，页面标题常是报纸名本身（「工人日报」「中工网」），
        直接当标题会产出「中工网评述：工人日报」这种空标题。
        电子报版面还常带「数字报纸」「电子版」「专版」等标记（如「浙江日报\\n数字报纸」）。
        """
        t = (title or '').strip()
        if not t:
            return True
        if len(t) <= 8 and re.search(r'(报|网|社|台|刊|客户端|日报|周刊|时报|频道|首页)', t):
            return True
        # 电子报版面标记（报纸名 + 数字报纸/电子版/专版…）
        if re.search(r'(数字报纸|数字报|电子版|电子报|专版|版面号|今日头版)', t):
            return True
        # 整串就是媒体名（可能带版面标记与换行）
        _flat = re.sub(r'\s+', '', t)
        if source and _flat == re.sub(r'\s+', '', _clean_media_name(source)):
            return True
        return False

    def _core_phrase(text: str, max_len: int = 30) -> str:
        """从标题/正文抽取核心短语作标题内容。

        报纸评论类正文常有独立的小标题行（如「聚焦产业发展所向，完善产教融合的课程设计」），
        标准简报里这类条目的标题正是该小标题的概括——**优先取小标题行**，
        比截正文第一段更贴近日报标题写法（2026-11-30 实测发现）。
        """
        # ① 小标题行：长度适中、不以句号结尾、常带逗号或冒号
        for ln in (text or '').split('\n'):
            s = ln.strip()
            if not (8 <= len(s) <= 32):
                continue
            if s.endswith(('。', '！', '？', '”', '"', '；')):
                continue
            if not re.search(r'[，,：:]', s):
                continue
            if re.search(r'(数字报纸|数字报|电子版|电子报|专版|版面|责任编辑|来源[:：])', s):
                continue
            return s[:max_len]
        # ② 兜底：剥掉标点取前若干字
        text = re.sub(r'^【.*?】', '', text)
        text = re.sub(r'[【】\s]+', '', text)
        text = text.strip('：:，,。. ')
        return text[:max_len] if text else "最新就业舆情"
