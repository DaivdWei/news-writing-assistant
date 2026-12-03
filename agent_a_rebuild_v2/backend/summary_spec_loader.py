"""
摘要生成规范加载模块

重要区分（用户明确要求）：
  - data/examples/ 里的「范文」＝ 用于学习【行文逻辑 / 语言风格】，不要照搬其版式。
  - data/format_examples/ 里的「格式样例」＝ 用于学习【报告固定格式】（括号/字体/换行）。
  - data/summary_spec/ 里的「摘要生成规范」＝ 用于规定【摘要到底怎么从原文写出来的】：
    必保留什么、必删减什么、报道类 / 评述类各自的写作结构与逻辑。

本模块把 summary_spec 目录下的规范 md（默认「摘要生成规范.md」）读成一段文本，
供 generator 以**最高优先级**注入提示词；目录/文件为空时返回空串（生成器行为不变）。

与 format_loader 的差异：
  - 这里通常是单个权威规范文件（无需对上百 docx 抽样），
    故直接读全文，仅做文件级缓存（mtime + size），内容不变不重读。
"""
import logging
import re
from pathlib import Path
from typing import Optional

from backend.config import BASE_DIR

logger = logging.getLogger(__name__)

# 摘要生成规范目录（data/summary_spec/）
SUMMARY_SPEC_DIR = BASE_DIR / "data" / "summary_spec"
# 默认主规范文件名
DEFAULT_SPEC_NAME = "摘要生成规范.md"

# 文件级缓存：仅当文件内容（mtime/size）变化时才重新读取
_CACHE: dict = {"fp": None, "spec": None}


def _default_path() -> Path:
    return SUMMARY_SPEC_DIR / DEFAULT_SPEC_NAME


def _extract_model_brief(text: str) -> str:
    """从规范全文中提取「给模型的精简版」区块。

    为什么要这个机制：规范文件是**给人看的完整知识**（含统计依据、示例说明、语料工具注释），
    实测注入后总长可达 11000+ 字、占整个提示词 77%，把真正要执行的规则挤到提示词末尾 10%——
    长提示词下模型对末尾规则的遵循率明显下降（2026-11-30 实测：加了骨架化规则后产出几乎没变）。
    故在规范里用一个标记区块承载「给模型的精简版」：只留可执行规则与少量范例，
    loader 优先注入它；没有标记区块时仍回退注入全文（向后兼容）。
    """
    m = re.search(r'<!--\s*MODEL_BRIEF:START\s*-->(.*?)<!--\s*MODEL_BRIEF:END\s*-->',
                  text, re.S)
    return m.group(1).strip() if m else ''


def load_summary_spec(path: Optional[str] = None, force_reload: bool = False) -> str:
    """读取摘要生成规范文本；无规范文件返回空串。

    带文件级缓存：仅当规范文件内容（mtime/文件大小）变化时才重新读取，
    避免每次生成都重读磁盘。用户编辑规范 md 后，下一次生成即生效（或重启后端）。

    优先注入规范中的「模型精简版」标记区块（见 _extract_model_brief）；没有则注入全文。
    """
    p = Path(path) if path else _default_path()
    if not p.exists():
        return ""

    try:
        fp = (round(p.stat().st_mtime, 3), p.stat().st_size)
    except OSError:
        return ""

    if not force_reload and _CACHE["spec"] is not None and _CACHE["fp"] == fp:
        return _CACHE["spec"]

    try:
        text = p.read_text(encoding="utf-8").strip()
    except Exception as e:  # 单文件解析失败不阻断整体，降级为无规范
        logger.warning("读取摘要生成规范失败 %s: %s", p.name, e)
        return ""

    brief = _extract_model_brief(text)
    if brief:
        logger.info("摘要生成规范：注入模型精简版 %d 字（全文 %d 字）", len(brief), len(text))
    else:
        brief = text

    _CACHE["fp"] = fp
    _CACHE["spec"] = brief
    return brief


def invalidate_cache() -> None:
    """清除缓存（如外部已知规范文件已变更时主动调用）。"""
    _CACHE["fp"] = None
    _CACHE["spec"] = None
