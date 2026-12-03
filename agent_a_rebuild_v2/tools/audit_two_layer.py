# -*- coding: utf-8 -*-
"""第三段：验证「抽象措施句 → 数字作证据」两层结构，并评估"强制纯措施句"的误伤风险。"""
import json
import os
import re
import statistics
import sys

# 以本脚本位置推导项目根，避免硬编码绝对路径（换机器即失效）
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep
sys.path.insert(0, BASE + "tools")
from audit_structure import MEASURE_WORDS, has_measure, has_number, sentences

corpus = json.load(open(BASE + os.path.join("data", "corpus", "corpus.json"), encoding="utf-8"))
reps = [e for e in corpus["entries"]
        if e.get("article_type") == "报道类" and e.get("has_content") and not e.get("garbled")
        and e.get("summary")]
print("报道类有效:", len(reps))

both_docs, order_stats = [], []
for e in reps:
    sents = sentences(e["summary"])
    pure = [i for i, s in enumerate(sents) if has_measure(s) and not has_number(s)]
    nums = [i for i, s in enumerate(sents) if has_number(s)]
    if pure and nums:
        both_docs.append((e, sents, pure, nums))
        # 首个纯措施句 vs 首个数字句 的位置差
        d = min(pure) - min(nums)
        order_stats.append({"id": e["id"], "delta": d, "n_sent": len(sents),
                            "pure": pure, "nums": nums, "summary": e["summary"]})

n = len(reps)
print("措施句+数字句共存:", len(both_docs), f"占比 {100*len(both_docs)/n:.1f}%")
print("其中首个措施句早于首个数字句:", sum(1 for x in order_stats if x["delta"] < 0),
      f"{100*sum(1 for x in order_stats if x['delta'] < 0)/len(order_stats):.1f}%")
print("同句(位置相同,即措施句中带数字也算有数字句):", sum(1 for x in order_stats if x["delta"] == 0))
print("数字句在前:", sum(1 for x in order_stats if x["delta"] > 0))
print("平均句数:", round(statistics.mean(x["n_sent"] for x in order_stats), 2))

# 位置归一化：首个数字句的相对位置
rel = [min(x["nums"]) / max(1, x["n_sent"] - 1) for x in order_stats if x["n_sent"] > 1]
print("首个数字句相对位置均值(0=开头,1=结尾):", round(statistics.mean(rel), 2))

# 纯数据条：0 措施句 且 >=3 数字句
flat = []
for e in reps:
    sents = sentences(e["summary"])
    if not sents:
        continue
    m = [s for s in sents if has_measure(s)]
    nm = [s for s in sents if has_number(s)]
    if not m and len(nm) >= 3:
        flat.append(e)
print("\n0措施句 且 >=3数字句:", len(flat), f"占比 {100*len(flat)/n:.1f}%")

zero_meas = [e for e in reps if not has_measure(e["summary"])]
print("0 措施词条目(任意数字数):", len(zero_meas), f"占比 {100*len(zero_meas)/n:.1f}%")

# 关键词分类：纯数据条是什么类型
CATS = {
    "统计/公报/数据发布": ["统计局", "公报", "数据", "同比", "环比", "增长", "百分点", "调查", "指数", "报告显示"],
    "招聘会/岗位规模": ["招聘会", "岗位", "企业", "进场", "达成意向", "签约"],
    "工资/薪酬/补贴金额": ["月薪", "年薪", "工资", "薪酬", "补贴", "补助", "贷款", "亿元", "万元"],
    "赛事/活动规模": ["大赛", "比赛", "活动", "参赛", "报名"],
}


def cat(e):
    t = e["summary"] + e.get("title", "")
    hits = [(k, sum(t.count(w) for w in ws)) for k, ws in CATS.items()]
    hits.sort(key=lambda x: -x[1])
    return hits[0][0] if hits[0][1] > 0 else "其他"


from collections import Counter
print("纯数据条类型分布:", Counter(cat(e) for e in flat).most_common())

json.dump({"both": [x["id"] for x in order_stats], "flat": [e["id"] for e in flat]},
          open(BASE + "data/cache/_two_layer.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

# 打印 5 例
print("\n" + "=" * 78)
print("例：措施句 + 数字句 共存（含句标注）")
step = max(1, len(both_docs) // 5)
for e, sents, pure, nums in both_docs[::step][:5]:
    print("\n--", e["id"], e.get("title", "")[:40])
    for i, s in enumerate(sents):
        tag = []
        if has_measure(s):
            tag.append("措施")
        if has_number(s):
            tag.append("数字")
        if has_measure(s) and not has_number(s):
            tag.append("→纯措施")
        print(f"  [{i}][{'/'.join(tag) or '其他'}] {s}")

print("\n" + "=" * 78)
print("例：纯数据条（0 措施句 + ≥3 数字句）")
for e in flat[:5]:
    print("\n--", e["id"], cat(e), e.get("title", "")[:40])
    print("  ", e["summary"])
