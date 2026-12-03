"""
三臂对照实验（并行）：
  臂0 = v4 基线（已有的 holdout_v4.json）
  臂1 = v4 + 禁用空壳句 + 禁编造表态（当前代码）
  臂2 = 臂1 + 力度加强（再做一轮）

用严格 pairwise 判据对比，带等长随机删除基线。
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import dashscope  # noqa: E402
from backend.config import DASHSCOPE_API_KEY, QWEN_MODEL, QWEN_TEMPERATURE  # noqa: E402
from backend.generator import QwenClient  # noqa: E402

dashscope.api_key = DASHSCOPE_API_KEY
CACHE = BASE / "data" / "cache"


def summary_of(raw):
    m = re.search(r'"summary"\s*:\s*"(.*?)"\s*,\s*\n?\s*"url', raw, re.S)
    return m.group(1) if m else raw.strip()


def run_one(it):
    art = {"content": it["content"], "source": it["source_raw"],
           "title": it.get("crawled_title") or it["title"], "url": it["url"]}
    try:
        r = QwenClient().generate_summary(art, style_analysis="", topic="",
                                          article_type=it["article_type"])
        return {"id": it["id"], "gen": summary_of(r.get("summary", "")),
                "degraded": r.get("degraded", False)}
    except Exception as e:
        return {"id": it["id"], "gen": "", "error": f"{type(e).__name__}"}


def main():
    hold = json.loads((CACHE / "holdout_set.json").read_text(encoding="utf-8"))
    unusable = json.loads((CACHE / "holdout_unusable.json").read_text(encoding="utf-8"))
    picks = [x for x in hold if x["id"] not in unusable]
    print(f"跑 {len(picks)} 篇（并行 6）\n")

    out = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for n, r in enumerate(ex.map(run_one, picks), 1):
            out.append(r)
            if n % 10 == 0:
                print(f"  {n}/{len(picks)}")

    (CACHE / "holdout_v5.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    err = [x["id"] for x in out if x.get("error") or x.get("degraded")]
    print(f"\n失败/降级: {err if err else '无'}")
    print(f"-> {CACHE/'holdout_v5.json'}")


if __name__ == "__main__":
    main()
