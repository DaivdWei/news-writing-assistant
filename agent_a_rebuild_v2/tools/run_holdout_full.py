"""
全量验收：50 篇可用样本（剔除 10 篇物理不可达标）。

同时记录：
- 清洗统计（R3 命中的篇目、保留率）
- 生成结果
- 逐篇的"具体做法是否写出"初筛（最终以人工读为准）
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backend.generator import QwenClient  # noqa: E402
from backend.clean_text import strip_noise  # noqa: E402

HOLDOUT = BASE / "data" / "cache" / "holdout_set.json"
UNUSABLE = BASE / "data" / "cache" / "holdout_unusable.json"
OUT = BASE / "data" / "cache" / "holdout_full_result.json"


def clean_summary(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r'"summary"\s*:\s*"(.*?)"\s*,\s*\n?\s*"url', raw, re.S)
    return m.group(1) if m else raw.strip()


def main():
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    unusable = json.loads(UNUSABLE.read_text(encoding="utf-8"))
    picks = [x for x in hold if x["id"] not in unusable]
    print(f"可用样本: {len(picks)} 篇\n")

    gen = QwenClient()
    results = []
    for i, it in enumerate(picks, 1):
        _, st = strip_noise(it["content"], it["title"])
        art = {"content": it["content"], "source": it["source_raw"],
               "title": it.get("crawled_title") or it["title"], "url": it["url"]}
        r = gen.generate_summary(art, style_analysis="", topic="",
                                 article_type=it["article_type"])
        got = clean_summary(r.get("summary", ""))
        results.append({
            "id": it["id"], "title": it["title"], "article_type": it["article_type"],
            "gold": it["gold_summary"], "gen": got,
            "degraded": r.get("degraded", False),
            "insufficient": r.get("insufficient", False),
            "clean_stat": st,
        })
        flag = "⚠️降级" if r.get("degraded") else ("⛔正文不足" if r.get("insufficient") else "")
        print(f"[{i}/{len(picks)}] {it['id']:9} {len(got):3}字 "
              f"清洗:标签{st['r3_label']}署名{st['r2_byline']}版面{st['r1_page']} "
              f"保留{st['kept_ratio']:.2f} {flag}")

    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    deg = [x["id"] for x in results if x["degraded"]]
    ins = [x["id"] for x in results if x["insufficient"]]
    print(f"\n降级: {deg if deg else '无'}")
    print(f"正文不足: {ins if ins else '无'}")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
