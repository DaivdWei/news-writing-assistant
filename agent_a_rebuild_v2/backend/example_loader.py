"""
范文加载与双分类风格档案模块
- 批量提取 examples/ 下 41 份 docx 中的舆情条目（约 909 条）
- 依据来源标注（「据XX报道」vs「据XX刊文/评述」）主动分为报道类/评述类
- 为每类建立独立风格档案（report_style.json / comment_style.json），分别缓存
复用老站 example_loader.py 的多范文解析思路；风格分析复用 generator.QwenClient。
"""
import re
import threading
import logging
from pathlib import Path
from typing import Dict, List

from docx import Document

from backend.source_resolver import SOURCE_LEAD_WORDS, resolve_toutiao_media
from backend.config import (EXAMPLES_DIR, EXAMPLES_CACHE, REPORT_STYLE_FILE,
                    COMMENT_STYLE_FILE, CORPUS_FILE, is_qwen_available)
from backend.generator import QwenClient
from backend.stores import load_json, save_json

logger = logging.getLogger(__name__)


def _read_docx_text(path: Path) -> str:
    """用 python-docx 读取段落文本，保留段落换行"""
    try:
        doc = Document(str(path))
        paras = [p.text for p in doc.paragraphs]
        return "\n".join(paras)
    except Exception:
        return ""


def _split_entries(text: str) -> List[Dict]:
    """
    把一份简报文本切分为多条舆情条目。
    每条以【标题】开头，正文到下一个【或文末。
    """
    entries = []
    # 找到所有【...】标题位置
    matches = list(re.finditer(r'【([^】]{2,60})】', text))
    for i, mt in enumerate(matches):
        title = mt.group(1).strip()
        start = mt.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if len(body) < 15:
            continue
        # 跳过文档级标题/摘要/关键词
        if title in ('摘要', '关键词', '高校毕业生就业舆情简报') or '舆情简报' in title:
            continue

        # 提取来源标注：据 XX 报道/刊文/评述
        # 2026-12-05 修：原正则 `(?:A|B|C)` 没给备选组加捕获括号，
        # 后面却调 src_m.group(2) → IndexError，这个函数其实一直是坏的。
        # 因为有 examples_cache.json 兜底，从没被发现（只有点"重建范文"才会崩）。
        src_m = re.search(r'据\s*([^，。：:]{1,30}?)\s*(' + '|'.join(SOURCE_LEAD_WORDS) + ')', body)
        if src_m:
            raw_src = src_m.group(1).strip()
            mark = src_m.group(2)
            source = resolve_toutiao_media(raw_src) if '头条号' in raw_src else raw_src
            article_type = '报道类' if mark == '报道' else '评述类'
        else:
            source = ''
            article_type = '报道类'

        # 正文去掉来源前缀的冗余
        summary = body
        entries.append({
            'title': title, 'summary': summary, 'source': source,
            'article_type': article_type,
        })
    return entries


def extract_examples() -> Dict:
    """
    扫描 EXAMPLES_DIR 全部 docx，提取并双分类，写入 examples_cache.json。
    返回统计信息。
    """
    docx_files = sorted(EXAMPLES_DIR.glob('*.docx'))
    all_entries = []
    for f in docx_files:
        text = _read_docx_text(f)
        if not text:
            continue
        for e in _split_entries(text):
            e['file'] = f.name
            all_entries.append(e)

    report = [e for e in all_entries if e['article_type'] == '报道类']
    comment = [e for e in all_entries if e['article_type'] == '评述类']

    cache = {
        "total": len(all_entries),
        "report_count": len(report),
        "comment_count": len(comment),
        "files": [f.name for f in docx_files],
        "entries": all_entries,
    }
    save_json(EXAMPLES_CACHE, cache)
    return {"total": len(all_entries), "report": len(report),
            "comment": len(comment), "files": len(docx_files)}


def build_style_profiles(force: bool = False) -> Dict:
    """
    为每类建立风格档案并缓存。有 Key 调用 LLM，否则用本地统计。返回统计信息。

    ═══════════════════════════════════════════════════════════════════
    2026-12-05 改：原来只从 examples_cache.json（951 条）建风格档案，
    而那 951 条**全部来自 data/examples/ 那 41 份 3 月的新格式简报**。

    问题（用户点破）：「9/10/11 月填了近三个月的简报，风格档案里没有它们？」
    —— 对，确实没有。语料库里 1503 条 9/10/11 月的条目**只进了 few-shot 检索池，
    没进风格统计**。等于系统读的近三个月写法，只在"找相似范例"时用得上，
    在"学你的用词/句长/句式"时一点没用上。

    现在改成：**优先用全量语料库（corpus.json，3809 条，分媒体报道/评述）**；
    语料库缺失时才回退到 examples_cache（951 条）。
    ═══════════════════════════════════════════════════════════════════
    """
    entries = []
    source = ''

    # 一级：全量语料库（覆盖 9/10/11 月等近期产出）
    corpus = _load_corpus_cached()
    corpus_entries = corpus.get('entries') if isinstance(corpus, dict) else None
    if corpus_entries:
        # 剔除乱码条目；风格统计只看摘要（那是编辑的最终写法）
        entries = [dict(e,
                        # 统一字段名，下游 analyze_writing_style 用 title/summary/article_type
                        title=e.get('title', ''),
                        summary=e.get('summary', ''),
                        article_type=e.get('article_type', '报道类'))
                   for e in corpus_entries
                   if str(e.get('garbled', 'False')).lower() != 'true' and e.get('summary')]
        source = 'corpus'

    # 二级：回退到 41 份范文提取的 951 条
    if not entries:
        if not EXAMPLES_CACHE.exists():
            extract_examples()
        cache = load_json(EXAMPLES_CACHE, default={})
        entries = cache.get('entries', [])
        source = 'examples_cache'

    report = [e for e in entries if e['article_type'] == '报道类']
    comment = [e for e in entries if e['article_type'] == '评述类']

    client = QwenClient()

    need_report = force or not REPORT_STYLE_FILE.exists()
    need_comment = force or not COMMENT_STYLE_FILE.exists()

    # ⚠️ 2026-12-05 实测：连续两次 analyze_writing_style 时，第二次非常容易返回空
    # （百炼侧限流，两次调用间隔太短）。原代码在这里不重试、也不报错，
    # 结果就是 comment_style.analysis 静默变成空字符串 —— 评述类从此没有风格指导。
    # 处理：每次之间 sleep 6 秒；空了再重试一次；仍失败就保留旧档案不动（不覆盖成空）。
    import time as _time

    def _build_with_retry(_examples, _label, _file, _old_file):
        for _attempt in range(2):
            _text = client.analyze_writing_style(_examples, _label)
            if (_text or '').strip():
                save_json(_file, {"label": _label, "count": len(_examples),
                                  "analysis": _text, "samples": _examples[:20],
                                  "source": source})
                return _text
            logger.warning("[风格档案] %s 第 %d 次返回空，稍后重试", _label, _attempt + 1)
            _time.sleep(6)
        # 两次都空：保留旧档案，绝不写空覆盖
        logger.error("[风格档案] %s 两次均失败，保留旧档案不动", _label)
        return None

    if need_report:
        _build_with_retry(report, "报道类", REPORT_STYLE_FILE, None)
        _time.sleep(6)          # 与下一次调用拉开间隔，避免限流
    if need_comment:
        _build_with_retry(comment, "评述类", COMMENT_STYLE_FILE, None)

    return {
        "report_count": len(report),
        "comment_count": len(comment),
        "source": source,
        "qwen_available": not client.template_mode,
        "report_built": need_report,
        "comment_built": need_comment,
    }


def load_style(article_type: str) -> str:
    """读取某类别的风格档案文本（供生成时注入 prompt）"""
    f = REPORT_STYLE_FILE if article_type == '报道类' else COMMENT_STYLE_FILE
    data = load_json(f, default={})
    return data.get('analysis', '')


# ============ 语料库读取缓存（2026-11-30）============
# corpus.json 12.9MB，单次读取+解析实测 57ms。前端每翻一页、每次看总览都会重新读一遍
# （翻 10 页 = 0.6 秒纯 IO）。这里按 mtime 缓存：语料重建后 mtime 变化会自动重读，
# 不需要手工清缓存。
_CORPUS_CACHE = {'mtime': None, 'data': None}
_CORPUS_LOCK = threading.Lock()


def _load_corpus_cached() -> Dict:
    """读语料库（带 mtime 缓存）。文件缺失或损坏时返回 {}，与 load_json 行为一致。"""
    try:
        mtime = CORPUS_FILE.stat().st_mtime
    except OSError:
        return {}
    if _CORPUS_CACHE['data'] is not None and _CORPUS_CACHE['mtime'] == mtime:
        return _CORPUS_CACHE['data']
    with _CORPUS_LOCK:
        # 双重检查：可能已被其他线程读好
        try:
            mtime = CORPUS_FILE.stat().st_mtime
        except OSError:
            return {}
        if _CORPUS_CACHE['data'] is not None and _CORPUS_CACHE['mtime'] == mtime:
            return _CORPUS_CACHE['data']
        data = load_json(CORPUS_FILE, default={})   # 真正的读盘（勿改成本函数，会无限递归）
        _CORPUS_CACHE['mtime'] = mtime
        _CORPUS_CACHE['data'] = data
    return data


def get_examples(filter_type: str = None, page: int = 1, page_size: int = 20,
                 scope: str = 'all') -> Dict:
    """分页读取语料条目。

    scope='all'（默认）：全量语料库 data/corpus/corpus.json（4123 条，其中 2278 条
        带回抓原文）——这才是真正投喂给系统的语料。
    scope='legacy'：旧版只从 data/examples/ 那 41 份 docx 提取的 951 条范文。

    2026-11-30：此前前端「语料」页只读 examples_cache（951 条），
    用户指出"投了那么多语料，怎么还是那900来条"——现已改为读全量语料库。
    """
    if scope == 'legacy':
        cache = load_json(EXAMPLES_CACHE, default={})
        entries = cache.get('entries', [])
        report_count = cache.get('report_count', 0)
        comment_count = cache.get('comment_count', 0)
    else:
        corpus = _load_corpus_cached()
        entries = corpus.get('entries', [])
        report_count = corpus.get('report_count', 0)
        comment_count = corpus.get('comment_count', 0)
    if filter_type in ('报道类', '评述类'):
        entries = [e for e in entries if e.get('article_type') == filter_type]
    total = len(entries)
    start = (page - 1) * page_size
    page_items = entries[start:start + page_size]
    # 列表页不需要原文全文，去掉以免响应体过大
    slim = [{k: v for k, v in e.items() if k != 'content'} for e in page_items]
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": slim,
        "report_count": report_count,
        "comment_count": comment_count,
    }


def get_overview_stats() -> Dict:
    """系统总览统计"""
    corpus = _load_corpus_cached()
    rep_fb = load_json(REPORT_STYLE_FILE, default={})
    com_fb = load_json(COMMENT_STYLE_FILE, default={})
    return {
        # 全量语料库条目数（2026-11-30 起不再用旧 examples_cache 的 951）
        "examples_total": corpus.get('total', 0),
        "corpus_with_content": corpus.get('with_content', 0),
        "report_count": corpus.get('report_count', 0),
        "comment_count": corpus.get('comment_count', 0),
        "style_report_ready": bool(rep_fb),
        "style_comment_ready": bool(com_fb),
        "qwen_available": is_qwen_available(),
        "examples_dir": str(EXAMPLES_DIR),
    }
