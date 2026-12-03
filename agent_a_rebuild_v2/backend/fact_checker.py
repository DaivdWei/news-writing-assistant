"""
要素溯源比对（闸门二）。

第一期：数字/日期/比例/百分比。
第二期：实体名（机构/人名/政策）。

思路（来自审计结论）：幻觉是开放集问题，黑名单永远追不上；但「摘要里的东西要么在原文里、
要么不在」是封闭集合，可确定性核对。因此本模块不从「黑名单」防幻觉，而是把摘要里出现的
确定性要素（数字/实体）抽出来，逐个回原文比对，对不上的标红。

第二期设计要点（防误报）：机构/人名常以简称出现（摘要「陕西省人社厅」vs 原文
「陕西省人力资源和社会保障厅」）。若做严格子串比对会大量误报，故采用「最长公共子串」
策略——只要实体有一段足够长的连续文字在原文出现即视为命中；对过短实体（≤4字，简称
风险高）降级为更宽松的判定，避免噪声。

仅「标注」不「重写」：返回 fact_warnings 列表，交由前端提示用户人工核，不动生成结果。
"""
import re

# ============ 第一期：确定性数字要素 ============
# 抽取摘要中的确定性要素（一个 token 即一个待核对事实）
_PATTERNS = [
    (r'\d+(?:\.\d+)?\s*%', 'pct'),                 # 百分比 38.2%
    (r'\d{4}\s*年', 'year'),                        # 年份 2024年
    (r'\d+(?:\.\d+)?\s*(?:万|亿|万元|亿元)', 'scale'),  # 规模 188.9万人 / 3.2亿元
    (r'\d{2,}\s*(?:名|人|个|所|家|倍|届|所高校|个职业类别)', 'count'),  # 带量词整数 1066名
    (r'\d+\s*:\s*\d+', 'ratio'),                    # 比例 77:1 / 1:213.2
]


def _core_digits(token: str, kind: str) -> list:
    """抽取要素中的核心数字串，用于回原文精确匹配。

    保留数字、小数点、比例冒号（如 38.2% → 38.2，77:1 → 77:1，1:213.2 → 1:213.2），
    剥掉单位/年/百分号等。比例额外返回 a、b 两项，兼容原文写作「77比1」的情况。
    """
    t = token.replace(' ', '')
    core = re.sub(r'[^0-9.:]', '', t)
    if ':' in core:
        a, _, b = core.partition(':')
        # 比例的次级分量（a/b）仅当 ≥2 位才有核对价值（单数字如「1」太常见，会误放行）；
        # 原文若写作「77比1」，a=77 仍能命中，兼顾两种写法。
        extra = [x for x in (a, b) if len(x) >= 2]
        return [core] + extra
    return [core] if core else []


# ============ 第二期：实体名要素 ============
# 政策/文件：《……》
_POLICY_RE = re.compile(r'《([^》\n]{3,40})》')
# 强组织后缀机构名：前缀(2-12汉字) + 强后缀。强后缀过滤掉「党委/高校」等泛词。
# 负向前瞻 (?!长) 防止后缀字被职务头衔吞并（"…人社厅厅长"应只取"…人社厅"，不能让"厅"匹配到"厅长"的厅）
_ORG_SUFFIX = (r'(?:部(?!长)|厅(?!长)|局(?!长)|委|政府|大学|学院|学校|公司|集团|银行|医院|研究院|'
               r'研究所|实验室|科学院|中心|协会|基金会)')
_ORG_RE = re.compile(r'[\u4e00-\u9fa5]{2,12}' + _ORG_SUFFIX)
# 人名：职务头衔 + 姓名(2-3字)。中文姓名多2-3字，贪婪{2,4}会多吃"表示/称"的尾字，故取{2,3}
_TITLE = (r'(?:厅长|局长|主任|处长|科长|副市长|市长|副省长|省长|市委书记|区委书记|'
          r'董事长|副董事长|总经理|副校长|校长|副院长|院长|副部长|部长|司长|'
          r'教授|副教授|研究员|副研究员|记者|律师|医生|老师|先生|女士|博士|院士)')
# 人名后的常见动词首字不纳入姓名，避免「李明表示」被抽成「李明表」
_PERSON_STOP = '表示称说指出认为强调透露介绍建议希望出席参加受访回应'
_PERSON_RE = re.compile(_TITLE + r'\s*[：:]?\s*([^'
                        + re.escape(_PERSON_STOP) + r'\s，。、；：:]{2,3})')


def _norm(s: str) -> str:
    """比对前归一化：去空白与常见标点，减少因排版差异造成的漏命中。"""
    return re.sub(r'[\s,，。、；：:！!？?（）()“”"\'‘’《》\-—…]', '', s or '')


def _max_substr_in(entity: str, content: str, min_len: int) -> int:
    """返回 entity 中「出现在 content 里的最长连续子串」长度（>=min_len）。

    枚举长度从大到小、起点从左到右，用底层 `in` 快查，返回首个命中长度；全不命中返回
    min_len-1。用于判定实体是否「以某种形式」出现在原文中（容忍简称/增删字）。
    """
    n = len(entity)
    for L in range(n, min_len - 1, -1):
        for i in range(0, n - L + 1):
            if entity[i:i + L] in content:
                return L
    return min_len - 1


# 政务/就业领域高频简称 → 全称展开。摘要常写简称、人社厅/住建厅等在就业新闻里极频繁，
# 原文却多写全称（如摘要「陕西省人社厅」vs 原文「陕西省人力资源和社会保障厅」），
# 若不展开会被误判编造。故比对前先生成展开变体，任一变体命中即算通过。
_ORG_ABBR = [
    ('人社', '人力资源和社会保障'),
    ('住建', '住房和城乡建设'),
    ('发改', '发展和改革'),
    ('卫健', '卫生健康'),
    ('教研', '教育'),
    ('工商', '工商行政'),
    ('农业', '农业农村'),
]


def _org_variants(e: str):
    """生成机构名的候选形式（原名 + 简称展开变体）。"""
    variants = [e]
    for abbr, full in _ORG_ABBR:
        if abbr in e:
            variants.append(e.replace(abbr, full))
    return variants


def _entity_hit(entity: str, content_norm: str, kind: str) -> bool:
    """判断单个实体是否能在原文（已归一化）中找到依据。"""
    e = _norm(entity)
    if not e:
        return True
    if e in content_norm:                       # 快路径：完全命中
        return True
    if kind == 'policy':                        # 政策名：要求内文整体命中（低误报）
        return False
    if kind == 'org':
        # 机构名：先用简称展开表找变体（吸收人社厅=人力资源和社会保…厅这类全称差异）
        for v in _org_variants(e):
            if v != e and v in content_norm:
                return True
        # 再按长度分级容差：≤3字为高频简称（人社部/教育部）简称噪声大、跳过；
        # 4-6字专名要求几乎全命中（tol=1）；≥7字长名容忍至多2字增删（吸收全称/简称差）
        n = len(e)
        if n <= 3:
            return True
        tol = 1 if n <= 6 else 2
        return _max_substr_in(e, content_norm, n - tol) >= n - tol
    # 人名：要求姓名整体命中，或至少 2 字连续命中（防「周涛↔王涛」漏网）
    return _max_substr_in(e, content_norm, 2) >= 2


def _collect_entities(summary: str):
    """从摘要抽取候选实体，返回 [(实体, 类型), ...]。"""
    ents = []
    for m in _POLICY_RE.finditer(summary):
        ents.append((m.group(1).strip(), 'policy'))
    for m in _ORG_RE.finditer(summary):
        ents.append((m.group(0).strip(), 'org'))
    for m in _PERSON_RE.finditer(summary):
        ents.append((m.group(1).strip(), 'person'))
    return ents


def check_entities(summary: str, content: str) -> list:
    """返回摘要中「在原文找不到依据」的实体名告警（已去重）。"""
    if not summary or not content:
        return []
    content_norm = _norm(content)
    findings = []
    seen = set()
    # 先按实体去重（同名同类只查一次），并按长度降序优先检查更具体的实体
    uniq = {}
    for ent, kind in _collect_entities(summary):
        uniq.setdefault((_norm(ent), kind), ent)
    for (ent_n, kind), ent in sorted(uniq.items(), key=lambda x: -len(x[0])):
        if _entity_hit(ent, content_norm, kind):
            continue
        label = {'policy': '政策/文件', 'org': '机构名', 'person': '人名'}[kind]
        msg = (f"摘要中的{label}「{ent}」在原文中未找到对应表述，"
               f"疑似张冠李戴或编造，请人工核对")
        if msg not in seen:
            seen.add(msg)
            findings.append(msg)
    return findings


# ============ 对外统一入口 ============
# 闸门分级：数字编造属硬伤（critical，需拦截放行）；实体存疑属软提示（warning，仅标红）。
_LEVEL_BY_KIND = {
    'pct': 'critical', 'year': 'critical', 'scale': 'critical',
    'count': 'critical', 'ratio': 'critical',
    'policy': 'warning', 'org': 'warning', 'person': 'warning',
}


def check_facts_detailed(summary: str, content: str) -> list:
    """返回结构化告警，每项 {level, kind, token, message}。

    level 分两档：
      critical —— 数字要素（百分比/年份/规模/数量/比例）在原文找不到依据，
                  属确定性硬伤，闸门据此拦截条目，必须人工确认后才能导出。
      warning  —— 实体名（政策/机构/人名）存疑，可能是简称或表述差异，
                  仅标红提示，由人判断，不自动拦截。
    """
    if not summary or not content:
        return []
    findings = []
    seen = set()

    def _add(level, kind, token, msg):
        key = (level, kind, msg)
        if key not in seen:
            seen.add(key)
            findings.append({'level': level, 'kind': kind,
                             'token': token, 'message': msg})

    # —— 第一期：数字 ——
    norm_content = re.sub(r'[,\s]', '', content)
    for pat, kind in _PATTERNS:
        for m in re.finditer(pat, summary):
            token = m.group(0).strip()
            cores = _core_digits(token, kind)
            if not any(c and c in norm_content for c in cores):
                _add('critical', kind, token,
                     f"摘要中的「{token}」在原文中未找到对应数字，"
                     f"疑似编造、换算错误或张冠李戴")

    # —— 第二期：实体名 ——
    content_norm = _norm(content)
    for ent, kind in _collect_entities(summary):
        if _entity_hit(ent, content_norm, kind):
            continue
        label = {'policy': '政策/文件', 'org': '机构名', 'person': '人名'}[kind]
        _add('warning', kind, ent,
             f"摘要中的{label}「{ent}」在原文中未找到对应表述，"
             f"疑似张冠李戴或编造，请人工核对")
    return findings


def check_facts(summary: str, content: str) -> list:
    """兼容旧接口：仅返回告警文字列表（不分级）。新调用方请用 check_facts_detailed。"""
    return [f['message'] for f in check_facts_detailed(summary, content)]