"""合并稿「入料不完整」检测（2026-12-03）——纯标准库、零 LLM。

## 为什么需要
用户/编辑会看到「标题列了两条新闻、正文只有一条」的稿子。2026-12-03 核实：
120 条评测集里 3 条合并稿（v4-066/068/069），**3/3 的正文 content 里根本没有第二条的正文**
（v4-068「太原多所高校开展就业指导系列讲座」：正文全文都不含「太原」二字），
而编辑金标两条都写了。所以这不是写作层漏写，而是**抓取只抓到第一篇**——
生成时无论提示词怎么写都补不出来，只能在入料层提示重抓/补录。

全库量化（data/corpus/corpus.json，2274 条有效）：标题含「；」的多子条稿 237 条，
其中约 92 条（≈39%）后段子条在正文里毫无着落 → 已抽 10 条逐条人工核对，10/10 为真。

## 判据（两道，缺一不判）
① 子条「字符 3-gram 覆盖率」< 0.25（该子条的说法在正文里基本不存在）；
② 子条里的**定位词**（地名/机构名/书名号文件名，如「太原」「门头沟人社局」「《X规划》」）
   在正文中**一个都不出现**。
只满足①不判：不少合并标题的第二段其实是**副题/引题**（如「…系列举措；搭建校企供需桥梁服务青年就业」），
正文当然没有原话，但新闻本身是全的——第二道专治这类误报。
"""
import re

# 定位词：地名/机构/文件名。刻意要求「2-6 字 + 行政/机构后缀」或整段书名号，
# 避免把普通短语（如「服务青年就业」）当定位词。
_LOCATOR_RE = re.compile(
    r'《[^》]{2,60}》'
    r'|[\u4e00-\u9fa5]{2,6}(?:省|市|县|区|州|盟|旗|镇|街道|大学|学院|'
    r'人社局|社会保障局|国资委|发改委|教育厅|总工会|工会|集团|公司)'
    # 赛事/会议类主体：v4-066 第二条是「世界职业院校技能大赛…在铜仁开赛」，
    # 既没有「铜仁市」这种后缀，也没有机构名——只靠地名后缀会漏掉它。
    r'|[\u4e00-\u9fa5]{4,12}(?:大赛|赛道|论坛|峰会|大会|博览会|赛事|招聘会|洽谈会|对接会|发布会)'
)
# 定位词前面常粘着虚词/动词，剥掉再比对（「在太原」「与门头沟人社局」）
_LEAD_JUNK = re.compile(r'^(?:在|与|和|及|对|从|向|由|为|是|该|本|全市|全省|全市及)')
# 噪声词：正则把「洪江探索县域」「21万平方米青年社区」这类也切出来了，
# 它们不是地名/机构名，留着只会制造假"缺失"。含下列动词/量词的直接丢弃。
_NOISE_JUNK = re.compile(
    r'探索|构建|举办|开展|实施|推进|服务|提升|帮扶|培训|活动|打造|联合|启动|举行|'
    r'建设|发展|促进|推动|完善|加强|平方|万平|个|场')
_DIGIT_HEAD = re.compile(r'^[0-9０-９．.]+')
# 兜底分支用：子条里的「动作动词」。副题（如「搭建校企供需桥梁服务青年就业」）通常没有这类词，
# 真子条（「太原多所高校开展就业指导系列讲座」）一定有。
_ACTION_RE = re.compile(r'开展|举办|举行|启动|发布|推出|开赛|开营|揭牌|成立|上线|落地|'
                        r'助推|推进|深化|打造|建设')
_SUBJ_SKIP = re.compile(r'^(?:举办|开展|举行|启动|发布|推出|集中|全面|正式|首次|首个|一场|多场)$')


def _norm(text: str) -> str:
    """只留汉字/字母/数字——标点、空白会造成"同名不同串"的假缺失。"""
    return re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', text or '')


def _trigram_coverage(segment: str, content_norm: str, n: int = 3) -> float:
    """子条在正文里的字符 3-gram 覆盖率（0~1）。中文不需要分词，3-gram 足够稳。"""
    s = _norm(segment)
    if len(s) < n:
        return 1.0          # 太短无法判定，按"已覆盖"处理，宁可不报
    grams = {s[i:i + n] for i in range(len(s) - n + 1)}
    hit = sum(1 for g in grams if g in content_norm)
    return hit / len(grams)


def _locators(segment: str) -> list:
    out = []
    for m in _LOCATOR_RE.finditer(_norm(segment)):
        tok = _LEAD_JUNK.sub('', m.group(0))
        # 2026-12-03 修：正则 [2-6 字](?:市|县|区) 会把后面的动词一起吞进来。
        # 实测「太原市开展公共就业服务进校园行动」被切成「太原市开展公共就业」，
        # 再经 _NOISE_JUNK（含「开展」「服务」）过滤 → 定位词「太原市」被整段丢弃，
        # 结果是这条合并稿永远判不出缺失（漏报）。
        # 修法：命中行政/机构后缀就截断到后缀，再做噪声判断。
        m2 = re.match(
            r'^[\u4e00-\u9fa5]{2,6}?(?:省|市|县|区|州|盟|旗|镇|街道|大学|学院|'
            r'人社局|社会保障局|国资委|发改委|教育厅|总工会|工会|集团|公司)', tok)
        if m2:
            tok = m2.group(0)
        if len(tok) < 2 or _DIGIT_HEAD.match(tok) or _NOISE_JUNK.search(tok):
            continue
        out.append(tok)
    return list(dict.fromkeys(out))


def split_subtitles(title: str) -> list:
    """标题按「；」切子条（2026-12-03：语料里的合并稿只用全角分号）。"""
    return [s.strip() for s in re.split(r'[；;]', title or '') if s.strip()]


# ============ 类型②：壳页 / 付费墙（2026-12-03）============
# 实测样本：id 113 正文只有 127 字，结尾是「微信扫一扫关注该公众号/微信扫一扫可打开此内容，
# 使用完整服务」；id 264 只有 275 字，开头是「阅读付费版面提示」，结尾是「您可选择在线购买该
# 数字报电子版，或者激活阅读卡」。这类正文根本不是文章，写作层再怎么要求也写不出东西。
#
# ⚠️ 为什么必须叠「正文短」这个条件：单看标记会误报。全库 15 条命中标记，其中有 5 条
# （601/651/837/1963/3122）正文 644~3160 字、文章是完整的，只是文末带了一段付费墙页脚。
# 叠上「正文 < 600 字」后正好剩 10 条，逐条看过全是真壳页。
SHELL_MARKERS = ('微信扫一扫', '打开此内容', '完整服务',
                 '阅读付费版面', '激活阅读卡', '购买该数字报')
_SHELL_MAX_CHARS = 600


def _visible_len(text: str) -> int:
    """可见字数：去掉所有空白后的长度（付费墙页脚往往是多行）。"""
    return len(re.sub(r'\s', '', text or ''))


def check_shell_page(content: str, summary: str = '') -> tuple:
    """壳页/付费墙检测。返回 (是否命中, 说明)。纯字符串，零误报取样见上方注释。"""
    c = content or ''
    hits = [m for m in SHELL_MARKERS if m in c]
    if not hits:
        return False, ''
    n = _visible_len(c)
    if n >= _SHELL_MAX_CHARS:
        return False, ''            # 长文末带页脚 → 文章本身是完整的，不判
    return True, (f'正文仅 {n} 字且含付费墙/壳页标记「{"/".join(hits[:2])}」，'
                  f'正文不是文章，需回原链接重抓')


def check_inflow(title: str, content: str, summary: str = '') -> dict:
    """统一入料体检入口（2026-12-03）。

    返回 {'ok': 是否可正常生成, 'kind': 'shell_page'|'merge_partial'|'',
          'detail': 人话说明, 'missing': [缺失子条原文], 'words': [缺失定位词]}

    两类都只做提示，不阻断、不改写、不调 LLM：
      · shell_page   —— 正文是付费墙/壳页（判据见 check_shell_page）
      · merge_partial—— 标题有多个子条、正文只抓到第一篇（判据见 check_inflow_incomplete）
    """
    ok_shell, shell_detail = check_shell_page(content, summary)
    if ok_shell:
        return {'ok': False, 'kind': 'shell_page', 'detail': shell_detail,
                'missing': [], 'words': []}
    inc, miss = check_inflow_incomplete(title, content)
    if inc:
        words = [w for _seg, locs in miss for w in locs]
        detail = ('标题含 ' + str(len(split_subtitles(title))) + ' 条新闻，正文只抓到第一条；'
                  '缺：' + '；'.join(seg[:24] for seg, _l in miss[:2]))
        return {'ok': False, 'kind': 'merge_partial', 'detail': detail,
                'missing': [seg for seg, _l in miss], 'words': words}
    return {'ok': True, 'kind': '', 'detail': '', 'missing': [], 'words': []}


def _present(tok: str, content_norm: str) -> bool:
    """定位词是否在正文出现——容许简写。

    摘要/正文常把「兰州市」写成「兰州」、「门头沟人社局」写成「门头沟」，
    只比全称会把这些判成"缺失"（实测 4 例误报全属此类）。故：全称命中，
    或**去掉行政后缀后的词干**（≥2 字）命中，都算出现。
    """
    t = _norm(tok)
    if not t:
        return True
    if t in content_norm:
        return True
    stem = re.sub(r'(?:省|市|县|区|州|盟|旗|镇|街道|大学|学院)$', '', t)
    if len(stem) >= 2 and stem in content_norm:
        return True
    # 地名核心：正则常把「兰州市零工市」这种粘在一起，取开头「词干+行政区划后缀」的词干（→「兰州」）。
    # ⚠️ 不能用 re.split('[省市县区州...]') —— 州 会把「兰州」也切碎（实测切成「兰」）。
    m = re.match(r'^([\u4e00-\u9fa5]{2,4}?)(?:省|市|县|区|州|盟|旗|镇|街道)', t)
    if m:
        core = m.group(1)
        return len(core) >= 2 and core in content_norm
    return False


def _fallback_subject(segment: str) -> str:
    """兜底：从「X 开展/举办/…」里抠出主体 X（一般是地名，如「太原」）。

    只在子条没有地名/机构后缀可抓时用（v4-068「太原多所高校开展就业指导系列讲座」就是这种）。
    子条基本都以主体开头（大同举办… / 青岛发布… / 东莞…持续开展），故取动作动词之前的**前 2 字**；
    抓不到就返回空串 → 不判缺失（宁漏不误报）。
    """
    s = _norm(segment)
    m = _ACTION_RE.search(s)
    if not m or m.start() == 0:
        # 动词开头（「发布第三季度…报告」）说明主体不在句首，抠不出来 → 不判（宁漏不误报）
        return ''
    before = _LEAD_JUNK.sub('', s[:m.start()])
    before = re.sub(r'^(?:近日|日前|今年|我省|该市|当地|全市|全省)', '', before)
    # 剥掉开头的年份/数字（「2026年首场…」→「首场…」），否则主体会被抽成 "20"
    before = re.sub(r'^[0-9０-９]{2,4}年?', '', before)
    for cand in (before[:2], before[:4]):
        if (len(cand) >= 2 and re.fullmatch(r'[\u4e00-\u9fa5]+', cand)
                and not _SUBJ_SKIP.match(cand) and not _NOISE_JUNK.search(cand)):
            return cand
    return ''


def check_inflow_incomplete(title: str, content: str) -> tuple:
    """检测「标题有多个子条、正文只有第一个」。

    返回 (是否疑似不完整, 缺失子条列表)。缺失子条为 [(子条原文, [正文里找不到的定位词])]。
    只做提示，不阻断、不改写、不调 LLM。
    """
    subs = split_subtitles(title)
    if len(subs) < 2 or not (content or '').strip():
        return False, []
    content_norm = _norm(content)
    missing = []
    for seg in subs[1:]:
        if _trigram_coverage(seg, content_norm) >= 0.25:
            continue                      # ① 正文里说到了 → 不算缺
        locs = _locators(seg)
        if locs:
            absent = [t for t in locs if not _present(t, content_norm)]
            if len(absent) == len(locs):   # ② 定位词全都不在正文
                missing.append((seg, absent))
            continue
        # ③ 兜底：子条既无地名/机构/赛事名，又无人称主体可抓 → 不判（大概率是副题）
        subj = _fallback_subject(seg)
        if subj and not _present(subj, content_norm):
            missing.append((seg, [subj]))
    return (True, missing) if missing else (False, [])
