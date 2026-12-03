"""
记忆模块：记忆「近一周」用户采集与生成的内容。
用于舆情监测的连续性——随时回看本周处理过哪些就业舆情，避免重复、看趋势。

设计要点：
  - 每条记录含时间戳，按「最近 N 天」窗口过滤（默认 7 天，即「近一周」）；
  - 支持按双分类（报道类/评述类）与关键词（标题/正文/来源）筛选；
  - 每次新增时自动清理超过窗口的旧记录（自动过期，无需手动维护）；
  - 统计近一周的来源分布，辅助判断本周媒体覆盖。
所有持久化用本地 JSON 文件（data/cache/memory.json），无数据库。
"""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,   timedelta
from typing import Dict, List, Optional

from backend.config import MEMORY_FILE
from backend.stores import load_json, save_json

DEFAULT_DAYS = 7  # 近一周

# 写入串行化 + 异步化：记忆写入不阻塞生成主流程，避免「生成越多越卡」的 O(N²) 放大。
# max_workers=1 保证读改写串行，避免并发写同一 JSON 文件造成损坏。
_mem_lock = threading.Lock()
_mem_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mem-write")


def submit_memory(kind: str, title: str = "", summary: str = "", source: str = "",
                 url: str = "", article_type: str = "", topic: str = "",
                 days: int = DEFAULT_DAYS) -> None:
    """异步落盘（fire-and-forget）：提交到后台线程，调用方无需等待，不阻塞请求。"""
    _mem_executor.submit(lambda: add_memory(
        kind=kind, title=title, summary=summary, source=source,
        url=url, article_type=article_type, topic=topic, days=days))



def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _cutoff_iso(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def add_memory(kind: str, title: str = "", summary: str = "",
               source: str = "", url: str = "", article_type: str = "",
               topic: str = "", days: int = DEFAULT_DAYS) -> Dict:
    """
    记录一条记忆（采集或生成的内容）。自动清理超过 days 天的旧记录。
    kind: 'collect'（采集）| 'search'（搜索）| 'generate'（生成）
    返回：{success, id, total}
    """
    rec = {
        "id": uuid.uuid4().hex[:12],
        "ts": _now_iso(),
        "kind": kind,
        "article_type": article_type or "",
        "title": (title or "").strip(),
        # 截断摘要，避免正文全文灌入 memory.json 导致文件无限膨胀、后续全量重写变慢
        "summary": (summary or "").strip()[:800],
        "source": (source or "").strip(),
        "url": (url or "").strip(),
        "topic": (topic or "").strip(),
    }
    with _mem_lock:
        arr = load_json(MEMORY_FILE,  default=[])
        if not isinstance(arr, list):
            arr = []
        arr.append(rec)
        # 自动过期：仅保留窗口内的记录
        cutoff = _cutoff_iso(days)
        arr = [r for r in arr if r.get("ts", "") >= cutoff]
        save_json(MEMORY_FILE, arr)
    return {"success": True, "id": rec["id"], "total": len(arr)}


def get_memory(days: int = DEFAULT_DAYS, article_type: Optional[str] = None,
               keyword: Optional[str] = None) -> Dict:
    """读取近 days 天记忆，支持类型/关键词筛选，按时间倒序。"""
    arr = load_json(MEMORY_FILE, default=[])
    if not isinstance(arr, list):
        arr = []
    cutoff = _cutoff_iso(days)
    items = [r for r in arr if r.get("ts", "") >= cutoff]
    if article_type:
        items = [r for r in items if r.get("article_type") == article_type]
    if keyword:
        kw = keyword.strip().lower()
        items = [r for r in items
                 if kw in ((r.get("title", "") + r.get("summary", "") + r.get("source", "")).lower())]
    items.sort(key=lambda x: x.get("ts", ""), reverse=True)
    return {"items": items, "stats": _stats(items)}


def memory_stats(days: int = DEFAULT_DAYS) -> Dict:
    arr = load_json(MEMORY_FILE, default=[])
    if not isinstance(arr, list):
        arr = []
    cutoff = _cutoff_iso(days)
    items = [r for r in arr if r.get("ts", "") >= cutoff]
    return {"stats": _stats(items), "total": len(items)}


def cleanup_memory(days: int = DEFAULT_DAYS) -> Dict:
    """手动清理超过 days 天的旧记录（日常由 add_memory 自动执行，此处供按钮触发）。"""
    arr = load_json(MEMORY_FILE, default=[])
    if not isinstance(arr, list):
        arr = []
    before = len(arr)
    cutoff = _cutoff_iso(days)
    arr = [r for r in arr if r.get("ts", "") >= cutoff]
    save_json(MEMORY_FILE, arr)
    return {"removed": before - len(arr), "remaining": len(arr)}


def _stats(items: List[Dict]) -> Dict:
    rep = sum(1 for r in items if r.get("article_type") == "报道类")
    com = sum(1 for r in items if r.get("article_type") == "评述类")
    sources: Dict[str, int] = {}
    for r in items:
        s = r.get("source") or "未知"
        sources[s] = sources.get(s, 0) + 1
    top_sources = sorted(sources.items(), key=lambda x: -x[1])[:5]
    return {"total": len(items), "report": rep, "comment": com,
            "top_sources": [{"source": s, "count": c} for s, c in top_sources]}
