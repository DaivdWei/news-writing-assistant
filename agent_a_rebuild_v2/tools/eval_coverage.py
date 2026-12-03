"""
覆盖评测器：判断给定摘要"讲到了"哪些信息点。

设计原则（踩坑后定，见 memory/2026-12-02）：
- ❌ 不用字符相似度/ROUGE——"单条 vs 整篇"必然失真，曾误报全 0。
- ✅ 由 LLM 语义判断：给「信息点 + 摘要」，判 yes/no。
- 评测口径（护栏1）：只查"漏没漏"，不比条数多寡；类型/片段不参与。

本脚本负责「构造判定任务」和「汇总结果」，
真正的语义判定交给 Agent 批量读（免费混元），或小样本调 qwen-max（护栏3）。

用法：
  # 1. 生成判定任务（每个 id 一个任务包）
  python tools/eval_coverage.py prepare --summary-file <摘要json> --out <任务json>
  # 2. Agent/模型判定后，汇总
  python tools/eval_coverage.py report --task <任务json> --result <结果json>
"""
import argparse
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FINAL = BASE / "data" / "cache" / "freeze_points_final.json"


def load_points(exclude=True):
    d = json.loads(FINAL.read_text(encoding="utf-8"))
    items = [it for it in d["items"] if not (exclude and it["excluded"])]
    return items


def cmd_prepare(args):
    """构造判定任务：每篇 = 摘要 + 该篇全部信息点"""
    items = load_points()
    summaries = {}
    if args.summary_file:
        s = json.loads(Path(args.summary_file).read_text(encoding="utf-8"))
        # 支持 {id: 摘要} 或 [{"id":..,"summary":..}]
        if isinstance(s, list):
            summaries = {x["id"]: x.get("summary", "") for x in s}
        else:
            summaries = {int(k): v for k, v in s.items()}

    tasks = []
    for it in items:
        sid = it["id"]
        summary = summaries.get(sid, "")
        if not summary:
            continue
        tasks.append({
            "id": sid,
            "title": it["title"],
            "article_type": it["article_type"],
            "summary": summary,
            "points": [{"n": p["n"], "statement": p["statement"]} for p in it["points"]],
        })
    out = Path(args.out)
    out.write_text(json.dumps(tasks, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"生成任务 {len(tasks)} 篇 -> {out}")
    print(f"总待判信息点 {sum(len(t['points']) for t in tasks)} 条")


def cmd_report(args):
    """汇总判定结果：覆盖率 + 漏掉的点（只查漏，不比条数）"""
    tasks = {t["id"]: t for t in json.loads(Path(args.task).read_text(encoding="utf-8"))}
    res = json.loads(Path(args.result).read_text(encoding="utf-8"))
    # 结果格式：[{"id":.., "hits":[n...], "misses":[n...]}]  或  {id: {"hits":[],"misses":[]}}
    if isinstance(res, list):
        rmap = {x["id"]: x for x in res}
    else:
        rmap = {int(k): v for k, v in res.items()}

    lines = ["# 覆盖评测报告（只查漏，不比条数）", ""]
    total_pts = total_hit = 0
    for sid, t in tasks.items():
        r = rmap.get(sid, {})
        hits = set(r.get("hits", []))
        pts = t["points"]
        total_pts += len(pts)
        total_hit += len(hits & {p["n"] for p in pts})
        miss = [p for p in pts if p["n"] not in hits]
        lines.append(f"## id={sid} {t['title'][:40]}（{t['article_type']}）")
        lines.append(f"覆盖 {len(hits)}/{len(pts)} 条")
        if miss:
            lines.append("漏掉的点：")
            for p in miss:
                lines.append(f"  - p{p['n']} {p['statement']}")
        lines.append("")
    if total_pts:
        lines.insert(2, f"总计覆盖 {total_hit}/{total_pts} = {total_hit/total_pts*100:.1f}%\n"
                        f"（比例仅作定位，判断好坏必须逐篇读漏掉的点）")
    out = Path(args.out or (BASE / "data" / "cache" / "coverage_report.md"))
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"报告 -> {out}")
    print("\n".join(lines[:6]))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    p1 = sub.add_parser("prepare")
    p1.add_argument("--summary-file", default="")
    p1.add_argument("--out", required=True)
    p2 = sub.add_parser("report")
    p2.add_argument("--task", required=True)
    p2.add_argument("--result", required=True)
    p2.add_argument("--out", default="")
    args = ap.parse_args()
    if args.cmd == "prepare":
        cmd_prepare(args)
    elif args.cmd == "report":
        cmd_report(args)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
