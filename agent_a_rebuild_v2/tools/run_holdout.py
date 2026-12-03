"""
用无回声验收集（12月1/2日真实简报）跑系统，看真实水平。

关键：这批数据不在 few-shot 语料库里（URL 零重叠），所以生成绝不会检索到标准答案。
每篇都记录字面相似度，>0.9 仍要人工确认是否异常（理论上不可能出现）。

用法：python tools/run_holdout.py [--n 8]
"""
import argparse
import difflib
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backend.generator import QwenClient  # noqa: E402

HOLDOUT = BASE / "data" / "cache" / "holdout_set.json"
OUT = BASE / "data" / "cache" / "holdout_result.json"


def clean_summary(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r'"summary"\s*:\s*"(.*?)"\s*,\s*\n?\s*"url', raw, re.S)
    return m.group(1) if m else raw.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    args = ap.parse_args()

    hold = [x for x in json.loads(HOLDOUT.read_text(encoding="utf-8")) if x["fetch_ok"]]
    # 报道/评述各取一半
    rep = [x for x in hold if x["article_type"] == "报道类"][: args.n // 2]
    com = [x for x in hold if x["article_type"] == "评述类"][: args.n - len(rep)]
    picks = rep + com

    gen = QwenClient()
    results = []
    for i, it in enumerate(picks, 1):
        art = {"content": it["content"], "source": it["source_raw"],
               "title": it.get("crawled_title") or it["title"], "url": it["url"]}
        r = gen.generate_summary(art, style_analysis="", topic="",
                                 article_type=it["article_type"])
        got = clean_summary(r.get("summary", ""))
        sim = difflib.SequenceMatcher(None, it["gold_summary"], got).ratio()
        results.append({**{k: it[k] for k in ("id", "date", "no", "title", "url",
                                              "source_raw", "article_type", "gold_summary")},
                        "generated": got, "degraded": r.get("degraded", False),
                        "degrade_reason": r.get("degrade_reason", ""),
                        "literal_sim": round(sim, 3)})
        print(f"[{i}/{len(picks)}] {it['id']} {it['article_type']} "
              f"gold={len(it['gold_summary'])}字 gen={len(got)}字 sim={sim:.2f}"
              f"{' ⚠️降级' if r.get('degraded') else ''}")

    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    deg = [x["id"] for x in results if x["degraded"]]
    print(f"\n降级: {deg if deg else '无'} -> {OUT}")


if __name__ == "__main__":
    main()
