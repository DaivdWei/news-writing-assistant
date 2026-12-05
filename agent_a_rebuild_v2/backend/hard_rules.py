"""形式硬边界：不靠模型、纯机械判定的底线检查（2026-12-04）。

## 为什么要单独一个模块

用户指出：**「不是所有闸门都是坏闸门。可以自由发挥，但必须要有边界。」**
判据来自项目《元规则三》：

    ✅ 规则能挡：「有没有」的问题（事实层，能机械验证真假）
    ❌ 规则治不了：「好不好」的问题（理解层，无唯一答案）

**本模块只放「有没有」这一类，且判据必须是形式规则（有限状态），
不是我猜出来的错误类型。** 具体来源：

1. **从 1324 条历史输出里实测挖出来的**（有发生率，不是凭空想）
2. **从 `yuqing-daily-audit` skill 的规则清单里搬来的**（那套是 32 期改前/改后对照反推的，
   每条都有真实样例，比我拍的准）

## 与语义检查的分工

| 层 | 查什么 | 实现 | 位置 |
|---|---|---|---|
| **本模块** | 引号、标点、结构重复、冗余引导词 | 正则 + 白名单 | 生成后、审稿后各跑一次 |
| 审稿 v3 | 语义（原文有没有依据） | 模型逐句对质 | 生成后 |
| 不做 | 写得好不好 | —— | 交人 |

## 为什么必须有"修复"而不只是"报告"

这些错**有唯一正确答案**——引号该配对的就配对，重复的据字该删的就删。
不像"取舍对不对"需要判断，所以能直接修，不用重写全文。
"""
import re
from typing import List, Tuple

# ── 白名单（防误报）──────────────────────────────────
# 中文叠字：这些词的重复是正常用法，不能当"错字重复"
_DUP_WHITELIST = {
    '渐渐', '慢慢', '纷纷', '步步', '层层', '个个', '点点滴滴', '方方面面',
    '多多', '常常', '往往', '刚刚', '仅仅', '稍稍', '微微', '稍稍',
    '的确', '悠悠', '深深', '远远', '紧紧', '悄悄', '默默', '徐徐',
    '一一', '一一对应', '人人', '家家', '户户', '处处', '时时', '事事',
    '种种', '样样', '件件', '条条', '块块', '片片', '点点', '滴滴',
    '星星', '团团', '阵阵', '声声', '步步为营', '头头是道',
    '好好地', '……',
}

# 媒体名里本来就有的重复（如"看看新闻""西西新闻""分分彩"）
_MEDIA_DUP_WHITELIST = ('看看', '西西', '分分', '天天', '路路', '正正')

# 「据X报道」后不需要逗号的合法结构（媒体名本身含"报道"）
_REPORT_IN_NAME = re.compile(r'(经济报道|长报道|商报道|报道组|报道部)$')


def _count(s: str, ch: str) -> int:
    return s.count(ch)


def check_quotes(summary: str) -> List[Tuple[str, str, str]]:
    """引号检查：配对、方向、双套双。（2026-12-04）

    三种错分开查，因为修法不同：
    - **配对**：左右数量不等 → 补齐或删多余
    - **方向**：出现 `”A“` 这种右引号在前 → 对调
    - **双套双**：`“A“B”C”` 嵌套没换单引号 → 改内层为「」

    实测依据：
    - 1324 条历史输出里，**引号不配对出现 24 次**，是最高频的真硬伤
    - v3-22：`文科无用“论调甚嚣尘上、”文科危机“再度显现` —— 左右各 2 个但顺序全反
    - skill 规则三·2：`据头条号”国际金融报“报道` 是真错，人工改过

    返回 [(类型, 说明, 修好的文本或空串)]。
    """
    issues = []
    if not summary:
        return issues

    left, right = _count(summary, '“'), _count(summary, '”')

    # 方向检查：右引号出现在左引号之前，且之后还有左引号（典型的全反）
    # 用位置序列判断：正常应 左,右,左,右…
    order = [c for c in summary if c in '“”']
    # 🔴 只有「左右都有、但顺序反了」才是方向反，才能自动对调。
    # 实测踩坑（v3-27）：全文只有一个孤立的右引号「十五五”时期」，
    # 那是**漏了一个左引号**，不是方向反。整体对调会把后面成对的引号全弄乱。
    # 判据：左右数量相等 且 以右引号起头 → 才是方向反。
    if left == right and left > 0 and order and order[0] == '”':
        fixed = summary.replace('“', '\x00').replace('”', '“').replace('\x00', '”')
        issues.append(('引号方向反', f'以右引号起头（左{left}右{right}）', fixed))
        return issues   # 方向修好后不再重复报配对问题

    if left != right:
        issues.append(('引号不配对', f'左{left}个、右{right}个', ''))

    # 双套双：连续的 “A“B”C” 形态
    if re.search(r'“[^“”]{1,20}“[^“”]{1,20}”', summary):
        issues.append(('引号双套双', '外层双引号内又用双引号', ''))

    return issues


def check_dual_source(summary: str) -> List[Tuple[str, str, str]]:
    """双重来源：「据X报道，据Y称」——一个条目里出现两次信源引导。

    实测依据：1324 条里出现 3 次，**且全部是审稿定点修改造成的**——
    审稿说"改成据YY"，改稿模型新加一句、旧的没删。

    修法：保留第一个信源表述，删掉第二个的「据…称/报道，」引导部分。
    """
    if not summary:
        return []
    # 用「据…信源动词，」的宽松模式匹配两个连续引导。
    # 注意：不能用 [^，。] 排除逗号——媒体名和动词之间可能有引号、顿号。
    # 实测 v4-090 的写法「…发表评论性文章称，据红网"红辣椒评论"栏目发表评论文章称，」，
    # 前一个引导里含「栏目发表评论文章称」，必须让动词表覆盖「文章称」。
    pat = re.compile(
        r'(据[^，。]{0,26}?(?:报道|刊文称|文章称|发文称)[，,])\s*'
        r'(据[^，。]{0,26}?(?:报道|刊文称|文章称|发文称)[，,])')
    m = pat.search(summary)
    if not m:
        return []
    # 删掉第二个引导，保留其后的正文
    fixed = summary[:m.start(2)] + summary[m.end(2):]
    return [('双重来源', f'{m.group(0)[:40]}', fixed)]


def check_leading_word_redundant(summary: str) -> List[Tuple[str, str, str]]:
    """引导词冗余：「据…称，文章认为，…」里的"文章认为/评论认为"。

    实测依据：skill 规则五·2 ——10月、11月共 4 处，改后全删。
    这是编辑的固定改法：信源已交代过一次，不必再说"文章认为"。

    修法：删掉冗余引导词，保留其后的句子。
    """
    if not summary:
        return []
    pat = re.compile(r'(称[，,])\s*(文章认为|评论认为|文章指出|评论指出|文章判断|其认为)[，,]')
    m = pat.search(summary)
    if not m:
        return []
    fixed = summary[:m.start(2)] + summary[m.end(2) + 1:]
    return [('引导词冗余', m.group(0), fixed)]


def check_media_dup_char(summary: str) -> List[Tuple[str, str, str]]:
    """媒体名相邻重复字：**只报告，不自动修**（2026-12-04 改）。

    ## 为什么停用自动修复

    第一版会「据中中国青年报报道」修成「据中国青年报道」，**丢了一个「报」字**——
    把媒体名改坏了，比原错更严重。

    原因：媒体名里的叠字极难判定。
    · 「中国青年报」的「中中」是「中国」+「中青」拼读，**不是重复**
    · 「报报道」是「XX报」+「报道」，**也不该改**
    · 「经济报道报道」是「21世纪经济报道」+「报道」，同样合法

    **这类只能人看，机器一改就错。**

    所以：保留检测（报告给人看），**绝不自动修**。
    """
    if not summary:
        return []
    # 只做最保守的检测：同一个汉字连写三遍及以上（几乎不可能是正常词）
    m = re.search(r'([\u4e00-\u9fa5])\1\1', summary)
    if m:
        return [('媒体名三连重复字', m.group(0), '')]
    return []


def check_generic_dup_char(summary: str) -> List[Tuple[str, str, str]]:
    """正文相邻重复字：**只报告，不自动修**（2026-12-04 改，这是血的教训）。

    ## 为什么停止自动修

    第一版会「企业代表表示，这种模式…」修成「企业代表示」——**把"代表"的"表"删了**，
    全量压测里 125 条被这样改坏。

    数学上就不可能有可靠的判据：
    · 「代表」+「表示」= 代**表表**示  ← 正常
    · 「模式」+「式」    = 模**式式**    ← 错字
    **两种在字面上完全一样，机器分不出来。**

    同类：「报」+「报道」、「发展」+「展」…

    ## 结论
    重复字是**语义问题**，交给人或审稿判断，机器只标记位置。

    只保留一种能确定的情况：**同一个汉字连写三遍**（「发展展展」这种，
    中文里不存在三连叠字，除非是"一一一"这类数字序号）。
    """
    if not summary:
        return []
    m = re.search(r'([\u4e00-\u9fa5])\1\1', summary)
    if m:
        ch = m.group(1)
        if ch in '一二三四五六七八九十零':
            return []
        return [('三连重复字', m.group(0), '')]
    return []


def check_report_comma(summary: str) -> List[Tuple[str, str, str]]:
    """「据X报道」后缺逗号。

    误报边界（skill 明说）：
    - `长报道`、`经济报道`、`21世纪经济报道` 是媒体名一部分，不算缺逗号
    - `该报道涉疆`、`报道指出` 里的"报道"不是信源动词
    - `转载21世纪经济报道报道，` 是合法的双层媒体名
    """
    if not summary:
        return []
    pat = re.compile(r'(据[^，。]{2,26}?(?:报道|刊文称|发表评论性文章称|发文称))(?![，,])')
    m = pat.search(summary)
    if not m:
        return []
    head = m.group(1)
    # 🔴 关键：媒体名以「报道」结尾时，后面的「报道」可能是媒体名的一部分。
    # 实测踩过：「据21世纪经济报道报道，」被改成「据21世纪经济报道，报道，」——改坏了。
    # 判据：如果「报道」前面紧跟着的是另一个「报道」，说明是「XX报道」+「报道」的双层结构。
    # 双层结构「据21世纪经济报道报道，」：正则会截到第一个"报道"为止，
    # 此时 head = "据21世纪经济报道"，紧跟的正文是"报道，"——
    # 需要看 m.end(1) 之后是不是还能接上另一个「报道」。
    tail = summary[m.end(1):m.end(1) + 3]
    if tail.startswith('报道'):
        return []
    if head.endswith('报道报道'):
        return []
    if head.endswith('报道'):
        core = head[1:-2]   # 去掉「据」和结尾的「报道」
        # 媒体名本身以「报道」结尾（如 21世纪经济报道、经济报道）
        if core.endswith('报道') or _REPORT_IN_NAME.search(core):
            return []
    fixed = summary[:m.end(1)] + '，' + summary[m.end(1):]
    return [('据后缺逗号', head, fixed)]


def check_interval_dot(summary: str) -> List[Tuple[str, str, str]]:
    """间隔号误用：动词后紧跟「·」。

    实测依据：skill 规则五·6 ——`转载·兰州市人力资源和社会保障局`（11月6日段51）。
    人名、活动标题里的间隔号正常（"斯内哈·普里""智汇潇湘·才聚湖南"），不报。
    """
    if not summary:
        return []
    # 实测 skill 的样例是「转载·兰州市人社局」——间隔号跟在"转载"后，
    # 不是跟"报道"后。所以同步动词/动作词都要查。
    m = re.search(r'(转载|据|报道|刊文称|发表评论性文章称|发文称)\s*·', summary)
    if not m:
        return []
    fixed = summary[:m.start()] + m.group(0).replace('·', '') + summary[m.end():]
    return [('间隔号误用', m.group(0), fixed)]


# 检查项总表：顺序即执行顺序（前面的修好了，后面的才好判）
CHECKS = [
    ('引号', check_quotes),
    ('双重来源', check_dual_source),
    ('引导词冗余', check_leading_word_redundant),
    ('媒体名重复', check_media_dup_char),
    ('据后逗号', check_report_comma),
    ('间隔号', check_interval_dot),
    ('重复字', check_generic_dup_char),
]


def flag_all(summary: str) -> List[dict]:
    """只标记可疑点，**不改一个字**（2026-12-04 重新设计）。

    ## 为什么改成"只标记"

    用户指出：**「我的 skill 能跑，是因为背后是 Agent 在看。
    媒体名、叠字、重复字这种东西机器无法分辨，但 Agent 可以。」**

    这是决定性的。我来试过"收紧规则让正则自己判对"，结果是：
    - 「企业代表表示」→「企业代表示」（125 条被改坏）
    - 「据中国青年报报道」→「据中国青年报道」

    **根子是：正则没有上下文。** 它看见「表表」，不知道前一个字是「代」组成了「代表」。

    所以正则退回本分：**只做提示器，不做判官。**
    判断交给审稿 Agent——它有全文上下文，有原文对照，能分清真假。

    ## 返回结构（每条都带上下文，方便 Agent 判断）
    [
      {'type': '引号方向可疑', 'pos': 12, 'snippet': '…举报”已…',
       'hint': '左右各有1个引号但右引号在前', 'confirm': '这处引号是不是写反了？'},
      ...
    ]

    **注意：`confirm` 字段是给 Agent 看的问句，不是给正则自己用的。**
    """
    flags = []
    text = summary or ''
    if not text:
        return flags

    # ── 1) 引号 ──────────────────────────────
    left, right = text.count('“'), text.count('”')
    order = [c for c in text if c in '“”']
    if left == right and left > 0 and order and order[0] == '”':
        pos = text.find('”')
        flags.append({
            'type': '引号方向', 'pos': pos,
            'snippet': text[max(0, pos - 14):pos + 14],
            'hint': f'左{left}个、右{right}个，但以右引号起头',
            'confirm': '这处引号是不是左右写反了？如果是，请对调全文引号方向。',
        })
    elif left != right:
        pos = 0
        flags.append({
            'type': '引号配对', 'pos': pos,
            'snippet': text[:40],
            'hint': f'左{left}个、右{right}个',
            'confirm': '引号数量不配对。请找出缺的/多的那一个，按原文该有的引号补或删。',
        })
    if re.search(r'“[^“”]{1,20}“[^“”]{1,20}”', text):
        m = re.search(r'“[^“”]{1,20}“[^“”]{1,20}”', text)
        flags.append({
            'type': '引号套引号', 'pos': m.start(),
            'snippet': m.group(0)[:40],
            'hint': '外层双引号内又用了双引号',
            'confirm': '这处是不是该外双内单（外层“”，内层‘’）？',
        })

    # ── 2) 双重来源 ───────────────────────────
    m = re.search(r'据[^，。]{0,26}?(?:报道|刊文称|文章称|发文称)[，,]\s*'
                  r'据[^，。]{0,26}?(?:报道|刊文称|文章称|发文称)[，,]', text)
    if m:
        flags.append({
            'type': '双重来源', 'pos': m.start(),
            'snippet': m.group(0)[:60],
            'hint': '一个条目里出现了两次信源引导',
            'confirm': '是不是只该留一个信源？留哪个以采集时的来源信息为准。',
        })

    # ── 3) 引导词冗余 ─────────────────────────
    m = re.search(r'(称[，,])\s*(文章认为|评论认为|文章指出|评论指出|文章判断)[，,]', text)
    if m:
        flags.append({
            'type': '引导词冗余', 'pos': m.start(),
            'snippet': text[max(0, m.start() - 10):m.end() + 10],
            'hint': '「据…称」之后又说「文章认为」',
            'confirm': '这个引导词是不是多余的？前面已经交代过信源了。',
        })

    # ── 4) 三字连写重复（只提示）──
    # 2026-12-05 改：原来用 r'([\u4e00-\u9fa5])\1' 匹配**任意两字连写**，
    # 而白名单是"单字"形状，方向就错了。
    # 实测：116 条**编辑标准摘要**跑出 15 条误报（12.9%）——
    #   「哥哥」「妈妈」「体体」「报报」「关关」全是正常词（叠词/词尾+词头）。
    # 同期其余 6 类检查在编辑标准稿上 0 命中，说明只有这一类在制造噪音。
    # 现在改成只查**三字连写**（"\1\1\1"）：正常汉语里几乎没有 AAA 式，
    # 而真打错字（"模式式式""的的的"）一定被抓到。
    for mm in re.finditer(r'([\u4e00-\u9fa5])\1\1', text):
        ch = mm.group(1)
        three = text[mm.start():mm.end()]
        ctx = text[max(0, mm.start() - 6):mm.end() + 6]
        flags.append({
            'type': '疑似重复字', 'pos': mm.start(),
            'snippet': ctx,
            'hint': f'出现「{three}」三字连写',
            'confirm': (f'「{three}」几乎不可能是正常词，多半是多打了一个字。'
                        '请确认后删掉多余的那一个。'),
        })
        if len(flags) > 12:
            break

    # ── 5) 据后逗号 ───────────────────────────
    m = re.search(r'(据[^，。]{2,26}?(?:报道|刊文称|发表评论性文章称|发文称))(?![，,])', text)
    if m:
        tail = text[m.end(1):m.end(1) + 3]
        head = m.group(1)
        skip = tail.startswith('报道') or head.endswith('报道报道')
        if not skip and head.endswith('报道'):
            core = head[1:-2]
            if core.endswith('报道') or _REPORT_IN_NAME.search(core):
                skip = True
        if not skip:
            flags.append({
                'type': '据后缺逗号', 'pos': m.end(1),
                'snippet': text[max(0, m.start(1) - 4):m.end(1) + 10],
                'hint': '信源引导后没有逗号',
                'confirm': '这里是不是缺一个逗号？（注意：媒体名本身带"报道"二字的不要加）',
            })

    # ── 6) 间隔号 ─────────────────────────────
    m = re.search(r'(转载|据|报道|刊文称|发表评论性文章称|发文称)\s*·', text)
    if m:
        flags.append({
            'type': '间隔号误用', 'pos': m.start(),
            'snippet': text[max(0, m.start() - 6):m.end() + 10],
            'hint': '信源动词后跟了间隔号',
            'confirm': '这个人名/机构名里的间隔号，是不是多余的？（人名、活动名里的·是正常的）',
        })

    return flags


# ── fix_all 已于 2026-12-05 删除 ──
# 理由（代码工程师实测）：
#   ① 全仓 grep `fix_all` 只有它自己的定义，无任何调用点；
#   ② 自动修复功能已于 2026-12-04 明令停用（文件里自己写着"125 条被改坏"）；
#   ③ 它唯一的独有价值是遍历 CHECKS，而真正的入口 `flag_all` 根本不用 CHECKS
#      （已验证：flag_all 源码里 CHECKS / check_* 零引用）。
# 保留：check_* 系列函数与 CHECKS 常量（可能被 tools/ 或未来复用；
#      且 tests/test_rules.py 的部分断言间接依赖 check_generic_dup_char 的行为）。
