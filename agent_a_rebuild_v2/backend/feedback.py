"""
反馈学习模块（12 维度）
本文件已**彻底移除**对老项目（news_summary_system2.0）feedback_learner 的 import 依赖：
原先的 12 维度拆解逻辑已内联到本项目的 FeedbackLearner（纯标准库实现）。

能力：
  - 无 Key（模板模式）：用规则/启发式把「用户修改后的摘要 vs 原摘要」差异拆成 12 维度规则；
  - 有 Key（真 AI 模式）：调用通义千问把差异拆成结构化规则，区分
        正反馈(强化) / 负反馈(排除)，维度仍为：
        词句/逻辑/语法/句式/信息组织/段落/语气/标题/字数/术语/标点/增删。
  - 按双分类（报道类/评述类）分别持久化反馈到本地 JSON；
  - 聚合规则时做「近期优先 + 频率去重」（修复老站全量拼接自相矛盾的问题）。
所有持久化用本地 JSON 文件（data/cache/*_feedback.json），无数据库、无老项目依赖。
"""
import re
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

from backend.config import FEEDBACK_REPORT_FILE, FEEDBACK_COMMENT_FILE
from backend.stores import load_json, append_to_list_file
from backend.generator import QwenClient  # 复用 QwenClient（含 llm_call，无 Key 时自动降级）

# 12 个分析维度
DIMENSIONS = ["词句", "逻辑", "语法", "句式", "信息组织", "段落",
              "语气", "标题", "字数", "术语", "标点", "增删"]

# 就业舆情常见领域术语（用于「术语」维度判定）
DOMAIN_TERMS = ["就业", "招聘", "春招", "秋招", "应届", "毕业生", "高校", "政策",
                "岗位", "社保", "创业", "实习", "薪酬", "薪资", "人才", "职业",
                "培训", "供需", "形势", "签约", "择业"]

# 评述/判断类语气词（用于「语气」维度判定）
TONE_WORDS = ["值得", "凸显", "折射", "启示", "应", "应当", "建议", "需要",
              "必须", "关键", "在于", "表明", "可见", "反映出"]


class FeedbackLearner:
    """
    12 维度反馈分析器（原老站 feedback_learner.FeedbackLearner 的内联实现）。
    比较「原摘要」与「修订后摘要」，产出可注入下次生成 prompt 的规则列表（字符串）。
    无外部依赖，保证老项目被删后仍能正常运行。
    """

    def analyze_feedback(self, original_title: str, original_summary: str,
                         revised_title: str, revised_summary: str,
                         article_source: str = "", article_topic: str = "") -> Dict:
        """
        分析一次用户修改。
        Returns: {success: bool, message: str, rules: List[str]}
        """
        o_sum = (original_summary or "").strip()
        r_sum = (revised_summary or "").strip()
        o_tit = (original_title or "").strip()
        r_tit = (revised_title or "").strip()

        # 没有任何修改则不学习
        if o_sum == r_sum and o_tit == r_tit:
            return {"success": False, "message": "未检测到修改", "rules": []}

        rules: List[str] = []

        # —— 标题 ——
        if o_tit != r_tit:
            rules.append(
                f"标题：原标题『{o_tit or '(空)'}』改为『{r_tit or '(空)'}』；"
                f"注意标题须遵循【类型：核心】格式且控制在 20-35 字。"
            )

        # —— 字数 ——
        delta = len(r_sum) - len(o_sum)
        if abs(delta) >= 20:
            if delta > 0:
                rules.append(f"字数：修订后更长（+{delta}字，{len(o_sum)}→{len(r_sum)}），"
                             f"仍须保持一段式且不超过上限。")
            else:
                rules.append(f"字数：修订后更精炼（-{abs(delta)}字，{len(o_sum)}→{len(r_sum)}），"
                             f"注意保持信息完整。")

        # —— 段落（一段式约束）——
        if "\n" in r_sum and "\n" not in o_sum:
            rules.append("段落：摘要须为一段式，修订后出现了换行，请合并为一段。")

        # —— 标点 ——
        puncts = "。！？；：，、"
        o_p = sum(o_sum.count(p) for p in puncts)
        r_p = sum(r_sum.count(p) for p in puncts)
        if r_p != o_p:
            rules.append(f"标点：修订后标点数从 {o_p} 变为 {r_p}，"
                         f"句末用。！？收尾，避免标点堆砌或缺失。")

        # —— 术语 ——
        new_terms = [t for t in DOMAIN_TERMS if t in r_sum and t not in o_sum]
        if new_terms:
            rules.append("术语：修订后新增行业术语 " + "、".join(new_terms) +
                         "，可保留以凸显专业性。")

        # —— 语气 ——
        added_tone = [w for w in TONE_WORDS if w in r_sum and w not in o_sum]
        if added_tone:
            rules.append("语气：修订后增强判断/建议语气（" + "、".join(added_tone[:3]) +
                         "），评述类可保留，报道类需克制客观。")

        # —— 信息组织（句子数量变化）——
        o_sent = len([s for s in re.split(r"[。！？]", o_sum) if s.strip()])
        r_sent = len([s for s in re.split(r"[。！？]", r_sum) if s.strip()])
        if r_sent != o_sent:
            rules.append(f"信息组织：句数从 {o_sent} 变为 {r_sent}，"
                         f"注意信息密度与逻辑顺序（报道类倒金字塔 / 评述类观点先行）。")

        # —— 增删 ——
        if len(r_sum) > len(o_sum):
            rules.append("增删：相对原文有新增内容，确认新增信息真实且来源可追溯。")
        elif len(r_sum) < len(o_sum):
            rules.append("增删：相对原文做了删减，确认未丢失关键事实（5W1H）。")

        # —— 词句 / 逻辑 / 语法 / 句式（差异较明显时给通用建议）——
        if o_sum and r_sum:
            # 字符级重合度低 → 大改，提示保持风格一致
            common = set(r_sum) & set(o_sum)
            union = set(r_sum) | set(o_sum)
            jacc = len(common) / len(union) if union else 1.0
            if jacc < 0.5:
                rules.append("词句：对原文做了较大润色，生成时保持同样的用词与句式风格。")
                rules.append("逻辑：修订后表述逻辑有调整，生成时遵循用户偏好的论证顺序。")
            # 修订后句子更长（句式更舒展）
            if r_sent and len(r_sum) / r_sent > (len(o_sum) / o_sent if o_sent else 0) + 5:
                rules.append("句式：修订后单句更长、更舒展，生成时可适度保留该句式。")

        # 兜底：若以上都未触发，至少给一条通用规则
        if not rules:
            rules.append("词句：对原文做了润色调整，生成时保持同样的风格。")

        return {"success": True, "message": f"已分析 {len(rules)} 个维度", "rules": rules}


# 模块级单例（规则拆解无需 Key）
_learner = FeedbackLearner()

# ===== 12 维度提示词（few-shot，供有 Key 时调用通义千问）=====
_FEEDBACK_FEWSHOT = """示例：
【文章类型】报道类
【原摘要】据某媒体报道，今年毕业生就业形势严峻。
【修订后摘要】据人社部报道，2024届高校毕业生就业形势总体稳定，市场化岗位逐步恢复。
输出：{"rules":[{"sign":"强化","dimension":"术语","rule":"补充『人社部』『2024届』等权威主体与具体届别，增强可信度"},{"sign":"排除","dimension":"词句","rule":"避免『严峻』等主观定性，改用『总体稳定』等客观表述"}]}

示例：
【文章类型】评述类
【原摘要】据某刊文称，应当重视就业问题。
【修订后摘要】据光明日报刊文称，破解结构性就业矛盾，关键在于畅通供需对接通道。
输出：{"rules":[{"sign":"强化","dimension":"逻辑","rule":"观点先行并给出『关键在…』的因果判断，强化评述站位"},{"sign":"强化","dimension":"标题","rule":"标题用【XX刊文：核心观点】格式"}]}"""


def _llm_analyze_feedback(client: QwenClient, original_title: str, original_summary: str,
                          revised_title: str, revised_summary: str,
                          article_type: str, source: str, topic: str) -> Optional[List[str]]:
    """
    有 Key 时调用通义千问，把「修订后 vs 原」的差异拆成 12 维度结构化规则。
    区分正反馈(强化) / 负反馈(排除)。返回规则字符串列表；失败返回 None（走规则兜底）。
    """
    if client.template_mode or client._Generation is None:
        return None
    prompt = f"""你是一个舆情摘要风格学习器。用户把系统生成的摘要修改成了更满意的版本。
请对比「原摘要」与「修订后摘要」，把差异拆成改写规则。维度仅限以下 12 个：
词句 / 逻辑 / 语法 / 句式 / 信息组织 / 段落 / 语气 / 标题 / 字数 / 术语 / 标点 / 增删。
对每个有差异的维度，判断是「正反馈(强化)」还是「负反馈(排除)」：
- 强化：用户希望今后更多这样写；
- 排除：用户不希望今后这样写。
仅输出一个 JSON，不要输出其它内容，格式：
{{"rules":[{{"sign":"强化|排除","dimension":"维度名","rule":"具体规则"}}, ...]}}

{_FEEDBACK_FEWSHOT}

【文章类型】{article_type}
【来源】{source}
【主题】{topic}
【原标题】{original_title}
【原摘要】{original_summary}
【修订后标题】{revised_title}
【修订后摘要】{revised_summary}
"""
    text = client.llm_call(prompt)
    if not text:
        return None
    # 解析 JSON（容错：抽取第一个 {...}）
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = __import__("json").loads(m.group())
    except Exception:
        return None
    rules_out: List[str] = []
    for item in data.get("rules", []):
        sign = item.get("sign", "强化")
        dim = item.get("dimension", "词句")
        rule = (item.get("rule") or "").strip()
        if not rule:
            continue
        # 规范化正负符号前缀，便于下次生成拼回 prompt
        if sign in ("排除", "负反馈"):
            rules_out.append(f"【排除·{dim}】{rule}")
        else:
            rules_out.append(f"【强化·{dim}】{rule}")
    return rules_out if rules_out else None


def learn_feedback(original_title: str, original_summary: str,
                   revised_title: str, revised_summary: str,
                   article_type: str, source: str = "", topic: str = "") -> Dict:
    """
    分析一次用户修改，按类别存入对应反馈档案。
    优先尝试 LLM 结构化拆解（有 Key 时）；失败或无 Key 时降级为规则拆解。
    返回：{success, message, rules, article_type, total_count}
    """
    # 1) 有 Key 时优先用 LLM 结构化拆解
    rules: Optional[List[str]] = None
    used_llm = False
    try:
        client = QwenClient()
        if not client.template_mode:
            rules = _llm_analyze_feedback(
                client, original_title, original_summary,
                revised_title, revised_summary, article_type, source, topic)
            used_llm = rules is not None
    except Exception:
        rules = None

    # 2) 无 Key 或 LLM 失败 → 规则拆解（原 12 维度启发式）
    if not rules:
        fb = _learner.analyze_feedback(
            original_title, original_summary, revised_title, revised_summary,
            article_source=source, article_topic=topic)
        if not fb.get("success"):
            return {"success": False, "message": fb.get("message", "未检测到修改"),
                    "rules": [], "article_type": article_type, "total_count": 0}
        rules = fb.get("rules", [])
    else:
        # LLM 返回成功，但需确保确有修改（标题或正文变化）
        if (original_summary or "").strip() == (revised_summary or "").strip() and \
           (original_title or "").strip() == (revised_title or "").strip():
            return {"success": False, "message": "未检测到修改",
                    "rules": [], "article_type": article_type, "total_count": 0}

    record = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "article_type": article_type,
        "original_title": original_title,
        "revised_title": revised_title,
        "original_summary": original_summary,
        "revised_summary": revised_summary,
        "rules": rules,
        "source": source,
        "topic": topic,
        "method": "llm" if used_llm else "rule",
    }
    file = FEEDBACK_REPORT_FILE if article_type == "报道类" else FEEDBACK_COMMENT_FILE
    arr = append_to_list_file(file, record)
    return {"success": True, "message": fb_message(used_llm),
            "rules": rules, "article_type": article_type, "total_count": len(arr)}


def fb_message(used_llm: bool) -> str:
    return "已用 AI 结构化学习" if used_llm else "已用规则学习"


def _trim_rule(r: str, max_len: int = 70) -> str:
    """规则串限长——防单条规则过长把提示词撑爆（2026-11-30：提示词过长会让规则整体失效）。"""
    r = (r or '').strip()
    if len(r) <= max_len:
        return r
    return r[:max_len].rstrip() + '…'


def get_feedback_rules_split(article_type: str, max_rules: int = 12,
                             max_title_rules: int = 4) -> tuple:
    """聚合历史反馈规则，**按维度分开返回**：(摘要规则, 标题规则)。

    为什么分开：反馈的 LLM 拆解已把维度标进规则串（【强化·标题】/【排除·词句】…），
    但原先标题规则与摘要规则混在同一张档案、一起注入，导致"标题要具体"这类规则
    被当成摘要规则使用。标题规则只对标题生成有意义，必须单独成段。

    同时限长（每条 ≤70 字）与限量（摘要 ≤12 条、标题 ≤4 条）：提示词过长会让
    真正要执行的规则被淹没（实测 14306 字时新规则几乎不生效，缩到 5279 字后立即见效）。
    """
    file = FEEDBACK_REPORT_FILE if article_type == "报道类" else FEEDBACK_COMMENT_FILE
    arr = load_json(file, default=[])
    if not arr:
        return [], []

    weighted = Counter()
    for i, rec in enumerate(arr):
        recency = (i + 1) / len(arr)      # 越近权重越高
        for r in rec.get("rules", []):
            weighted[_trim_rule(r)] += 0.4 + recency

    title_re = re.compile(r'【[^】]*·标题】')
    title_rules, summary_rules = [], []
    for r, _w in weighted.most_common():
        if title_re.search(r):
            if len(title_rules) < max_title_rules:
                title_rules.append(r)
        elif len(summary_rules) < max_rules:
            summary_rules.append(r)
    return summary_rules, title_rules


def get_feedback_rules(article_type: str, max_rules: int = 12) -> List[str]:
    """
    聚合某类别的历史反馈规则，按「近期优先 + 频率加权」去重，
    避免老站全量拼接导致 prompt 膨胀/矛盾（逆向报告 8.3）。
    2026-11-30 起默认上限由 30 降到 12，并按条限长——提示词过长会让规则整体失效。
    """
    file = FEEDBACK_REPORT_FILE if article_type == "报道类" else FEEDBACK_COMMENT_FILE
    arr = load_json(file, default=[])
    if not arr:
        return []

    # 频率统计（带时间衰减：越近权重越高）
    weighted = Counter()
    for i, rec in enumerate(arr):
        recency = (i + 1) / len(arr)  # 0~1，越靠后越新
        for r in rec.get("rules", []):
            weighted[_trim_rule(r)] += 0.4 + recency

    # 取权重最高的若干条，最近记录优先保证可见
    top = [r for r, _ in weighted.most_common(max_rules)]
    # 若历史不多，直接按最近记录顺序返回（去重）
    if len(top) < max_rules:
        seen = set()
        ordered = []
        for rec in reversed(arr):
            for r in rec.get("rules", []):
                r = _trim_rule(r)
                if r not in seen:
                    seen.add(r)
                    ordered.append(r)
        top = ordered[:max_rules]
    return top


def get_feedback_history(article_type: str = None, limit: int = 50) -> List[Dict]:
    """读取反馈历史（可按类别）"""
    files = []
    if article_type in (None, "报道类"):
        files.append(("报道类", FEEDBACK_REPORT_FILE))
    if article_type in (None, "评述类"):
        files.append(("评述类", FEEDBACK_COMMENT_FILE))
    out = []
    for label, f in files:
        for rec in load_json(f, default=[]):
            rec_copy = dict(rec)
            rec_copy["_type"] = label
            out.append(rec_copy)
    out.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return out[:limit]
