# -*- coding: utf-8 -*-
"""第二段：逐篇对照 120 条，检验「措施骨架保留/数据平铺」，找最差个例。"""
import json
import os
import re
import sys

# 以本脚本位置推导项目根，避免硬编码绝对路径（换机器即失效）
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep
sys.path.insert(0, BASE + "tools")
from audit_structure import MEASURE_WORDS, has_measure, has_number, sentences, analyze_summary

sysd = json.load(open(BASE + os.path.join("data", "cache", "verify3_v4main.json"), encoding="utf-8"))

rows = []
for e in sysd:
    g, s = e.get("gold", ""), e.get("gen", "")
    rg, rs = analyze_summary(g), analyze_summary(s)
    if not rg or not rs:
        continue
    gv = {w for w in MEASURE_WORDS if w in g}
    sv = {w for w in MEASURE_WORDS if w in s}
    # 系统里完全没有措施句 / 数字句很多：数据平铺特征
    flat = rs["n_meas_sent"] == 0 and rs["n_num_sent"] >= 3
    rows.append({
        "id": e["id"], "atype": e["article_type"],
        "g_verb": len(gv), "s_verb": len(sv),
        "keep": round(len(gv & sv) / len(gv), 2) if gv else None,
        "g_meas_sent": rg["n_meas_sent"], "s_meas_sent": rs["n_meas_sent"],
        "g_pure": rg["n_meas_sent"] - rg["n_both_sent"],
        "s_pure": rs["n_meas_sent"] - rs["n_both_sent"],
        "s_num_sent": rs["n_num_sent"], "s_sent": rs["n_sent"],
        "g_layered": rg["layered"], "s_layered": rs["layered"],
        "flat": flat,
        "g_chars": rg["chars"], "s_chars": rs["chars"],
    })

n = len(rows)
print("对照篇数:", n)
print("编辑有措施、系统一个措施词都没有:", sum(1 for r in rows if r["g_verb"] >= 1 and r["s_verb"] == 0))
print("系统 0 措施句(数据平铺):", sum(1 for r in rows if r["flat"]))
print("系统措施句数 < 编辑:", sum(1 for r in rows if r["s_meas_sent"] < r["g_meas_sent"]))
print("系统措施句数 > 编辑:", sum(1 for r in rows if r["s_meas_sent"] > r["g_meas_sent"]))
print("编辑分层 -> 系统不分层(骨架被打散):", sum(1 for r in rows if r["g_layered"] and not r["s_layered"]))
print("系统分层 而 编辑不分层:", sum(1 for r in rows if r["s_layered"] and not r["g_layered"]))
keeps = [r["keep"] for r in rows if r["keep"] is not None]
print("措施动词保留率 均值:", round(sum(keeps) / len(keeps), 3), " 中位:",
      sorted(keeps)[len(keeps) // 2])

# 最差个例：编辑措施多但系统措施少
rows.sort(key=lambda r: (r["g_verb"] - r["s_verb"], r["g_pure"] - r["s_pure"]), reverse=True)
print("\n=== 最差 8 例（编辑措施多、系统措施少）===")
for r in rows[:8]:
    print(json.dumps(r, ensure_ascii=False))

d = {e["id"]: e for e in sysd}
for r in rows[:5]:
    e = d[r["id"]]
    print("\n" + "=" * 70)
    print(e["id"], e["article_type"], "|", e["title"])
    print("[编辑]", e["gold"])
    print("[系统]", e["gen"])

json.dump(rows, open(BASE + "data/cache/_struct_pairs.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
