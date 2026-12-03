"""
文章双分类模块（核心：报道类 / 评述类）
判断依据：来源媒体 + 标题关键词 + 正文语气，返回类别标签与置信度。
置信度用于前端展示「报道类/评述类」标签并可提示用户「分类存疑」。

分类策略（两档，自动降级）：
  1) 有 Key（通义千问可用）时：调用 LLM 做语义判别（few-shot），返回类别 + 置信度；
  2) 无 Key 或 LLM 失败时：使用正则快速路径（标题关键词 + 来源标注 + 媒体倾向 + 语气），
     保证沙箱/模板模式下流程不中断。
"""
import json
import re
from typing import Dict, List, Optional

from backend.source_resolver import classify_source_type
from backend.config import is_qwen_available
from backend.generator import QwenClient, _MEDIA_CATEGORY, _clean_media_name

# 评述类标题强特征词
# ⚠️ 2026-11-30 移除单字「说」：真实语料里「代表委员/专家/过来人这样说」是记者采访稿的
# 固定句式（标准简报一律归报道类），把它当评述强信号会误判。多字「说法」可保留。
COMMENT_TITLE_KEYWORDS = ['评', '论', '谈', '观察', '解码', '观点', '社论', '时评',
                          '评述', '评论', '说法', '析', '看', '思考', '建言']
# 记者采访/多方观点稿的强信号（标准简报按报道类处理，即便通篇是专家观点）
INTERVIEW_MARKS = ['记者采访', '记者就此采访', '采访了', '受访者', '受访', '这样说',
                   '各有说法', '听听大家', '记者获悉', '记者从', '本报记者', '通讯员']
# 报道类来源标注
REPORT_SOURCE_MARK = '报道'
COMMENT_SOURCE_MARK = ['刊文', '评述', '发表评论性文章称']

# 评述类细分：报刊 / 社交媒体来源特征（用于显式判断，避免仅靠来源字符串猜测）
NEWSPAPER_MARKS = ['报', '刊', '杂志', '电子报', '通讯社', '日报', '晚报', '晨报',
                   '周报', '传媒集团', '出版社']
SOCIAL_MARKS = ['微博', '微信', '公众号', '头条号', '抖音', '快手', '知乎', '小红书',
                '百家号', '搜狐号', '网易号', '企鹅号', '自媒体', 'b站', 'B站',
                '澎湃号', '顶端号', '大风号', '一点号', '客户端']


def _classify_comment_subtype(source: str) -> str:
    """评述类文章细分来源类型：报刊 / 社交媒体。

    ⚠️ 2026-11-30 修正（经用户质疑后重定）：
    判定顺序 = **媒体名实测表优先** → 发布平台 → 报纸名兜底。
    · 旧版「平台优先」把报纸本名的一致性牺牲掉了（如「人民日报客户端」会被判社媒）；
    · 现改为：媒体名在实测表里（经济日报/人民日报等6家）→ 按表走，报刊口径；
      表里没有的（如「宁波晚报」）→ 看发布平台，发在头条号/公众号上算社交媒体。
    · **本函数只决定"评述类文章用哪种来源表述"（刊文称 / 发表评论性文章称），
      不决定文章是报道类还是评述类**——那是分类器按标题与正文内容判的。
      实测语料里头条号来源的条目 83% 是报道类，平台不参与报道/评述的判定。
    """
    s = (source or '').strip()
    name = _clean_media_name(s)
    if name in _MEDIA_CATEGORY:
        return '报刊' if _MEDIA_CATEGORY[name] == '刊文' else '社交媒体'
    if any(k in s for k in SOCIAL_MARKS):
        return '社交媒体'
    if any(k in s for k in NEWSPAPER_MARKS):
        return '报刊'
    return '社交媒体'


def _regex_classify(title: str, source: str, content: str) -> Dict:
    """
    正则快速路径（无 Key 时使用）：标题关键词 + 来源标注 + 媒体倾向 + 正文语气打分。
    返回 {article_type, confidence, reasons}。
    """
    score_report = 0.0   # 报道类得分
    score_comment = 0.0  # 评述类得分
    reasons: List[str] = []

    # 1) 标题关键词（评述类强信号）
    if any(k in title for k in COMMENT_TITLE_KEYWORDS):
        score_comment += 0.45
        reasons.append("标题含评述类特征词（评/论/谈/观察/观点等）")

    # 1a) 明确的评论体裁标记 → 评述类强信号（优先于采访信号）
    # 「XX刊文：」「XX评论：」是简报里评述类的显式标记，来源串里常常没有这个词
    # （如来源="工人日报"、标题="工人日报刊文：…"），旧版只查来源导致 26 条被误判。
    genre_text = (title or '') + '\n' + (source or '')
    genres = [w for w in ('刊文', '刊发', '评论', '评述', '时评', '社论', '网评') if w in genre_text]
    if genres:
        score_comment += 0.60
        reasons.append("标题/来源含明确评论体裁标记（" + "、".join(genres[:2]) + "）")

    # 1b) 记者采访 / 多方说法强信号 → 报道类（2026-11-30 新增）
    # 依据：标准简报里含专家观点的条目 84% 走报道类，其中记者采访稿一律如此；
    #       「代表委员谈…」「专家这样说…」即便通篇观点，仍是记者采访的报道。
    # 有明确评论体裁标记时不叠此信号，避免把「刊文」压成报道。
    itext = (title or '') + '\n' + (content or '')[:800]
    hits_interview = [w for w in INTERVIEW_MARKS if w in itext]
    if hits_interview and not genres:
        score_report += 0.50
        reasons.append("含记者采访/多方说法信号（" + "、".join(hits_interview[:3]) + "）→按报道类")

    # 2) 来源标注（报道/刊文）
    if '刊文' in source or '电子报' in source:
        score_comment += 0.35
        reasons.append("来源标注为「刊文」（电子报/报刊评述）")
    elif '评述' in source or '发表评论性文章称' in source:
        score_comment += 0.30
        reasons.append("来源标注为「评述」")
    elif '报道' in source or source.startswith('头条号'):
        score_report += 0.30
        reasons.append("来源标注为「报道」或头条号转发")

    # 3) 媒体倾向
    lean = classify_source_type(source)
    if lean == '评述类':
        score_comment += 0.20
        reasons.append(f"媒体「{source}」倾向评述类")
    elif lean == '报道类':
        score_report += 0.20
        reasons.append(f"媒体「{source}」倾向报道类")

    # 4) 正文语气（极简启发式：评述类更多主观判断词）
    comment_tone = ['认为', '应', '应当', '建议', '值得', '必须', '凸显', '折射',
                    '反映出', '启示', '须', '关键在于', '需要']
    if content:
        hit = sum(1 for w in comment_tone if w in content[:500])
        if hit >= 3:
            score_comment += min(0.20, hit * 0.05)
            reasons.append("正文出现较多主观判断词")

    # 5) 兜底：标题纯事件陈述 → 报道类
    if not reasons:
        score_report += 0.3
        reasons.append("无明确评述特征，按事件陈述归为报道类")

    total = score_report + score_comment
    if total == 0:
        article_type = "报道类"
        confidence = 0.5
    elif score_comment > score_report:
        article_type = "评述类"
        confidence = round(score_comment / total, 2)
    else:
        article_type = "报道类"
        confidence = round(score_report / total, 2)

    comment_subtype = _classify_comment_subtype(source) if article_type == "评述类" else None
    return {
        "article_type": article_type,
        "confidence": confidence,
        "reasons": reasons,
        "comment_subtype": comment_subtype,
    }


# ===== 有 Key 时的 LLM 语义判别（few-shot）=====
_CLASSIFY_FEWSHOT = """示例1：
【标题】教育部部署2024届高校毕业生就业服务月活动
【来源】教育部
【正文】本报讯 教育部近日印发通知，面向2024届高校毕业生开展就业服务月，提供岗位超百万个。
输出：{"article_type":"报道类","confidence":0.95,"reason":"客观事件报道，无主观评论"}

示例2：
【标题】以系统思维破解结构性就业矛盾
【来源】光明日报
【正文】破解就业结构性矛盾，关键在于畅通供需对接通道，应进一步强化产教融合。
输出：{"article_type":"评述类","confidence":0.92,"reason":"观点先行、含主观判断与建议"}

示例3（关键：记者采访稿即便满是专家观点，仍属报道类）：
【标题】秋招没有心仪Offer，先就业还是先择业？应届生、过来人与就业专家这样说
【来源】头条号"宁波晚报"
【正文】记者就此采访了应届毕业生、职场"过来人"以及高校就业工作相关负责人，听听大家不同的故事和思考。专家指出，应先就业再寻找方向。
输出：{"article_type":"报道类","confidence":0.95,"reason":"记者采访多方观点，无作者本人评论立场，按报道类"}"""


def _llm_classify(client: QwenClient, title: str, source: str, content: str) -> Optional[Dict]:
    """
    调用通义千问做语义判别，返回 {article_type, confidence, reasons} 或 None（解析失败则降级）。
    """
    if client.template_mode or client._Generation is None:
        return None
    snippet = (content or "")[:800]
    prompt = f"""你是新闻双分类器，判断文章属于「报道类」还是「评述类」。
报道类：客观陈述事实、5W 要素、倒金字塔、无主观评论。
评述类：观点先行、含主观判断/建议/解读、立场鲜明。
仅输出一个 JSON：{{"article_type":"报道类|评述类","confidence":0.0~1.0,"reason":"简短理由"}}，不要输出其它内容。

{_CLASSIFY_FEWSHOT}

【标题】{title}
【来源】{source}
【正文】{snippet}
"""
    text = client.llm_call(prompt)
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group())
    except Exception:
        return None
    at = data.get("article_type")
    if at not in ("报道类", "评述类"):
        return None
    try:
        conf = float(data.get("confidence", 0.6))
    except Exception:
        conf = 0.6
    conf = max(0.0, min(1.0, conf))
    reason = data.get("reason", "通义千问语义判别")
    comment_subtype = _classify_comment_subtype(source) if at == "评述类" else None
    return {
        "article_type": at,
        "confidence": round(conf, 2),
        "reasons": [f"通义千问语义判别：{reason}"],
        "comment_subtype": comment_subtype,
    }


def classify_article(title: str = "", source: str = "", content: str = "") -> Dict:
    """
    判断文章属于「报道类」还是「评述类」。
    优先级：有 Key → LLM 语义判别（few-shot）；否则/失败 → 正则快速路径。

    Returns:
        {
            "article_type": "报道类" | "评述类",
            "confidence": 0~1 浮点，
            "reasons": [说明列表]
        }
    """
    title = (title or '').strip()
    source = (source or '').strip()
    content = (content or '').strip()

    # 正则结果作为兜底（始终计算）
    regex_result = _regex_classify(title, source, content)

    # 正则结论已明确（置信度够高）时直接采用，跳过一次大模型调用，省下 ~40s/篇；
    # 仅在正则判断模糊（置信度低）时才用 LLM 语义判别兜底。
    #
    # ⚠️ 2026-11-30 阈值 0.6 → 0.70：confidence = 胜方得分/总分，
    #   0.60 意味着 60:40 就认定结论可靠——但 60:40 已经相当接近，
    #   而分类错一次会连带整条摘要的文体、标题、来源表述全错（代价远高于一次调用）。
    #   0.70 让 70:30 以下的都交 LLM 复核；代价是每篇多约 5~10 秒。
    if is_qwen_available() and regex_result["confidence"] < 0.70:
        try:
            client = QwenClient()
            llm = _llm_classify(client, title, source, content)
            if llm:
                return llm
        except Exception:
            pass
    # 无 Key 或 LLM 失败 → 正则路径
    return regex_result
