# -*- coding: utf-8 -*-
"""
analyze_corpus.py —— 阶段B：对 summary_corpus.json 的 (原文, 摘要) 语料做全量分析。
输出两部分：
  1) 量化统计（打印到 stdout）：压缩比、归因开头模式、数字对齐率、套话词频率分布、开头模式 Top。
  2) 抽样定性（写 data/cache/corpus_samples.md）：报道类/评述类各抽代表性样本，
     每篇含「标题/来源/类型 + 摘要全文 + 原文前 900 字」，供人工提炼写作逻辑。
用法：
  cd agent_a_rebuild_v2
  python tools/analyze_corpus.py
"""
import json
import os
import re
import statistics
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(ROOT, "data", "cache", "summary_corpus.json")
OUT_MD = os.path.join(ROOT, "data", "cache", "corpus_samples.md")

NUM_RE = re.compile(r'\d+(?:\.\d+)?%?')


def load():
    d = json.load(open(CORPUS, encoding="utf-8"))
    return d["entries"]


def strip_forward(s):
    """去掉摘要开头的（转发X条）等前缀，露出真正的开头。"""
    s = s.strip()
    m = re.match(r'（[^）]*）', s)
    if m:
        s = s[m.end():].strip()
    return s


def main():
    ents = load()
    rep = [e for e in ents if e.get("article_type") == "报道类"]
    com = [e for e in ents if e.get("article_type") == "评述类"]
    print(f"=== 基本规模 ===")
    print(f"总成功条数: {len(ents)}  报道类: {len(rep)}  评述类: {len(com)}")

    # —— 压缩比（逐篇：摘要字数 / 原文字数，再取分布）——
    # 关键：必须「逐篇算比值再聚合」，不能用「平均摘要字数 / 平均原文字数」（后者混淆长短文）。
    # 剔除原文 < 100 字的异常对（多为抓取失败的空壳），避免污染比值。
    STATS = os.path.join(ROOT, "data", "cache", "corpus_stats.md")
    edges = [0.10, 0.20, 0.30, 0.40, 0.60]
    labels = ["<10%", "10–20%", "20–30%", "30–40%", "40–60%", ">60%"]

    def per_pair_ratios(g, min_orig=100):
        out = []
        for e in g:
            c = len(e.get("content", "") or "")
            s = len(e.get("summary", "") or "")
            if c >= min_orig:
                out.append(s / c)
        return out

    def histogram(vals):
        buckets = [0] * (len(edges) + 1)
        for v in vals:
            placed = False
            for i, b in enumerate(edges):
                if v < b:
                    buckets[i] += 1
                    placed = True
                    break
            if not placed:
                buckets[-1] += 1
        return buckets

    print("\n=== 压缩比（逐篇摘要/原文，再取中位数/分位；已剔除原文<100字异常对）===")
    slines = ["# 压缩比分析（逐篇比值，非「均值之比」）\n",
              f"- 总成功条数: {len(ents)}  报道类: {len(rep)}  评述类: {len(com)}\n",
              "- 方法：对每一篇单独算 `ratio = 摘要字数 / 原文字数`，再对这 838 个比值取中位数/分位；"
              "已剔除原文正文 < 100 字的异常对（多为抓取失败的空壳）。\n",
              "| 类型 | 有效篇数 | 中位数(代表压缩比) | P25 | P75 | P90 | 均值(仅参考) |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for name, g in (("报道类", rep), ("评述类", com)):
        r = per_pair_ratios(g)
        if len(r) < 4:
            continue
        q4 = statistics.quantiles(r, n=4)        # [P25, 中位, P75]
        q10 = statistics.quantiles(r, n=10)      # [P10..P90]
        med, p25, p75, p90 = q4[1], q4[0], q4[2], q10[8]
        mean = statistics.mean(r)
        print(f"{name}: 有效={len(r)}  中位数={med:.3f}({med:.1%})  "
              f"P25={p25:.3f}  P75={p75:.3f}  P90={p90:.3f}  均值={mean:.3f}")
        slines.append(f"| {name} | {len(r)} | {med:.1%} | {p25:.1%} | {p75:.1%} | {p90:.1%} | {mean:.1%} |")
        buckets = histogram(r)
        dist = "  ".join(f"{lab} {cnt}({cnt/len(r):.0%})" for lab, cnt in zip(labels, buckets))
        print(f"   分布: {dist}")
        slines.append(f"\n{name}压缩比分布（占比）：")
        slines.append("  " + "  ".join(f"{lab}={cnt/len(r):.0%}" for lab, cnt in zip(labels, buckets)))
    with open(STATS, "w", encoding="utf-8") as f:
        f.write("\n".join(slines) + "\n")
    print(f"已写出统计: {STATS}")

    # —— 归因开头模式 ——
    print("\n=== 归因开头模式 ===")
    for name, g in (("报道类", rep), ("评述类", com)):
        has_ju = sum(1 for e in g if re.search(r'据.{0,12}(报道|刊文|发表|发文|消息)', strip_forward(e["summary"])))
        print(f"{name}: 以『据XX报道/刊文』开头比例 = {has_ju/len(g):.1%}")

    # —— 开头模式 Top15 ——
    print("\n=== 摘要开头模式 Top15（已去转发前缀）===")
    opens = Counter(strip_forward(e["summary"])[:14] for e in ents)
    for s, c in opens.most_common(15):
        print(f"  {c:4d}  {s}")

    # —— 数字对齐率（防幻觉近似）：摘要里的数字能否在原文找到 ——
    print("\n=== 数字对齐率（摘要数字能在原文找到的比例，越高越忠实）===")
    align_all = []
    for e in ents:
        sn = set(NUM_RE.findall(e.get("summary", "") or ""))
        if not sn:
            continue
        cn = set(NUM_RE.findall(e.get("content", "") or ""))
        hit = sum(1 for n in sn if n in cn)
        align_all.append(hit / len(sn))
    print(f"  含数字摘要条数: {len(align_all)}  平均对齐率: {statistics.mean(align_all):.1%}  "
          f"对齐率<0.5 的条数(疑似漏源): {sum(1 for a in align_all if a < 0.5)}")

    # —— 套话/编造信号词频（辅助判断哪些是真有、哪些该禁）——
    print("\n=== 套话/宏观词在摘要中的出现条数比例 ===")
    cliche = ["高质量就业", "高质量充分就业", "青年群体就业", "科技革命", "产业变革",
              "新质生产力", "现代化产业体系", "就业优先", "弯道超车", "时代背景下",
              "新形势下", "重大战略", "伟大复兴", "百年未有之大变局"]
    for w in cliche:
        c = sum(1 for e in ents if w in (e.get("summary", "") or ""))
        if c:
            print(f"  {w}: {c} 条 ({c/len(ents):.1%})")

    # —— 抽样：报道类/评述类各间隔抽取，覆盖多来源 ——
    print("\n=== 抽样定性 -> 写入 corpus_samples.md ===")
    def sample(g, n):
        if len(g) <= n:
            return g
        step = len(g) // n
        return [g[i * step] for i in range(n)]
    picks = sample(rep, 18) + sample(com, 12)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(f"# 语料抽样（共 {len(picks)} 篇：报道类18 + 评述类12）\n\n")
        f.write("> 每篇含：标题/来源/类型 + 摘要全文 + 原文前900字。用于人工提炼『摘要↔原文』写作逻辑。\n\n")
        for i, e in enumerate(picks, 1):
            f.write(f"## [{i}] {e['title']}\n")
            f.write(f"- 来源：{e['source']} ｜ 类型：{e['article_type']}\n")
            f.write(f"- 原文链接：{e['url']}\n\n")
            f.write("**摘要：**\n")
            f.write((e.get("summary", "") or "").strip() + "\n\n")
            f.write("**原文（前900字）：**\n")
            f.write((e.get("content", "") or "")[:900].strip() + "\n\n")
            f.write("---\n\n")
    print(f"已写出: {OUT_MD}")


if __name__ == "__main__":
    main()
