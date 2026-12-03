"""
阶段4 验证：重心判定条款落地后的多篇效果（走真实 generate_summary 路径）

要点：
- 必须调 gen.generate_summary 而不是手工拼 prompt —— 否则测不到 map-reduce 真实路径。
- 记录 degraded，非零则该篇结论作废（元规则五）。
- 输出落盘供人工读，不自动判好坏（元规则一）。
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backend.generator import QwenClient  # noqa: E402

# 760（原病案）+ 3060/3010（原本逐字对齐，验证无副作用）+ 1185/3160（原有偏离）
IDS = [760, 3060, 3010, 1185, 3160]


def main():
    corpus = json.loads((BASE / "data" / "corpus" / "corpus.json").read_text(encoding="utf-8"))
    cmap = {x["id"]: x for x in corpus["entries"]}
    gen = QwenClient()

    results = []
    for aid in IDS:
        x = cmap[aid]
        art = {
            "content": x["content"],
            "source": x.get("source", ""),
            "title": x.get("title", ""),
            "url": x.get("url", ""),
        }
        r = gen.generate_summary(
            art, style_analysis="", topic="",
            article_type=x.get("article_type", "报道类"),
        )
        results.append({
            "id": aid,
            "title": x.get("title", ""),
            "article_type": x.get("article_type", ""),
            "editor_summary": x.get("summary", ""),
            "generated": r.get("summary", ""),
            "degraded": r.get("degraded", False),
            "degrade_reason": r.get("degrade_reason", ""),
        })
        flag = "⚠️降级" if r.get("degraded") else "ok"
        print(f"{aid} {flag} 生成 {len(r.get('summary',''))}字")

    out = BASE / "data" / "cache" / "exp_gravity_fix.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n落盘 -> {out}")
    deg = [r["id"] for r in results if r["degraded"]]
    print("降级篇目:", deg if deg else "无")


if __name__ == "__main__":
    main()
