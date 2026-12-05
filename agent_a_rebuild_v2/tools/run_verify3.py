"""
第三批全新样本跑批（30篇，从未用过）。--tag 区分版本，输出到 verify3_{tag}.json。
用法：
  python tools/run_verify3.py --tag base   # 改代码前
  python tools/run_verify3.py --tag fix    # 改代码后
"""
import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backend.generator import QwenClient  # noqa: E402

CACHE = BASE / "data" / "cache"
SET = CACHE / "verify3_set.json"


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
                "gold": it["gold_summary"], "content": it["content"],
                "gen": summary_of(r.get("summary", "")),
                "degraded": r.get("degraded", False),
                # 2026-12-02：原 runner 不记降级原因，导致 30/30 全降级时只能靠猜
                # （实际是百炼欠费 Arrearage）。记下来，一眼能看出是代码 bug 还是 API 问题。
                "degrade_reason": r.get("degrade_reason", ""),
                # 2026-12-03 加：偏长纠错重写的观测值（验证"重写到底能压多少字"）。
                # chars_after_retry 在未触发时是本条最终字数，便于两组直接对比。
                "length_overflow_retried": r.get("length_overflow_retried", False),
                "chars_before_retry": r.get("chars_before_retry", 0),
                "chars_after_retry": r.get("chars_after_retry", 0),
                # 2026-12-04 加：审稿前的初稿快照。
                # 为什么必须存：跨运行对比不可靠（模型有随机性，实测 A/B 两组
                # 37 条里 0 条相同、字数差中位 19 字），只有同一次运行内的
                # 「初稿 vs 改后稿」才可比。
                "gen_before_review": summary_of(r.get("gen_before_review", ""))}
    except Exception as e:
        return {"id": it["id"], "gen": "", "error": f"{type(e).__name__}: {e}"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    # 2026-12-03 新增：支持指定评测集（默认为老的 verify3_set.json）。
    # 新主集/难例集在 data/cache/eval_v4/ 下，用 C 方案建的那批。
    ap.add_argument("--set", default="verify3_set.json",
                    help="评测集文件名（相对 data/cache）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（快速验证）")
    args = ap.parse_args()
    set_path = CACHE / args.set
    items = json.loads(set_path.read_text(encoding="utf-8"))
    # 2026-12-04：跳过标了 multi_source 的条目。
    # 为什么：多源合并是编辑后期整合的，系统只会遇到单源稿；
    # 跑多源稿等于白花一次调用，且必然"漏第二条新闻"（假问题）。
    _before = len(items)
    items = [x for x in items if not x.get("multi_source")]
    if len(items) != _before:
        print(f"跳过 {_before - len(items)} 条多源合并稿")
    if args.limit:
        items = items[:args.limit]
    print(f"样本 {len(items)} 篇（并行 2，避免百炼限流）tag={args.tag} set={args.set}\n")
    out = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for n, r in enumerate(ex.map(run_one, items), 1):
            out.append(r)
            if n % 10 == 0:
                print(f"  {n}/{len(items)}")

    path = CACHE / f"verify3_{args.tag}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    err = [x["id"] for x in out if x.get("error") or x.get("degraded")]
    print(f"\n失败/降级: {err if err else '无'}")
    print(f"-> {path}")


if __name__ == "__main__":
    main()
