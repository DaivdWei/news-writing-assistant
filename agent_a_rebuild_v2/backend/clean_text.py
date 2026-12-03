"""
正文清洗（判断闸门 v6 的 R1/R2/R3 + 版面目录）
2026-12-02。纯代码，零模型调用。

设计原则（红队/蓝队共识）：
- 只做"删噪声行"，不改正文内容
- 每一步都记日志（触发篇数/删掉的字数），触发 0 篇不许宣布生效
- 保留字符偏移，误删可回溯
"""
import logging
import re

logger = logging.getLogger(__name__)

# ── R1 版面目录（带冒号，R1 的"无标点"判据抓不到）──
RE_PAGE_NO = re.compile(r'^\s*第\s*\d+\s*版\s*[：:]')
RE_PAYWALL = re.compile(r'^\s*(阅读付费版面提示|尊敬的读者|激活阅读卡)')

# ── R2 署名行 ──
RE_BYLINE = re.compile(
    r'^\s*(作者|编辑|责编|责任编辑|运营|统筹|校对|审校|一审|二审|三审|终审|记者|撰文|摄影)'
    r'\s*[：:丨|·／/]')

# ── R2a 两行式署名的"标签行"（实测 1201-25：`文 |` / `王潇` / `编辑 |` / `张轻松` / `运营 |` / `芋头`）──
# 只删标签行会留下姓名行，而姓名行（2-3 字无标点）会被误当成 R4 的栏目名 → 误切整篇。
# 故成对删：标签行 + 紧跟的短姓名行。
RE_BYLINE_LABEL = re.compile(
    r'^\s*(文|图|作者|编辑|责编|运营|统筹|校对|审校|摄影|撰文)\s*[丨|｜:：]?\s*$')

# ── R3 段首标签句（动词开头、无数字引号、后面还有正文）──
LABEL_VERBS = ('规范', '厘清', '筑牢', '构建', '推动', '加快', '坚持', '完善', '深化',
               '健全', '强化', '提升', '压实', '落实', '建立', '打造', '促进', '加强',
               '优化', '统筹', '突出', '聚焦')

# ── R3b 段末"总起句"（预告后面要说什么，本身不含具体做法）──
# 实测 1202-1：「提升权益保障质效，需要从算法规制、用工归属、权益底线等方面协同发力。」
# 这句紧跟着三条具体建议，模型爱抄这句当结论，而不写后面三条。
RE_SUMMARY_SENT = re.compile(
    r'[^。！？]{6,40}(?:等方面|多个方面|以下方面|三个方面|几个方面)'
    r'(?:协同发力|共同发力|着力|入手|推进|施策)[。！？]?$')

# ── ICP / 页脚 ──
RE_ICP = re.compile(r'(ICP\s*[备证]|公网安备|Copyright|©|版权所有|免责声明)')

# ── R6 正文残留标记（2026-12-02 补，实测 9/50 篇正文里混进这些）──
# 案例：1202-10「…报道，【标题】浙吉对口合作高校毕业生专场招聘活动举行11月27日…」
#       1201-20「…报道，【标题】劳动教育如何对接汽车产业中国青年报客户端讯（中青报·中青网记者 张真齐）」
#       1201-7 「…报道，来源 张家口日报 11月27日…」
RE_TITLE_MARK = re.compile(r'【\s*标题\s*】')
RE_SOURCE_MARK = re.compile(r'(?:^|(?<=[，。；！？\s]))来源\s*[：:]?\s*[\u4e00-\u9fa5A-Za-z]{2,12}\s+')
RE_INLINE_BYLINE = re.compile(r'（[^）]{0,16}(?:记者|通讯员|作者)[^）]{0,16}）')
RE_BRACKET_TITLE = re.compile(r'【[^】]{6,40}】')


def _no_punct(s: str) -> bool:
    """判断是否"无标点"（R1 导航行的判据）"""
    return not re.search(r'[。！？，；：、]', s)


def strip_noise(content: str, title: str = '') -> tuple:
    """清洗正文。返回 (清洗后文本, 统计dict)。

    统计dict 用于日志与验收：触发了几条规则、删了多少字。
    """
    if not content:
        return content, {'r1_page': 0, 'r2_byline': 0, 'r3_label': 0, 'icp': 0, 'kept_ratio': 1.0}

    stat = {'r1_page': 0, 'r2_byline': 0, 'r3_label': 0, 'icp': 0}
    lines = content.split('\n')
    out = []

    # 归一化标题，用于识别"整行等于标题"
    t_norm = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', title or '')

    for idx, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            out.append(ln)
            continue

        # R2a 两行式署名：`文 |` 这种标签行 + 下一行的短姓名，一起删
        if RE_BYLINE_LABEL.match(s) and len(s) <= 8:
            stat['r2_byline'] += 1
            # 标记下一行也跳过
            if idx + 1 < len(lines):
                nxt = lines[idx + 1].strip()
                if 1 <= len(nxt) <= 4 and not re.search(r'[。！？，；：、]', nxt):
                    lines[idx + 1] = ''   # 置空，下面循环会跳过
            continue

        # R1 版面目录 / 付费墙提示
        if RE_PAGE_NO.match(s) or RE_PAYWALL.match(s):
            stat['r1_page'] += 1
            continue

        # R2 署名行
        if RE_BYLINE.match(s) and len(s) <= 40:
            stat['r2_byline'] += 1
            continue

        # ICP / 页脚
        if RE_ICP.search(s) and len(s) <= 120:
            stat['icp'] += 1
            continue

        # R6 正文残留标记：整行就是【标题】/【XX网】/来源 XX
        if len(s) <= 50 and (RE_TITLE_MARK.search(s) or RE_BRACKET_TITLE.search(s)
                             or re.match(r'^\s*来源\s*[：:]', s)):
            stat['r6_mark'] = stat.get('r6_mark', 0) + 1
            continue

        # R6c 短行署名（无冒号分隔）：如「潮新闻客户端   陈琦」「中国青年报客户端讯」
        # 判据：<=20 字、含客户端/网/报等媒体词、或符合"媒体名 + 2-3字人名"
        if len(s) <= 20 and re.search(r'(客户端|新闻|日报|晚报|时报|周刊|网$)', s) \
                and not re.search(r'[。！？，；]', s):
            stat['r6_mark'] = stat.get('r6_mark', 0) + 1
            continue

        # 整行 == 标题（归一化后）
        s_norm = re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', s)
        if t_norm and s_norm == t_norm:
            stat['r1_page'] += 1
            continue

        out.append(ln)

    # R3 段首标签句：在合并后的段落里，删掉"动词开头、无数字引号、后面还有 ≥40 字"的首句
    text = '\n'.join(out)
    paras = text.split('\n')
    new_paras = []
    for p in paras:
        s = p.strip()
        if not s:
            new_paras.append(p)
            continue
        # 找第一个句号
        m = re.match(r'^([^。！？]{8,34})[。！？](.+)$', s, re.S)
        if m:
            head, rest = m.group(1), m.group(2)
            is_label = (
                head.startswith(LABEL_VERBS)
                and not re.search(r'[0-9０-９「」“”《》]', head)
            )
            if is_label and len(rest.strip()) >= 40:
                stat['r3_label'] += 1
                new_paras.append(rest.lstrip('，,。 '))
                continue

        # R3b：删段末"总起句"（如"需要从A、B、C等方面协同发力。"）
        # 它预告后面要讲什么，本身不含具体做法；模型却爱抄它当结论。
        m2 = re.search(r'([^。！？]{6,45}(?:等方面|多个方面|三个方面|几个方面)'
                       r'(?:协同发力|共同发力|着力|入手|推进|施策))[。！？]?\s*$', s)
        if m2:
            stat['r3_label'] += 1
            s = s[:m2.start()].rstrip('，,')
            if not s:
                continue
            new_paras.append(s)
            continue

        new_paras.append(p)

    cleaned = '\n'.join(new_paras)

    # R6b 行内残留清洗（2026-12-02）
    # 「…报道，【标题】XX活动举行11月27日…」→ 去掉【标题】和紧跟的标题原文
    # 「…报道，来源 张家口日报 11月27日…」→ 去掉「来源 XX」
    # 「…（中青报·中青网记者 张真齐）…」→ 去掉署名括号
    _before = cleaned
    # 【标题】+ 后面到下一个句号/数字前的标题文字
    cleaned = re.sub(r'【\s*标题\s*】[^0-9。！？，]{0,40}', '', cleaned)
    # 残留的【XX网】【XX报】这类来源方括号
    cleaned = re.sub(r'【[^】]{2,20}(?:网|报|新闻|日报|客户端)】', '', cleaned)
    # 「来源 XX 」内联
    cleaned = re.sub(r'(?<=[，。；！？\s])来源\s*[：:]?\s*[\u4e00-\u9fa5A-Za-z]{2,12}\s+', '', cleaned)
    # 记者署名括号
    cleaned = RE_INLINE_BYLINE.sub('', cleaned)
    if cleaned != _before:
        stat['r6_mark'] = stat.get('r6_mark', 0) + 1

    orig_cn = len(re.sub(r'[^\u4e00-\u9fa5]', '', content))
    kept_cn = len(re.sub(r'[^\u4e00-\u9fa5]', '', cleaned))
    stat['kept_ratio'] = round(kept_cn / max(orig_cn, 1), 3)
    return cleaned, stat


def is_body_missing(content: str) -> bool:
    """R5：正文缺失检测（第一轮只记录，不改变行为）。

    判据（2026-12-02 补付费墙两条，红队实测 1201-10/1201-24 原本抓不到）：
      ① 汉字 < 80
      ② 以句末标点结尾的长句 < 2
      ③ 命中付费墙提示语（阅读付费/尊敬的读者/在线购买该数字报/激活阅读卡）
      ④ `第N版：` 行 >= 5（版面目录取代了正文）
    1202-3 只有 1 行「第01版：」，不受 ④ 影响。
    """
    text = content or ''
    cn = len(re.sub(r'[^\u4e00-\u9fa5]', '', text))
    if cn < 80:
        return True

    # ③ 付费墙
    if re.search(r'阅读付费版面提示|尊敬的读者|在线购买该数字报|激活阅读卡', text):
        return True

    # ④ 版面目录行数
    page_lines = sum(1 for ln in text.split('\n') if RE_PAGE_NO.match(ln.strip()))
    if page_lines >= 5:
        return True

    # ② 有实质长句
    sents = [s for s in re.split(r'(?<=[。！？])', text) if len(s.strip()) >= 25]
    return len(sents) < 2
