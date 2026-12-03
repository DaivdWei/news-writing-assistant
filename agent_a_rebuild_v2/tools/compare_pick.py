"""
纯判断实验比对：模型扮演编辑的 keep/drop 判断 vs 真实编辑摘要的实际选择。

注意口径（遵守 docs/执行方案与护栏.md）：
- 一致率只用来定位"模型和编辑在哪里看法不同"，不当作质量分数。
- 真正要看的是：模型砍掉但编辑留的点（该留没留 = 危险），模型留但编辑砍的点（冗余）。
- 不跨篇比较保留率（篇幅不同）。
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data" / "cache"


def load_editor():
    """编辑实际选择：_cov_result_p*.json 里的 hits 就是编辑摘要覆盖到的点"""
    out = {}
    for f in DATA.glob("_cov_result_p*.json"):
        for x in json.loads(f.read_text(encoding="utf-8")):
            out[x["id"]] = set(x.get("hits", []))
    return out


def load_pick():
    out = {}
    for f in DATA.glob("_pick_result_p*.json"):
        for x in json.loads(f.read_text(encoding="utf-8")):
            out[x["id"]] = set(x.get("keep", []))
    return out


def main():
    editor = load_editor()
    pick = load_pick()
    tasks = {}
    for f in DATA.glob("_judge_task_p*.json"):
        for t in json.loads(f.read_text(encoding="utf-8")):
            tasks[t["id"]] = {p["n"]: p["statement"] for p in t["points"]}

    common = sorted(set(editor) & set(pick))
    print(f"可比较篇数: {len(common)}\n")

    tot_pts = agree = 0
    both_keep = both_drop = 0
    model_keep_editor_drop = []   # 模型留、编辑砍 = 冗余
    model_drop_editor_keep = []   # 模型砍、编辑留 = 危险（该留没留）
    rows = []
    for sid in common:
        pts = set(tasks[sid])
        e, m = editor[sid] & pts, pick[sid] & pts
        a = len(e & m)
        tot_pts += len(pts)
        agree += a
        both_keep += len(e & m)
        both_drop += len((pts - e) & (pts - m))
        for n in sorted(m - e):
            model_keep_editor_drop.append((sid, n, tasks[sid][n]))
        for n in sorted(e - m):
            model_drop_editor_keep.append((sid, n, tasks[sid][n]))
        rows.append((sid, len(pts), len(e), len(m), a, round(a / len(pts) * 100, 1)))

    print("id | 总点 | 编辑留 | 模型留 | 一致 | 一致率%")
    for r in rows:
        print(f"{r[0]:5} | {r[1]:4} | {r[2]:4} | {r[3]:4} | {r[4]:4} | {r[5]:5}")
    print(f"\n总点数 {tot_pts}，一致 {agree} = {agree/tot_pts*100:.1f}%")
    print(f"双方都留 {both_keep}，双方都砍 {both_drop}")
    print(f"\n🔴 危险项（模型砍、编辑留 = 该留没留）: {len(model_drop_editor_keep)} 条")
    for sid, n, s in model_drop_editor_keep[:25]:
        print(f"  id={sid} p{n} {s[:60]}")
    print(f"\n🟡 冗余项（模型留、编辑砍）: {len(model_keep_editor_drop)} 条")
    for sid, n, s in model_keep_editor_drop[:15]:
        print(f"  id={sid} p{n} {s[:60]}")


if __name__ == "__main__":
    main()
