"""
报告「固定格式」样例加载模块

重要区分（用户明确要求）：
  - data/examples/ 里的「范文」＝ 用于学习【行文逻辑 / 语言风格】，不要照搬其版式。
  - data/format_examples/ 里的「格式样例」＝ 用于学习【报告固定格式】：
    括号（【】）放在哪里、用什么字体、在哪里换行、标题/落款怎么排，这些必须原样复用。

本模块把 format_examples 目录下的文本/文档拼成一段「固定格式说明」，
供 generator 以最高优先级注入提示词；目录为空时返回空串（生成器行为不变）。

性能与成本约束（关键）：
  - 用户可能一次性放入大量日常报告（如数百份 docx）。这些报告的「格式」是一致的，
    但逐份全量灌入提示词会：① 每次生成都重读上百个 docx（极慢）；② 拼出数十万～上百万
    字符（直接撑爆上下文 / 天价 token）。
  - 因此本模块：① 排除说明类文件（README.md）；② 在排序后的文件清单中【分层抽样】
    取最多 MAX_SAMPLE 份作为代表样例（足以让模型学会固定版式）；③ 对单份裁剪到
    PER_SAMPLE_CHARS；④ 用「目录指纹」做缓存，仅当目录内容变化时才重新读取。
"""
import logging
import re
from pathlib import Path
from typing import List, Optional, Tuple

from backend.config import FORMAT_EXAMPLES_DIR

logger = logging.getLogger(__name__)

# 采样策略（2026-12-01 定稿）：**按「条目」整条取，不按字符截断**。
#
# 背景：原策略 8 份 × 每份截 2500 字 = 13259 字，装 51 条完整/半截简报，
# 在提示词里占 13434 字（53.7%）——整个提示词最大的一笔开支。
#
# 关键认识：**模型根本不输出【标题】和 URL**（标题由前端按「来源+类别：标题」拼、
# URL 由导出层单独成行追加；format_validator 还会合并换行/剥内联链接/查多条拼合）。
# 所以本区块"教版式"的职责其实是空的，它真正起的作用是**隐式示范"一条写多长"**。
#
# 因此改为：只留少量**完整**单条（每条 150~300 字），长度示范保留、冗余去掉。
# ⚠️ 必须整条取。先前按字符截断（PER_SAMPLE_CHARS=700）会把条目切成半截，
# 模型学不到完整长度，反而导致字数失控 —— 那是"截断"的锅，不是"减条数"的锅。
# 历史实验（供参考，勿重犯）：8份×2500 / 4份×1500 / 2份×700 三档各跑 10 条，
# 字数偏离 49%/63%/58%、名字覆盖 15/12/15，**无单调趋势 → n=10 分辨不出，已回滚**。
MAX_ITEMS = 5          # 全目录最多保留几条完整样例
MAX_ITEM_CHARS = 900   # 单条安全上限（正常 150~300 字，仅防异常超长条目）
# 说明类文件不当作格式样例
EXCLUDE_NAMES = {"readme.md", "about.md"}

# 目录级缓存：仅当目录内容指纹变化时才重新读取
_CACHE: dict = {"fingerprint": None, "spec": None}


def _iter_sample_files() -> List[Path]:
    """返回要作为格式样例读取的文件清单（已排序 + 排除说明文件 + 必要时分层抽样）。"""
    if not FORMAT_EXAMPLES_DIR.exists():
        return []
    files = [
        f for f in sorted(FORMAT_EXAMPLES_DIR.iterdir())
        if f.is_file()
        and f.suffix.lower() in (".txt", ".md", ".docx", ".html")
        and f.name.lower() not in EXCLUDE_NAMES
    ]
    if not files:
        return []

    # 文件数不多时全部采用；过多时跨时间跨度均匀抽样，保证覆盖不同日期、捕捉潜在版式漂移
    # 文件层抽样上限：只为「取够 MAX_ITEMS 条」服务，取 3 份文件足够产出 5 条
    _max_files = 3
    if len(files) <= _max_files:
        return files

    step = (len(files) - 1) / (_max_files - 1)
    picked: List[Path] = []
    seen = set()
    for i in range(_max_files):
        f = files[int(round(i * step))]
        if f not in seen:
            seen.add(f)
            picked.append(f)
    return picked


def _read_file_text(f: Path) -> str:
    if f.suffix.lower() == ".docx":
        from docx import Document
        doc = Document(str(f))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        # 表格也是版式的一部分（舆情报告常用表格呈现数据），不能丢
        for tb in doc.tables:
            for row in tb.rows:
                cells = [c.text.strip() for c in row.cells]
                line = " | ".join(c for c in cells if c)
                if line.strip():
                    parts.append(line)
        return "\n".join(parts)
    return f.read_text(encoding="utf-8", errors="ignore")


def _split_items(text: str) -> List[str]:
    """把一份日报文本按「【」切成单条，返回完整条目（含其后的 URL 行）。

    为什么按【】切而不是按字符截：字符截断会把条目切成半截，模型学不到
    "一条完整摘要长什么样"——这正是 2026-12-01 精简实验失败的真正原因。
    """
    parts = re.split(r'(?=【)', text or '')
    return [p.strip() for p in parts if p.strip().startswith('【')]


def _dir_fingerprint() -> Optional[Tuple[float, int, int]]:
    """目录内容指纹：最新文件 mtime + 文件总数 + 文件总字节数。内容变化时更易命中失效，
    降低「同秒复制、数量相同但内容不同」场景下漏失效的概率。"""
    try:
        entries = [e for e in FORMAT_EXAMPLES_DIR.iterdir() if e.is_file()]
        if not entries:
            return (0.0, 0, 0)
        mtime = max(e.stat().st_mtime for e in entries)
        total_size = sum(e.stat().st_size for e in entries)
        return (round(mtime, 3), len(entries), total_size)
    except OSError:
        return None


def load_format_spec(force_reload: bool = False) -> str:
    """读取格式样例目录，采样拼接成格式说明文本；无样例返回空串。

    带目录级缓存：仅当目录内容（mtime/数量/文件总大小）变化时才重新读取，避免每次生成都重读上百个 docx。
    """
    if not FORMAT_EXAMPLES_DIR.exists():
        return ""

    fp = _dir_fingerprint()
    if not force_reload and _CACHE["spec"] is not None and _CACHE["fingerprint"] == fp:
        return _CACHE["spec"]

    files = _iter_sample_files()
    parts = []
    picked = 0
    for f in files:
        if picked >= MAX_ITEMS:
            break
        try:
            text = _read_file_text(f).strip()
        except Exception as e:  # 单份解析失败不阻断整体
            logger.warning("读取格式样例失败 %s: %s", f.name, e)
            continue
        for item in _split_items(text):
            if picked >= MAX_ITEMS:
                break
            item = item.strip()
            if not item:
                continue
            if len(item) > MAX_ITEM_CHARS:
                item = item[:MAX_ITEM_CHARS].rstrip() + '…'
            parts.append(item)
            picked += 1

    spec = ("（说明：以下为「单条报告」的固定版式样例，系统每次只生成一条；"
            "请据此复现排版，勿拼接成整期合集。）\n\n" + "\n\n".join(parts))
    _CACHE["fingerprint"] = fp
    _CACHE["spec"] = spec
    return spec


def invalidate_cache() -> None:
    """清除缓存（如外部已知目录已变更时主动调用）。"""
    _CACHE["fingerprint"] = None
    _CACHE["spec"] = None
