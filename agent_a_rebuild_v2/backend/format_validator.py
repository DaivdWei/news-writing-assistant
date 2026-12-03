"""
格式确定性校验（闸门三）。

真实日报的单条版式（见 data/format_examples/）：
    【事件标题】 据来源报道，正文摘要（一段，标题与正文同行、空格分隔）。
    https://原始链接（单独一行）

本模块对生成结果做确定性结构校验 + 可安全自动重排的修复；
无法安全自动修的给出 format_warning，交由前端提示用户核对。

设计原则：只校验「结构」，不臆造「标题该写什么」。
标题的【】包裹由前端 _copyTextOf 与 docx 导出层各自负责；标题的「主体/地区：事件」
「媒体名+类别：事件」前缀由后端 generator 统一定稿（见 _finalize_title），本模块不介入，
避免与既有标题约定冲突（格式校验只管结构，不管标题该写什么）。
"""
import re

# URL 模式（与抓取/复制保持一致）
_URL_RE = re.compile(r'https?://[^\s]+|www\.[^\s]+')
# 来源骨架（用于识别「多条合集」泄漏）。
# ⚠️ 2026-11-30：改为引用 source_resolver 的权威清单——原来这里漏了「发文称」，
# 与 fewshot 的标准不一致（同一句"据XX发文称"两处结论相反）。
from backend.source_resolver import SOURCE_LEAD_RE as _LEAD_RE


def validate_format(title: str, summary: str, url: str) -> dict:
    """对单条结果做格式校验与确定性修复。

    返回：
        {
          "summary": 修复后的摘要（如合并换行、剥离内联链接）,
          "format_ok": bool,            # 是否存在需人工核对的格式问题
          "format_warning": str,        # 需人工核对的问题说明（可空）
          "format_fixed": str,          # 已自动修复的项（可空，仅告知）
        }
    """
    warnings = []
    fixed = []

    title = (title or '').strip()
    summary = (summary or '').strip()
    url = (url or '').strip()

    # 1) 正文必须单段（无内部换行）。自动合并（这是确定且无损的修复）
    if '\n' in summary:
        summary = re.sub(r'\s*\n\s*', '', summary).strip()
        fixed.append("正文含多余换行，已合并为一段")

    # 2) 内联链接：摘要里若嵌了 http 链接，剥离（真实链接由后端/前端单独成行追加，避免重复）
    inline_urls = _URL_RE.findall(summary)
    if inline_urls:
        summary = _URL_RE.sub('', summary).strip('，。 ；; ')
        fixed.append(f"正文内嵌 {len(inline_urls)} 个链接，已移出（链接单独成行在末尾）")

    # 3) 整期合集泄漏：标题+摘要出现多个【】或多个来源骨架 → 疑似多条拼合
    both = (title + '\n' + summary)
    bracket_count = both.count('【')
    if bracket_count > 1:
        warnings.append(f"检测到 {bracket_count} 个【】，疑似输出多条合集，请核对是否应只生成单条")
    lead_count = len(_LEAD_RE.findall(summary))
    if lead_count > 1:
        warnings.append(f"正文出现 {lead_count} 处「据XX报道/称」骨架，疑似多条文拼合，请核对")

    # 4) 多个链接（即便已剥离内联，仍提示用户确认来源）
    #    此处统计标题+摘要残留 + 传入 url 共几个
    all_urls = _URL_RE.findall(both) + ([url] if url else [])
    uniq_urls = []
    for u in all_urls:
        if u not in uniq_urls:
            uniq_urls.append(u)
    if len(uniq_urls) > 1:
        warnings.append(f"检测到 {len(uniq_urls)} 个链接，仅首个生效，请核对来源是否单一")

    # 5) 正文过短
    if len(summary) < 20:
        warnings.append("正文为空或过短（不足 20 字），请核对原文是否抓全")

    # 6) 缺链接（无法溯源）
    if not url:
        warnings.append("缺少来源链接，无法溯源校验，建议补全")

    # 7) 结尾完整性（2026-12-01 新增）
    # 背景：实测各批次 35%~60% 的摘要结尾不带标点（r7 9/20、r10 7/20、r12 9/20、r13 12/20）。
    # generator 的末尾处理已改为"无条件补句号、绝不截断"（截断会丢内容），
    # 所以正常情况下到这里应该已经有标点。若仍然没有，说明上游有异常；
    # 另外末句过短（<12字）也提示——可能是被切断的半句话。
    if summary:
        if summary[-1] not in '。！？.…':
            warnings.append("摘要结尾缺少标点，疑似写断，请核对最后一句是否完整")
        else:
            _last = re.split(r'[。！？]', summary.rstrip('。！？'))[-1].strip()
            if 0 < len(_last) < 12:
                warnings.append(f"末句偏短（「{_last}」），请核对是否被截断")

    return {
        "summary": summary,
        "format_ok": len(warnings) == 0,
        "format_warning": "；".join(warnings),
        "format_fixed": "；".join(fixed),
    }
