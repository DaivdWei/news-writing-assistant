"""
在全新测试集上跑（32 篇，从未用过），对比 v4（旧提示词）vs v7（补了"原文未提及"出口）。

用法：python tools/run_fresh.py
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backend.generator import QwenClient  # noqa: E402

CACHE = BASE / "data" / "cache"
FRESH = CACHE / "fresh_test_set.json"


def summary_of(raw):
    m = re.search(r'"summary"\s*:\s*"(.*?)"\s*,\s*\n?\s*"url', raw, re.S)
    return m.group(1) if m else raw.strip()


def run_one(it):
    art = {"content": it["content"], "source": it["source_raw"],
           "title": it["title"], "url": it["url"]}
    try:
        r = QwenClient().generate_summary(art, style_analysis="", topic="",
                                          article_type=it["article_type"])
        return {"id": it["id"], "title": it["title"], "article_type": it["article_type"],
                "gold": it["gold_summary"], "gen": summary_of(r.get("summary", "")),
                "degraded": r.get("degraded", False)}
    except Exception as e:
        return {"id": it["id"], "gen": "", "error": f"{type(e).__name__}"}


def main():
    items = json.loads(FRESH.read_text(encoding="utf-8"))
    print(f"全新样本 {len(items)} 篇（并行 6）\n")
    out = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for n, r in enumerate(ex.map(run_one, items), 1):
            out.append(r)
            if n % 8 == 0:
                print(f"  {n}/{len(items)}")

    (CACHE / "fresh_result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    err = [x["id"] for x in out if x.get("error") or x.get("degraded")]
    print(f"\n失败/降级: {err if err else '无'}")
    print(f"-> {CACHE/'fresh_result.json'}")


if __name__ == "__main__":
    main()
