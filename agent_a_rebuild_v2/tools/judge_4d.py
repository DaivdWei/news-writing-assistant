"""四维独立评分器（2026-12-03 建）。

## 为什么重做（不是优化，是换尺子）

旧 `judge_pairwise.py` 的根本问题在要点抽取 prompt：
    必须覆盖三类（每类至少 2 条）：谁表了什么态 / 什么机制 / 关键事实数字
而真实日报实测：报道类**只有 11%** 写人物表态、数字 P50 只有 1 个。
→ 它拿一份与编辑相反的价值观当尺子，天然奖励"写了表态、堆了数字"的版本。
（12-02 的实例：它判 mapfix 版"3胜2负25平"，逐篇读却明显更好。）

## 四维从哪来，以及为什么不能直接用

行业框架（Future AGI 2026 / EMNLP 2026）给的是四个通用维度：
    Groundedness 有据 / Completeness 完整 / Factuality 真实 / Conciseness 简洁
原文明说：「四维框架跨领域通用，**变化的是权重和自定义 rubric**」
        「**自定义 rubric 才是产品信号所在**」

所以本文件的做法：四维当骨架，但每一维的**判据全部从我们自己的 2274 条语料归纳**。

## 我们语料实测出的功能分布（8131 句，这是本文件所有阈值的依据）

| 功能 | 报道类 | 评述类 |
|---|---|---|
| 规模数字 | 29% | 7% |
| 做法/机制 | 25% | 17% |
| 目的/意义 | 15% | 15% |
| 政策/文件 | 6% | 3% |
| 表态引语 | 5% | 4% |
| 判断/评价 | **1%** | **4%** |

关键推论（旧评估器全错在这）：
· 报道类几乎不写判断（1%）→ 不能拿"有没有判断"扣分
· 报道类数字占 29% → 数字是主体，不是"冗余"
· 评述类判断是报道类的 4 倍 → 评述类必须查判断，报道类不能查
· 表态只占 5% → 不能强制要求写表态

## 四维在本任务的定义（每维都有确定性兜底，不靠模型一句话）

1. **有据 Groundedness**：每句话能不能在原文找到依据
   · 确定性：复用 _check_fabrication / _check_grounding / _check_frame_shell
   · 门限：违规 0 条

2. **完整 Completeness**：编辑写了的东西，你写了没有
   · 判据：以 gold_summary 为准（编辑采纳的即"重要"），逐句查覆盖
   · **不用从原文抽要点**——原文明说"重要需按领域定义"，我们的领域定义就是编辑的选择
   · 门限：≥ 0.70

3. **真实 Factuality**：数字/人名/机构/日期准不准
   · 确定性：抽摘要里所有数字与实体，逐个回原文核
   · 门限：错误 0 条

4. **简洁 Conciseness**：长度是否落在编辑分布内
   · 判据：对照**真实日报**分位数（报道 P50=118/P75=151/P90=187；评述 P50=216/P75=253/P90=300）
   · 落 P25-P75 满分，P75-P90 减半，超 P90 判不合格
   · 门限：≤ P90

四维**分别报数，不算总分**（行业原文：单一总分"适合做看板卡片，不适合做门禁"，
因为它隐藏了究竟是哪个维度退化了）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics as st
import sys
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.generator import QwenClient  # noqa: E402

# ── 参照分布 ──
# ⚠️ 2026-12-03 核查发现：不同数据源的"编辑基准"本身就有差异
#    corpus（296 份简报 docx）: 报道 P50=161 / 评述 P50=210
#    format_examples（236 份日报 1500 条）: 报道 P50=118 / 评述 P50=216
# 报道类差 43 字——因为日报里含大量"一句话简讯"，而简报是深度条目。
# 所以「227 字算不算长」取决于跟谁比。这里默认用 **corpus 口径**（更接近我们的任务体裁），
# 因为它和评测集来自同一批素材；format_examples 口径只作参考。
REAL_DIST = {
    '报道类': {'p25': 122, 'p50': 161, 'p75': 208, 'p90': 277},
    '评述类': {'p25': 182, 'p50': 210, 'p75': 244, 'p90': 300},
}
# 日报口径（含短简讯），仅作参考，不用于门禁
DIST_DAILY = {
    '报道类': {'p25': 102, 'p50': 118, 'p75': 151, 'p90': 187},
    '评述类': {'p25': 187, 'p50': 216, 'p75': 253, 'p90': 300},
}


def hz(t: str) -> int:
    """汉字数（与全项目口径一致：只数汉字，不数标点数字）。"""
    return len(re.sub(r'[^\u4e00-\u9fa5]', '', t or ''))


def sents(t: str) -> List[str]:
    """分句：按句号/分号切，过滤过短碎片。"""
    return [s.strip() for s in re.split(r'[。；]', t or '')
            if len(re.sub(r'[^\u4e00-\u9fa5]', '', s)) >= 6]


# ══════════════════════════════════════════════════════════════
# 维度 1：有据 Groundedness（确定性，零模型调用）
# ══════════════════════════════════════════════════════════════
def score_groundedness(gen: str, content: str) -> Dict:
    fab = QwenClient._check_fabrication(gen, content)[0]
    ground = QwenClient._check_grounding(gen, content)[0]
    frame = QwenClient._check_frame_shell(gen, content)[0]
    viol = len(fab) + len(ground) + len(frame)
    return {
        'score': 1.0 if viol == 0 else max(0.0, 1.0 - viol * 0.25),
        'violations': {
            '编造发言人': fab,
            '表述走样': ground,
            '空壳评价': frame,
        },
        'pass': viol == 0,
    }


# ══════════════════════════════════════════════════════════════
# 维度 2：完整 Completeness（以编辑标准为准）
# ══════════════════════════════════════════════════════════════
def _key_terms(s: str) -> set:
    """抽一句话的「承载信息的关键词」：数字、引号词、专名、政策文件名、以及实词双字。

    为什么不用 n-gram 匹配：实测 v3-05 系统写"李某被抓获后如实供述虚构人脉…"
    对应编辑的"犯罪嫌疑人李某虚构人脉"，信息和事实全对，但 3-gram 只命中 25%。
    n-gram 测的是「措辞相似」，不是「信息覆盖」——它会把合法改写判成漏句。

    为什么还要加「实词双字」：
    只抓数字/引号/专名时，纯观点句完全抓不到。实测 v4-091：
      编辑"此类叙事是典型的幸存者偏差，算法偏爱极端值"
      系统"这样的路径是典型的幸存者偏差：算法天生偏爱极端值"
    两者几乎是同一句，但没有任何数字或引号，被判成"漏"。
    → 补一层实词双字匹配，能识别"观点句换说法"的情形。
    """
    terms = set()
    # 数字（含单位）
    for m in re.findall(r'\d+(?:\.\d+)?(?:万|亿|个|人|场|家|元|%|余|名|种|类|项)?', s):
        terms.add(re.sub(r'(?:万|亿|个|人|场|家|元|%|余|名|种|类|项)$', '', m))
    # 引号内的词（政策名/机制名，最硬的信息锚）
    # 注意：引号内常有顿号分隔的并列（"有人带、给工资、从头教"），要拆开，
    # 否则整串当一个要素，换个说法就匹配不上（实测 v3-26 自评因此掉到 0.667）。
    for m in re.findall(r'[“"]([^”"]{2,40})[”"]', s):
        for part in re.split(r'[、，,]', m):
            if len(part) >= 2:
                terms.add(part.strip())
    # 书名号文件名
    for m in re.findall(r'《([^》]{2,40})》', s):
        terms.add(m)
    # 机构/地名等专名：取长度≥3 的连续汉字片段里，出现在常见机构后缀前的
    for m in re.findall(r'([\u4e00-\u9fa5]{2,10}(?:局|委|厅|部|中心|学院|大学|集团|公司|银行|医院|政府))', s):
        terms.add(m)
    return {t for t in terms if len(t) >= 2}


def _content_words(s: str) -> set:
    """实词双字（用于观点句的换说法识别）。

    去掉高频虚词后，相邻两个字组成"实词对"。观点句改写时，
    "幸存者偏差""算法""极端值"这些实词大概率还在，只是排列变了。
    """
    stop = set('的了是在和与就都而及或这那有也其所以对于从被把将为以等个'
               '不没很更最如若则因此但是并且而且以及通过进行可以能够需要应当'
               '一二三四五六七八九十')
    chars = [c for c in re.sub(r'[^\u4e00-\u9fa5]', '', s) if c not in stop]
    words = set()
    for i in range(len(chars) - 1):
        words.add(chars[i] + chars[i + 1])
    return words


# 官话/口号/纯计划句：编辑写了，但系统不写**是对的**（提示词明确要求不写套话）。
# 这类不该算进完整度扣分，否则会奖励"抄官话"。
# 依据：实测主集 107 个漏句里，8 个官话口号 + 7 个纯计划 = 15 个属于此类。
_OFFICIAL_RE = re.compile(
    r'(?:高质量充分就业|提供有力支撑|注入.{0,6}动力|营造.{0,10}(?:生态|环境)'
    r'|打造.{0,12}(?:之城|高地)|开创新局面|谱写.{0,6}篇章|助力.{0,8}大局'
    r'|提质增效|贡献力量|健全.{0,8}(?:体系|机制)$|完善.{0,8}体系$)')
_PURE_PLAN_RE = re.compile(
    # 时间词 + 后面跟任意措施动词。「将明确/将健全/将推出」这类都要覆盖——
    # 实测 v4-021「山东将明确政策落实路径，健全政策配套体系…」原来漏判，
    # 就是因为旧正则只写了"将持续/将继续"，没覆盖"将+动词"的一般形态。
    r'(?:下一步|未来|今后|明年|将持续|将继续|将进一步|将(?:明确|健全|完善|推出|陆续|开展|推进|加强|实施|扩大|打造|营造|建设|提升|建立|推动|出台))'
    r'|(?:计划|拟|将要|准备)[^。；]{0,30}?(?:推进|深化|开展|加强|完善|落实|推动|打造|营造|建设|扩大|提升)')

# 无主语措施句：整句只有"健全…体系/推动…协同/厘清…边界"这类动作，没有主体、没有数字。
# 这类是政策文件的行文，不是当期发生的事，系统不写是对的。
# 实测 v4-021「山东将明确政策落实路径，健全政策配套体系」、
#     v4-059「健全产教融合平台规则体系，推动校企合作制度化协同育人」
#     —— 都是这类。注意必须"无主语"，否则「市人社局健全了X体系」是事实，不能算。
#     v4-109「求稳不等于缺进取心」是**真观点**，不能被这条吃掉 —— 所以要求
#     句子以措施动词开头，且不含判断标志（不等于/意味着/说明/本质/根源）。
_BARE_MEASURE_RE = re.compile(
    r'^(?:健全|完善|构建|建立|推动|推进|深化|加强|强化|厘清|明确|拓展|优化|提升|夯实|筑牢)'
    r'[^。；]{4,60}$')
_JUDGE_MARK_RE = re.compile(r'(不等于|意味着|说明|本质|根源|关键在于|问题在于|并非|而非)')


def _is_bare_measure(s: str) -> bool:
    """无主语措施句（政策行文），不是当期事实。"""
    if _JUDGE_MARK_RE.search(s):
        return False          # 有判断标志 → 是观点，不能放行
    return bool(_BARE_MEASURE_RE.match(s.strip()))


def _is_pure_plan(s: str) -> bool:
    """"下一步/将持续…"这类纯计划句：编辑会写，但**系统不写才是对的**。

    为什么单独判这一类（2026-12-03 实测）：
    生成提示词的偏长纠错里明确写着「①先删末句里出现「下一步/将/要求」的句子——
    这类收尾句编辑一律不写」。系统照规矩删了，评分器却把它算成"该覆盖没覆盖"，
    等于**惩罚一种合规行为**。

    量化影响：120 条里 23/92 个"漏句"是这类（占 25%）；剔除后 48 条未过中有 14 条
    直接转通过，完整度通过率 60% → 72%。不修这个，完整度会一直被低估，
    进而误导"要不要收紧 hi 线"这类判断。

    判据：「下一步/未来/将持续…」+ 40 字内出现措施动词。
    """
    return bool(_PURE_PLAN_RE.search(s))


def _is_process_listing(s: str) -> bool:
    """过程/环节罗列句——不是实质信息，系统不写是对的（2026-12-04）。

    ## 为什么要单独判这一类
    精简定义（docs/2026-12-04-精简的严格定义.md）明确：报道类要删「过程描写」和
    「服务性内容」。但旧判据只认"纯官话"（去掉套话后什么都不剩），
    这类句子里有"导师答疑""岗位推介"等具体词，所以被判成"有实质"→ 算成漏写。

    实测 v4-010：
      编辑「活动通过导师答疑、岗位推介、就业宣讲等环节帮助同学们了解新兴产业、
            拓宽就业视野，促进高质量充分就业」
      系统没写 → 旧判据算"漏了一句实质信息"
    **但这句讲的是"办了什么环节"，不是规模、不是结果、不是判断。编辑真想要的是
      "170 余家单位提供逾 4000 个岗位"那句数字。** 系统不写它是对的。

    ## 判据
    含「通过/围绕…等环节/方式/形式」+ 三个以上顿号并列 + 无数字 → 判为过程罗列。
    必须同时满足三条，避免误伤"通过 X 实现 Y"这种有实质的句式。
    """
    if re.search(r'\d', s):
        return False          # 有数字 = 有规模信息，不算纯过程
    if not re.search(r'(?:通过|围绕|依托|借助|采取)[^。]{4,40}?(?:环节|方式|形式|活动|举措)', s):
        return False
    if s.count('、') < 2:
        return False          # 并列不足 3 项，不是罗列
    # 有明确成效/规模词的不算（"帮助 3000 人就业"这类要留）
    if re.search(r'(?:人次|人数|万人|余家|余个|覆盖|实现就业|达成意向)', s):
        return False
    return True


def _is_slogan_listing(s: str) -> bool:
    """"以更大力度落实A、扩大B、推进C、完善D…"这类政策口号排比（2026-12-04）。

    实测 v4-007：
      编辑「湖南省将以更大力度落实就业政策，扩大就业容量，推进青年创业，
            完善就业政策，抓好创业培训，优化就业环境，建好孵化基地」
      系统概括成「将落实就业政策、扩大容量」→ 旧判据算漏。

    这类句子的特征是**动词+名词的排比**，没有任何具体指标、机构、时间。
    它属于"表态要做什么"，不是"做了什么"。编辑写它是版面习惯，
    系统压缩掉不算丢信息。

    判据：三个以上「动词+4~8字名词」的短分句串联 + 无数字 + 无机构名。
    """
    if re.search(r'\d', s):
        return False
    # 按逗号切，看有多少个"动词开头"的分句
    parts = [p.strip() for p in re.split(r'[，、]', s) if p.strip()]
    if len(parts) < 4:
        return False
    _VERB = r'^(?:更大力度|进一步|持续|不断|着力|大力|加快|深入|扎实)?' \
            r'(?:落实|扩大|推进|完善|抓好|优化|建好|构建|健全|强化|提升|推动|深化|加强|支持|促进|打造|培育)'
    verb_parts = sum(1 for p in parts if re.match(_VERB, p))
    return verb_parts >= 4      # 至少 4 个排比分句才算口号排比


def _is_pure_official(s: str) -> bool:
    """判断一句话是否「纯官话」——去掉套话后不剩实质内容。

    为什么不能一见官话词就放行：实测"各学院领导班子分批走访20余家重点单位，
    主动对接高新技术、专精特新及行业龙头企业…助推高质量充分就业"里，
    前半段是有实体、有数字的实质信息，只因为结尾半个套话就被整句放行，
    等于漏判真实缺口。

    判据：句子命中官话词 **且** 去掉官话片段后剩余汉字 < 15（没剩什么内容）。
    """
    # 纯计划句：整句都是"接下来要做什么"，不是当期事实，系统不写是对的
    if _is_pure_plan(s):
        return True
    # 无主语措施句（政策行文）：同上
    if _is_bare_measure(s):
        return True
    # 过程/环节罗列（2026-12-04）：讲"办了哪些环节"，不是规模/结果/判断
    if _is_process_listing(s):
        return True
    # 政策口号排比（2026-12-04）："更大力度落实A、扩大B、推进C…"，无指标无机构
    if _is_slogan_listing(s):
        return True
    if not _OFFICIAL_RE.search(s):
        return False
    stripped = _OFFICIAL_RE.sub('', s)
    rest = len(re.sub(r'[^\u4e00-\u9fa5]', '', stripped))
    # 剩余内容还得看有没有实体/数字，有就不算纯官话
    has_substance = bool(re.search(r'\d', stripped)) or \
        bool(re.search(r'(?:局|委|厅|部|中心|学院|大学|集团|公司|政府|企业|平台|基地)', stripped))
    return rest < 15 and not has_substance


def score_completeness(gen: str, gold: str) -> Dict:
    """编辑写的每一句，系统有没有写到（按关键要素覆盖判定）。

    为什么以 gold 为准而不是从原文抽要点：
    行业原文说"重要"需按领域定义。我们的领域就是"编辑采纳了什么"——
    这是唯一有据可依的定义，且避免了旧评估器那个错误的价值观
    （旧版强制要求"表态+数字各≥2条"，而真实日报只有 11% 写表态）。
    """
    g_sents = sents(gold)
    if not g_sents:
        return {'score': 0.0, 'covered': 0, 'total': 0, 'pass': False, 'skipped': []}

    gen_norm = re.sub(r'[，。；：、\s]', '', gen or '')
    gen_words = _content_words(gen or '')
    covered = 0
    skipped = []
    for s in g_sents:
        # 开头那句来源表述（"据XX报道/刊文称"）单独处理，不参与完整度判定。
        # 为什么：来源写法本身有一套规范（平台前缀/媒体名干净与否），
        # 由「有据」维度里的 _check_grounding 管；放进完整度会误判成"漏句"。
        # 实测 v3-06/22/25/26 首句都因此被判漏，实际系统写了来源、只是格式不同。
        if re.match(r'^\s*据[^，。]{2,30}?(?:报道|刊文称|发表评论性文章称|发文称|称)', s):
            covered += 1
            continue
        # 纯官话句：编辑写了但系统不写才对（提示词明确禁套话）。
        # 只在"去掉套话后什么都不剩"时放行——见 _is_pure_official 的说明。
        if _is_pure_official(s):
            covered += 1
            continue
        terms = _key_terms(s)
        if not terms:
            # 没有硬要素的句子（多为纯观点句）：用实词双字比对。
            # 实测 v4-091 编辑"此类叙事是典型的幸存者偏差，算法偏爱极端值"
            # vs 系统"这样的路径是典型的幸存者偏差：算法天生偏爱极端值"，
            # 无任何数字/引号，只能靠实词重合判定。
            ws = _content_words(s)
            if not ws:
                covered += 1
                continue
            hit = len(ws & gen_words)
            # 阈值 0.35：实测两句"确实写了但被判漏"的观点句，双字重合率分别是
            # 0.41（v4-091 幸存者偏差）和 0.39（v4-073 副业价值），
            # 观点句换个说法后重合率普遍在 0.4 上下。取 0.35 留出余量。
            if hit / len(ws) >= 0.35:
                covered += 1
            else:
                skipped.append(s)
            continue
        hit = sum(1 for t in terms if t in gen_norm)
        # 一半以上的关键要素出现，就算这句写到了
        if hit / len(terms) >= 0.5:
            covered += 1
        else:
            skipped.append(s)

    score = covered / len(g_sents)
    return {
        'score': round(score, 3),
        'covered': covered, 'total': len(g_sents),
        'pass': score >= 0.70,
        'skipped': skipped[:5],
    }

    score = covered / len(g_sents)
    return {
        'score': round(score, 3),
        'covered': covered, 'total': len(g_sents),
        'pass': score >= 0.70,
        'skipped': skipped[:5],
    }


# ══════════════════════════════════════════════════════════════
# 维度 3：真实 Factuality（确定性：数字与实体回原文核）
# ══════════════════════════════════════════════════════════════
_CN_NUM = {'一': '1', '二': '2', '三': '3', '四': '4', '五': '5', '六': '6',
           '七': '7', '八': '8', '九': '9', '十': '10', '零': '0', '〇': '0'}


def _norm_nums(t: str) -> str:
    """中文数字 → 阿拉伯数字，用于比对。

    为什么需要（实测 v4-090）：原文写"八月十七日"，系统写成"8月17日"，
    信息完全正确，但字符串比对判定为"编造数字"。
    日期/数量的中文与阿拉伯写法是等价的，比对前必须归一。

    要处理「二十一」「三十七」这种两位数，不能只替换单个字。
    """
    def cn2int(m):
        s = m.group(0)
        if '十' in s:
            a, _, b = s.partition('十')
            tens = _CN_NUM.get(a, '1') if a else '1'
            ones = _CN_NUM.get(b, '0') if b else '0'
            return str(int(tens) * 10 + int(ones))
        return ''.join(_CN_NUM.get(c, c) for c in s)

    # ⚠️ 保护专有名词：「十五五」「十四五」「十三五」是规划名称，不是数字 155/145/135。
    #    实测会把"十五五"转成"155"，导致政策名比对失败。
    protect = {}
    for i, w in enumerate(['十五五', '十四五', '十三五', '十二五', '十一五',
                           '二十大', '十九', '双一流', '一带一路']):
        if w in t:
            token = f'\x00{i}\x00'
            protect[token] = w
            t = t.replace(w, token)

    # 先处理「X十Y」形态，再处理单个数字
    t = re.sub(r'[一二三四五六七八九]?十[一二三四五六七八九]?', cn2int, t)
    t = re.sub(r'[〇零一二三四五六七八九]', lambda m: _CN_NUM.get(m.group(0), m.group(0)), t)

    for token, w in protect.items():
        t = t.replace(token, w)
    return t


def score_factuality(gen: str, content: str) -> Dict:
    """数字与关键实体必须能在原文找到。"""
    gen_n = _norm_nums(gen or '')
    content_n = _norm_nums(content or '')

    # 数字比对：去掉百分号后比对（原文"5.2"与摘要"5.2%"等价）
    nums = re.findall(r'\d+(?:\.\d+)?%?', gen_n)
    bad_nums = []
    for n in nums:
        bare = n.rstrip('%')
        # 单个小数字（1-9）多为量词/计数，不算事实性错误：
        # 实测 v4-026 系统把原文分散列的"黑中介/培训贷/付费内推/虚假招聘"归纳成"四类陷阱"，
        # 这个"4"是合法归纳，不是编造。判它错属于误伤。
        if re.fullmatch(r'[1-9]', bare):
            continue
        if bare not in content_n:
            bad_nums.append(n)
    # 机构名/政策文件名
    orgs = re.findall(r'《[^》]{2,40}》', gen or '')
    bad_orgs = [o for o in orgs if o not in content]
    # 人名：2-4 汉字 + 表态动词
    # ⚠️ 必须限定「人名前面是句读或空格」，否则会把"哈尔滨工程大学苏智指出"切成"大学苏智"、
    #    把"帮扶上强调"切成"帮扶上"（实测 v4-114 / v4-024 都栽在这）。
    names = []
    for m in re.finditer(r'(?:^|[。；，、“”"])\s*([\u4e00-\u9fa5]{2,4}?)'
                         r'(?:表示|指出|认为|强调|介绍|坦言)', gen or ''):
        names.append(m.group(1))
    bad_names = []
    for n in set(names):
        if n in ('专家', '负责人', '学者', '官员', '人士', '作者', '文章', '报告',
                 '帮扶上', '同时', '此外', '另外', '其中', '对此'):
            continue
        # 2026-12-04 修：正则会把「…访谈中表示」「…节目中表示」捕成「访谈中」「节目中」。
        # 实测 v4-029：系统写「在…圆桌会访谈中表示」，被判成人名「访谈中」是编造，
        # 真实度从 1.00 掉到 0.75——**这是误判，原文写的是「访谈节目中表示」，只是省略了"节目"**。
        # 判据：以方位/时间/处所虚词结尾的，不是人名（中/上/下/后/前/时/期/间/内/外/里）。
        if n[-1] in '中上下后前时期间内外里':
            continue
        # 含"访谈/节目/会议/座谈/发布/直播/论坛/大会"等场景词的，是场景不是人
        if re.search(r'(?:访谈|节目|会议|座谈|发布|直播|论坛|大会|现场|活动|仪式|通气)', n):
            continue
        if n not in content:
            bad_names.append(n)

    err = len(bad_nums) + len(bad_orgs) + len(bad_names)
    total_checks = max(1, len(nums) + len(orgs) + len(names))
    return {
        'score': round(max(0.0, 1.0 - err / total_checks), 3),
        'errors': {'数字': bad_nums[:5], '文件名': bad_orgs[:3], '人名': bad_names[:5]},
        'checked': total_checks,
        'pass': err == 0,
    }


# ══════════════════════════════════════════════════════════════
# 维度 4：简洁 Conciseness（对照真实日报分位）
# ══════════════════════════════════════════════════════════════
def score_conciseness(gen: str, article_type: str) -> Dict:
    n = hz(gen)
    d = REAL_DIST.get(article_type, REAL_DIST['报道类'])
    if n <= d['p75']:
        sc, band = 1.0, 'P75以内'
    elif n <= d['p90']:
        sc, band = 0.5, 'P75-P90'
    else:
        sc = max(0.0, 1.0 - (n - d['p90']) / d['p90'])
        band = '超P90'
    return {
        'score': round(sc, 3),
        'chars': n, 'band': band,
        'ref': d,
        'pass': n <= d['p90'],
    }


# ══════════════════════════════════════════════════════════════
# 汇总
# ══════════════════════════════════════════════════════════════
def evaluate_item(item: Dict, gen: str) -> Dict:
    at = item.get('article_type', '报道类')
    g = score_groundedness(gen, item['content'])
    c = score_completeness(gen, item['gold_summary'])
    f = score_factuality(gen, item['content'])
    s = score_conciseness(gen, at)
    return {
        'id': item['id'], 'type': at,
        '有据': g, '完整': c, '真实': f, '简洁': s,
        # 四项全过才算合格（不做加权总分——行业原文：总分隐藏退化维度）
        'gate_pass': all(x['pass'] for x in (g, c, f, s)),
    }


def main():
    ap = argparse.ArgumentParser(description='四维独立评分')
    ap.add_argument('--gen', required=True, help='生成结果 json（含 id/gen）')
    ap.add_argument('--set', default='verify3_set.json', help='评测集 json')
    ap.add_argument('--out', default='', help='输出 json 路径')
    ap.add_argument('--only-clean', action='store_true',
                    help='只用无 gold_defect 的样本')
    ap.add_argument('--include-multi-source', action='store_true',
                    help='默认跳过 multi_source=(true) 的样本。'
                         '为什么：多源合并是编辑后期整合的，系统只会遇到单源稿，'
                         '拿多源 gold 去评分等于要求系统写出它根本没拿到的第二条新闻（假问题）。'
                         '难例集的小样本保留这些条目以便查阅，但评测时默认不计分。')
    args = ap.parse_args()

    base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'data', 'cache')
    set_path = args.set if os.path.isabs(args.set) else os.path.join(base, args.set)
    gen_path = args.gen if os.path.isabs(args.gen) else os.path.join(base, args.gen)

    S = {x['id']: x for x in json.load(open(set_path, encoding='utf-8'))}
    G = {x['id']: x for x in json.load(open(gen_path, encoding='utf-8'))}

    rows = []
    n_multi_skipped = 0
    for i, g in G.items():
        if i not in S:
            continue
        if args.only_clean and S[i].get('gold_defect'):
            continue
        # 默认跳过多源合并稿：system 只会遇到单源稿（2026-12-04 用户裁定）
        if S[i].get('multi_source') and not args.include_multi_source:
            n_multi_skipped += 1
            continue
        item = S[i]
        rows.append(evaluate_item(item, g.get('gen') or ''))

    if n_multi_skipped:
        print(f'（跳过 {n_multi_skipped} 条多源合并稿；加 --include-multi-source 可纳入）')

    if not rows:
        print('无有效样本')
        return

    # ── 报表：四维分别报，不算总分 ──
    print(f'\n{"="*72}')
    print(f'四维评分 · {os.path.basename(gen_path)} · n={len(rows)}')
    print(f'{"="*72}\n')
    print(f'{"维度":<6}{"均值":>7}{"通过率":>9}{"门限":>12}')
    print('-' * 40)
    for k, th in [('有据', '违规0条'), ('完整', '≥0.70'),
                  ('真实', '错误0条'), ('简洁', '≤P90')]:
        vals = [r[k]['score'] for r in rows]
        p = sum(1 for r in rows if r[k]['pass'])
        print(f'{k:<6}{st.mean(vals):>7.3f}{p*100//len(rows):>8}%{th:>12}')

    gate = sum(1 for r in rows if r['gate_pass'])
    print('-' * 40)
    print(f'{"四项全过":<6}{gate:>7}/{len(rows)}  ({gate*100//len(rows)}%)')

    # ── 分类型 ──
    print('\n按类型（简洁维度）：')
    for t in ('报道类', '评述类'):
        sub = [r for r in rows if r['type'] == t]
        if not sub:
            continue
        ch = [r['简洁']['chars'] for r in sub]
        print(f'  {t} n={len(sub)} 字数中位={int(st.median(ch))} '
              f'通过率={sum(1 for r in sub if r["简洁"]["pass"])*100//len(sub)}%')

    # ── 最该看的失败项 ──
    print('\n未过闸的样本（按维度归因）：')
    fails = [r for r in rows if not r['gate_pass']]
    for r in fails[:12]:
        bad = [k for k in ('有据', '完整', '真实', '简洁') if not r[k]['pass']]
        detail = ''
        if '完整' in bad:
            detail = f' 漏{r["完整"]["total"]-r["完整"]["covered"]}句'
        if '简洁' in bad:
            detail += f' {r["简洁"]["chars"]}字({r["简洁"]["band"]})'
        print(f'  {r["id"]:<8} {r["type"]} 未过:{",".join(bad)}{detail}')

    if args.out:
        out_path = args.out if os.path.isabs(args.out) else os.path.join(base, args.out)
        json.dump(rows, open(out_path, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=1)
        print(f'\n-> {out_path}')


if __name__ == '__main__':
    main()
