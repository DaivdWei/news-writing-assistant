# -*- coding: utf-8 -*-
"""全量压缩比 + 信息密度采样分析。
1) 全量 838 篇：逐篇 ratio = 摘要字数/原文字数，按类型给中位数/P25/P75。
2) 信息密度采样：定义原文密度 = (数字个数 + 引述词个数) / 原文每百字，
   分密度三档，看「密度高→摘要更长/比例更高」是否成立；并抽 100 篇明细供人眼复核。
"""
import json, re, statistics, os
from collections import Counter

CORPUS = "data/cache/summary_corpus.json"
OUT = "data/cache/corpus_density.md"

d = json.load(open(CORPUS, encoding="utf-8"))
ents = d["entries"]

QUOTE_RE = re.compile(r"[据表示指出认为建议称强调介绍说明透露披露说回应谈及表示要求提出强调明确]")

def density_units(content):
    digits = sum(c.isdigit() for c in content)
    quotes = len(QUOTE_RE.findall(content))
    return digits, quotes

rows = []
for e in ents:
    c = e.get("content", "") or ""
    s = e.get("summary", "") or ""
    if len(c) < 100:
        continue
    ol, sl = len(c), len(s)
    ratio = sl / ol
    dig, q = density_units(c)
    dens = (dig + q) / (ol / 100.0)   # 每百字的信息单元数
    rows.append(dict(idx=e.get("idx"), title=e.get("title",""),
                     source=e.get("source",""), atype=e.get("article_type",""),
                     ol=ol, sl=sl, ratio=ratio, dig=dig, q=q, dens=dens))

print(f"有效篇数(原文>=100字): {len(rows)}")

# ---------- 1) 全量比例（按类型）----------
def stats(vals):
    vals = sorted(vals)
    n = len(vals)
    def pct(p):
        if n == 1: return vals[0]
        k = (n-1)*p
        f = int(k); c = min(f+1, n-1)
        return vals[f] + (vals[c]-vals[f])*(k-f)
    return statistics.median(vals), pct(.25), pct(.75), pct(.90), statistics.mean(vals)

print("\n=== 全量·逐篇压缩比（按类型）===")
for atype in ("报道类","评述类"):
    vals = [r["ratio"] for r in rows if r["atype"]==atype]
    med, p25, p75, p90, mean = stats(vals)
    print(f"{atype}: 篇数={len(vals)} 中位={med*100:.1f}%  P25={p25*100:.1f}%  P75={p75*100:.1f}%  P90={p90*100:.1f}%  均值={mean*100:.1f}%")

# ---------- 2) 信息密度三档 ----------
print("\n=== 信息密度三档（全量）===")
dens_sorted = sorted(rows, key=lambda r: r["dens"])
n = len(dens_sorted)
t1 = dens_sorted[:n//3]
t2 = dens_sorted[n//3:2*n//3]
t3 = dens_sorted[2*n//3:]
for label, bucket in (("低密度", t1), ("中密度", t2), ("高密度", t3)):
    ols = [r["ol"] for r in bucket]
    sls = [r["sl"] for r in bucket]
    rs = [r["ratio"] for r in bucket]
    ds = [r["dens"] for r in bucket]
    print(f"{label}: 篇数={len(bucket)}  密度均值={statistics.mean(ds):.2f}单元/百字  "
          f"原文中位={statistics.median(ols)}字  摘要中位={statistics.median(sls)}字  "
          f"压缩比中位={statistics.median(rs)*100:.1f}%")

# 控制原文长度后看密度效应：取原文长度中段(500-2000)的子集再分密度档
print("\n=== 控制原文长度(500-2000字)后·密度效应 ===")
mid = [r for r in rows if 500 <= r["ol"] <= 2000]
mid.sort(key=lambda r: r["dens"]); m = len(mid)
for label, bucket in (("低密度", mid[:m//3]), ("中密度", mid[m//3:2*m//3]), ("高密度", mid[2*m//3:])):
    rs = [r["ratio"] for r in bucket]
    sls = [r["sl"] for r in bucket]
    print(f"{label}: 篇数={len(bucket)}  原文中位={statistics.median([r['ol'] for r in bucket])}字  "
          f"摘要中位={statistics.median(sls)}字  压缩比中位={statistics.median(rs)*100:.1f}%")

# ---------- 3) 抽 100 篇明细 ----------
print("\n=== 抽样 100 篇明细 ===")
import random
random.seed(20260812)
sample = random.sample(rows, min(100, len(rows)))
sample.sort(key=lambda r: r["dens"], reverse=True)
md = ["# 信息密度采样明细（100 篇·原文↔摘要）\n",
      "> 密度 = (数字个数 + 引述词个数) / 原文每百字；ratio = 摘要字数/原文字数。\n",
      "| # | 类型 | 原文 | 摘要 | 比例 | 密度(单元/百字) | 标题 |",
      "|---|------|------|------|------|----------------|------|"]
for i, r in enumerate(sample, 1):
    title = (r["title"][:22] + "…") if len(r["title"])>22 else r["title"]
    md.append(f"| {i} | {r['atype'][:2]} | {r['ol']} | {r['sl']} | {r['ratio']*100:.0f}% | {r['dens']:.1f} | {title} |")
open(OUT, "w", encoding="utf-8").write("\n".join(md))
print(f"写出: {OUT}")

# 密度与比例的相关性（Spearman 近似：按密度排序后的比例趋势）
pairs = sorted(rows, key=lambda r: r["dens"])
half = len(pairs)//2
lo_r = [r["ratio"] for r in pairs[:half]]
hi_r = [r["ratio"] for r in pairs[half:]]
print(f"\n密度最低半 {statistics.median(lo_r)*100:.1f}%  vs  密度最高半 {statistics.median(hi_r)*100:.1f}%  "
      f"→ {'密度高→比例高 ✔' if statistics.median(hi_r)>statistics.median(lo_r) else '不成立'}")
