"""
本地 JSON 缓存存储工具
所有持久化用本地 JSON 文件（无数据库），符合工程要求。
提供：读取 / 写入 / 追加 的通用封装。
"""
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

# 写锁：防止并发写入同一文件时临时文件互相覆盖或写出损坏内容
_write_lock = threading.Lock()


def load_json(path: Path, default: Any = None) -> Any:
    """读取 JSON，文件不存在或损坏时返回 default"""
    try:
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        pass
    return default if default is not None else {}


def save_json(path: Path, data: Any) -> None:
    """
    原子写入 JSON（美观缩进）。
    先写临时文件再 os.replace，避免写一半被进程中断留下半个文件；
    配合全局写锁，降低并发写入导致内容损坏的概率。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        with _write_lock:
            os.replace(tmp, str(path))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_to_list_file(path: Path, item: Any, max_keep: int = 200) -> list:
    """
    向 JSON 列表文件追加一条记录，并保留最近 max_keep 条。
    返回更新后的完整列表。
    """
    arr = load_json(path, default=[])
    if not isinstance(arr, list):
        arr = []
    arr.append(item)
    if len(arr) > max_keep:
        arr = arr[-max_keep:]
    save_json(path, arr)
    return arr
