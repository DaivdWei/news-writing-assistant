# -*- coding: utf-8 -*-
"""探测"标题分号串两条新闻"条目的漏写情况。只读数据，不改产品代码。"""
import json, re, sys

SET = r"data/cache/verify3_set.json"
FIX = r"data/cache/verify3_fix5.json"

SRC_PAT = re.compile(r"据([^，。；：]{2,30}?)(报道|刊文|消息|披露|介绍|显示|统计|通报|了解|获悉|介绍称)")


def srcs(t):
    return [m.group(0) for m in SRC_PAT.finditer(t or "")]


def main():
    s = {x["id"]: x for x in json.load(open(SET, encoding="utf-8"))}
    g = {x["id"]: x for x in json.load(open(FIX, encoding="utf-8"))}
    rows = []
    for k in s:
        it, gg = s[k], g.get(k, {})
        gen = gg.get("gen", "") or ""
        gold = it.get("gold_summary", "") or ""
        t = it.get("title", "")
        semi = t.count("；") + t.count(";")
        gs, ys = srcs(gen), srcs(gold)
        rows.append(dict(
            id=k, semi=semi,
            gen_src=len(gs), gold_src=len(ys),
            gen_len=len(gen), gold_len=len(gold),
            content_src=len(srcs(it.get("content", ""))),
            degraded=gg.get("degraded"),
            title=t[:55],
            gs=gs, ys=ys,
            src_raw=it.get("source_raw", ""),
        ))
    print(f"{'id':7}{'semi':5}{'gs':4}{'gold':5}{'cSrc':5}{'len':6}{'deg':5} title")
    for r in rows:
        print(f"{r['id']:7}{r['semi']:<5}{r['gen_src']:<4}{r['gold_src']:<5}"
              f"{r['content_src']:<5}{r['gen_len']:<6}{str(r['degraded']):<5} {r['title']}")

    print("\n\n=== 标题含分号的条目详情 ===")
    for r in rows:
        if r["semi"]:
            print(f"\n--- {r['id']} semi={r['semi']} gen_src={r['gen_src']} gold_src={r['gold_src']}")
            print("title:", r["title"])
            print("source_raw:", r["src_raw"])
            print("GEN srcs:", r["gs"])
            print("GOLD srcs:", r["ys"])
            print("GEN:", (g[r["id"]].get("gen") or "")[:600])
            print("GOLD:", (s[r["id"]].get("gold_summary") or "")[:600])

    print("\n\n=== 判据测试 ===")
    a = [r["id"] for r in rows if r["semi"] >= 1 and r["gen_src"] < r["semi"] + 1]
    c = [r["id"] for r in rows if r["gen_src"] < 2 and r["content_src"] >= 2]
    print("A (title半角/全角semicolon 且 gen_src < semi+1):", a)
    print("C (gen_src<2 且 content 有>=2 个来源短语):", c)
    # B: source_raw 是否含多个来源
    multi = [(r["id"], r["src_raw"]) for r in rows if r["src_raw"].count("；") or r["src_raw"].count("、") > 0 or r["src_raw"].count("|") or r["src_raw"].count(";")]
    print("B 候选 (source_raw 多源迹象):", multi)
    # gold mismatch: gen_src != gold_src
    mm = [(r["id"], r["gen_src"], r["gold_src"]) for r in rows if r["gen_src"] < r["gold_src"]]
    print("gen_src < gold_src 的条目:", mm)


if __name__ == "__main__":
    main()
