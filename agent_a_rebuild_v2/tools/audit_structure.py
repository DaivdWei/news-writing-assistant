# -*- coding: utf-8 -*-
"""结构量化审计：验证「编辑摘要有措施骨架，系统是数据平铺」假设。

纯正则/字符串统计，无第三方依赖，不调用任何 LLM。
指标：
  ① 含措施动词的小句占比（编辑 vs 系统，报道类/评述类分开）
  ② 措施与数字同句或紧邻的比例（数字是否挂在措施下）
  ③ 摘要是否具备层级感（≥2 个不同措施动词且分属不同句子）
输出：JSON 中间结果 + 控制台摘要。
"""
import json
import os
import re
import statistics
import sys
from collections import Counter

# 以本脚本位置推导项目根，避免硬编码绝对路径（换机器即失效）
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep
CORPUS = BASE + os.path.join("data", "corpus", "corpus.json")
SYSTEM = BASE + os.path.join("data", "cache", "verify3_v4main.json")
OUT = BASE + os.path.join("data", "cache", "_struct_audit.json")

MEASURE_WORDS = [
    "强化", "加大", "健全", "完善", "推动", "实施", "建立", "构建",
    "打造", "开展", "落实", "深化", "拓展", "优化",
]
# 更严的措施词（去掉泛化的“推动/开展/实施”，用于稳健性检验）
STRICT_WORDS = ["强化", "加大", "健全", "完善", "构建", "打造", "深化", "拓展", "优化", "落实"]

SENT_SPLIT = re.compile(r"[。！？\n]+")
CLAUSE_SPLIT = re.compile(r"[。！？；\n]+")
DIGIT = re.compile(r"\d")
NUM_UNIT = re.compile(r"\d+(?:\.\d+)?\s*(?:万|亿|个|人|家|场|次|条|项|元|%|倍|人次|万元|亿元)")


def sentences(text, clause=False):
    pat = CLAUSE_SPLIT if clause else SENT_SPLIT
    return [s.strip() for s in pat.split(text or "") if s.strip()]


def has_measure(s, words=None):
    words = words or MEASURE_WORDS
    return [w for w in words if w in s]


def has_number(s):
    return bool(NUM_UNIT.search(s)) or bool(DIGIT.search(s))


def measure_hits(text, words=None):
    words = words or MEASURE_WORDS
    return sum(text.count(w) for w in words)


def analyze_summary(text, words=None):
    sents = sentences(text)
    clauses = sentences(text, clause=True)
    if not sents:
        return None
    meas_sents = [s for s in sents if has_measure(s, words)]
    # ② 同句：措施词 + 数字（在小句层面更贴近“同句”直觉，同时给出句层面）
    both_sent = [s for s in sents if has_measure(s, words) and has_number(s)]
    both_clause = [c for c in clauses if has_measure(c, words) and has_number(c)]
    # ② 紧邻：措施句 -> 下一句是数字句（且自身无措施词）
    adj = 0
    for i, s in enumerate(sents[:-1]):
        if has_measure(s, words) and not has_number(s):
            nxt = sents[i + 1]
            if has_number(nxt) and not has_measure(nxt, words):
                adj += 1
    # ③ 层级感：≥2 个不同措施动词，且分属 ≥2 个不同句子
    verb_sent = {}
    for i, s in enumerate(sents):
        for w in (words or MEASURE_WORDS):
            if w in s:
                verb_sent.setdefault(w, set()).add(i)
    distinct = len(verb_sent)
    spread = len({i for v in verb_sent.values() for i in v})
    layered = distinct >= 2 and spread >= 2
    return {
        "n_sent": len(sents),
        "n_clause": len(clauses),
        "n_meas_sent": len(meas_sents),
        "n_both_sent": len(both_sent),
        "n_both_clause": len(both_clause),
        "n_adj": adj,
        "n_num_sent": sum(1 for s in sents if has_number(s)),
        "distinct_verbs": distinct,
        "layered": layered,
        "measure_freq": measure_hits(text, words),
        "chars": len(text),
        "both_examples": both_sent[:3],
    }


def aggregate(rows):
    tot_sent = sum(r["n_sent"] for r in rows)
    tot_clause = sum(r["n_clause"] for r in rows)
    tot_meas = sum(r["n_meas_sent"] for r in rows)
    tot_both_s = sum(r["n_both_sent"] for r in rows)
    tot_both_c = sum(r["n_both_clause"] for r in rows)
    tot_adj = sum(r["n_adj"] for r in rows)
    tot_num = sum(r["n_num_sent"] for r in rows)
    n = len(rows) or 1
    chars = sum(r["chars"] for r in rows) or 1
    freq = sum(r["measure_freq"] for r in rows)
    # 措施句中“挂数字”的比例：同句 / (同句 + 纯措施句)
    pure_meas = tot_meas - tot_both_s
    return {
        "docs": len(rows),
        "sent_total": tot_sent,
        "sent_per_doc": round(tot_sent / n, 2),
        "chars_per_doc": round(chars / n, 1),
        "meas_sent_rate": round(100 * tot_meas / tot_sent, 1) if tot_sent else 0,
        "meas_freq_per100": round(100 * freq / chars, 2),
        "num_sent_rate": round(100 * tot_num / tot_sent, 1) if tot_sent else 0,
        # ② 前提：每个提到措施的小句，是否同时挂数字
        "both_clause_rate": round(100 * tot_both_c / tot_clause, 1) if tot_clause else 0,
        "both_sent_rate": round(100 * tot_both_s / tot_sent, 1) if tot_sent else 0,
        "data_attached_rate": round(100 * tot_both_s / tot_meas, 1) if tot_meas else 0,
        "pure_measure_rate": round(100 * pure_meas / tot_meas, 1) if tot_meas else 0,
        "adj_rate": round(100 * tot_adj / n, 1),
        "layered_rate": round(100 * sum(1 for r in rows if r["layered"]) / n, 1),
        "avg_distinct_verbs": round(sum(r["distinct_verbs"] for r in rows) / n, 2),
    }


def main():
    corpus = json.load(open(CORPUS, encoding="utf-8"))
    entries = [e for e in corpus["entries"]
               if e.get("has_content") and not e.get("garbled") and e.get("summary")]
    print("有效语料条目:", len(entries), " 报道类:", sum(1 for e in entries if e.get("article_type") == "报道类"),
          " 评述类:", sum(1 for e in entries if e.get("article_type") == "评述类"))

    buckets = {}
    for tag, words in (("base", MEASURE_WORDS), ("strict", STRICT_WORDS)):
        for atype in ("报道类", "评述类"):
            rows = []
            for e in entries:
                if e.get("article_type") != atype:
                    continue
                r = analyze_summary(e["summary"], words)
                if r:
                    rows.append(r)
            buckets[f"编辑|{atype}|{tag}"] = aggregate(rows)

    sysd = json.load(open(SYSTEM, encoding="utf-8"))
    for tag, words in (("base", MEASURE_WORDS), ("strict", STRICT_WORDS)):
        for atype in ("报道类", "评述类"):
            rows = []
            for e in sysd:
                if e.get("article_type") != atype:
                    continue
                r = analyze_summary(e.get("gen", ""), words)
                if r:
                    rows.append(r)
            buckets[f"系统|{atype}|{tag}"] = aggregate(rows)
    # 系统侧同时统计 gold（同一批 120 条的编辑基准，做同集对照）
    for tag, words in (("base", MEASURE_WORDS), ("strict", STRICT_WORDS)):
        for atype in ("报道类", "评述类"):
            rows = []
            for e in sysd:
                if e.get("article_type") != atype:
                    continue
                r = analyze_summary(e.get("gold", ""), words)
                if r:
                    rows.append(r)
            buckets[f"同集编辑|{atype}|{tag}"] = aggregate(rows)

    print("\n=== 指标对比（base 词表）===")
    hdr = f"{'组':<22}{'句/篇':>7}{'字/篇':>7}{'措施句%':>9}{'措施词/百字':>11}{'同句挂数据%':>12}{'纯措施句%':>10}{'紧邻%':>7}{'分层%':>7}{'动词数':>7}"
    print(hdr)
    for k, v in buckets.items():
        if not k.endswith("base"):
            continue
        print(f"{k:<22}{v['sent_per_doc']:>7}{v['chars_per_doc']:>7}{v['meas_sent_rate']:>9}"
              f"{v['meas_freq_per100']:>11}{v['data_attached_rate']:>12}{v['pure_measure_rate']:>10}"
              f"{v['adj_rate']:>7}{v['layered_rate']:>7}{v['avg_distinct_verbs']:>7}")
    print("\n=== 指标对比（strict 词表）===")
    print(hdr)
    for k, v in buckets.items():
        if not k.endswith("strict"):
            continue
        print(f"{k:<22}{v['sent_per_doc']:>7}{v['chars_per_doc']:>7}{v['meas_sent_rate']:>9}"
              f"{v['meas_freq_per100']:>11}{v['data_attached_rate']:>12}{v['pure_measure_rate']:>10}"
              f"{v['adj_rate']:>7}{v['layered_rate']:>7}{v['avg_distinct_verbs']:>7}")

    json.dump(buckets, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n中间结果 ->", OUT)


if __name__ == "__main__":
    main()
