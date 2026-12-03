# -*- coding: utf-8 -*-
"""核对 backend/generator.py 的 _LEN_DIST_* 分位表口径与数值（只读，不改 backend）。

三种口径对比：
  A. 总字符数  len(s)                       —— 含标点
  B. 汉字数    len(re.sub(r'[^\u4e00-\u9fa5]','',s))  —— 闸门 _check_length_overflow 用的就是这个
  C. 有效字符  去空白后的 len                —— 参考
分档：按 len(content)（总字符数，与 generator._length_plan 里 ol 的算法一致），
      并给出按汉字数分档的对照。
"""
import json
import os
import re
import statistics as st

BASE = os.path.join(os.path.dirname(__file__), '..', 'data')
HAN = re.compile(r'[^\u4e00-\u9fa5]')

OLD_REPORT = [(400, 106, 137, 180), (600, 115, 141, 177), (800, 116, 153, 203),
              (1000, 120, 156, 203), (1400, 133, 176, 219), (2000, 141, 180, 220),
              (99999, 163, 199, 243)]
OLD_COMMENT = [(400, 185, 196, 245), (600, 167, 187, 213), (800, 180, 219, 252),
               (1000, 178, 200, 224), (1400, 187, 215, 275), (2000, 181, 202, 231),
               (99999, 183, 215, 243)]
LIMITS = [400, 600, 800, 1000, 1400, 2000, 99999]


def han(s):
    return len(HAN.sub('', s or ''))


def pct(v, q):
    v = sorted(v)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def load():
    with open(os.path.join(BASE, 'corpus', 'corpus.json'), encoding='utf-8') as f:
        d = json.load(f)
    return [x for x in d['entries']
            if x.get('has_content') and not x.get('garbled')
            and (x.get('summary') or '').strip() and (x.get('content') or '').strip()]


def bin_of(n, limits=LIMITS):
    for lim in limits:
        if n <= lim:
            return lim
    return limits[-1]


def table_stats(rows, unit, bin_key='content_total'):
    """unit: 'total' | 'han' ; bin_key: 分档依据"""
    buckets = {}
    for x in rows:
        b = bin_of(len(x['content']) if bin_key == 'content_total' else han(x['content']))
        v = len(x['summary']) if unit == 'total' else han(x['summary'])
        buckets.setdefault(b, []).append(v)
    out = {}
    for b in LIMITS:
        v = buckets.get(b, [])
        if v:
            out[b] = (len(v), pct(v, .25), pct(v, .5), pct(v, .75), pct(v, .9))
    return out


def show(name, rows, old):
    print(f'\n## {name}  n={len(rows)}')
    print(f'{"档":>6} {"n":>5} | {"旧表P25/50/75":>18} | {"总字符P25/50/75/90":>24} | {"汉字P25/50/75/90":>24}')
    for unit, idx in (('total', 2), ('han', 3)):
        pass
    a = table_stats(rows, 'total')
    b = table_stats(rows, 'han')
    for lim, o in zip(LIMITS, old):
        ra = a.get(lim)
        rb = b.get(lim)
        sa = f'{ra[1]:.0f}/{ra[2]:.0f}/{ra[3]:.0f}/{ra[4]:.0f} (n={ra[0]})' if ra else '-'
        sb = f'{rb[1]:.0f}/{rb[2]:.0f}/{rb[3]:.0f}/{rb[4]:.0f}' if rb else '-'
        print(f'{lim:>6} {ra[0] if ra else 0:>5} | {o[1]:>5}/{o[2]:>5}/{o[3]:>5} | {sa:>24} | {sb:>24}', end='')
        if ra:
            d50 = ra[2] - o[2]
            d75 = ra[3] - o[3]
            print(f'   Δ总字符 P50{d50:+.0f} P75{d75:+.0f}', end='')
        print()
    # 全库不分档
    ta = [len(x['summary']) for x in rows]
    hb = [han(x['summary']) for x in rows]
    print(f'  全库：总字符 P25/50/75/90 = {pct(ta,.25):.0f}/{pct(ta,.5):.0f}/{pct(ta,.75):.0f}/{pct(ta,.9):.0f}'
          f'   汉字 P25/50/75/90 = {pct(hb,.25):.0f}/{pct(hb,.5):.0f}/{pct(hb,.75):.0f}/{pct(hb,.9):.0f}')


def suggest(rows, old):
    """给出新表：沿用旧表分档，取「汉字口径 P25/P50/P75」四舍五入到 5"""
    res = []
    b = table_stats(rows, 'han')
    for lim, o in zip(LIMITS, old):
        r = b.get(lim)
        if not r:
            res.append(o)
            continue
        f = lambda x: int(round(x / 5.0) * 5)
        res.append((lim, f(r[1]), f(r[2]), f(r[3])))
    return res, b


def gate_check():
    with open(os.path.join(BASE, 'cache', 'verify3_v4main.json'), encoding='utf-8') as f:
        rows = json.load(f)
    print('\n## 闸门影响（hi = 该档 P75，闸门按汉字数计 len(gen)）')
    for name, old in (('报道类', OLD_REPORT), ('评述类', OLD_COMMENT)):
        sub = [x for x in rows if x['article_type'] == name]
        new, _ = suggest([x for x in load() if x['article_type'] == name], old)
        for tag, tb in (('旧表', old), ('新表', new)):
            over = 0
            his = []
            for x in sub:
                b = bin_of(len(x['content'] or ''))
                p75 = next(c for l, a, bb, c in tb if l == b)
                his.append(p75)
                if han(x['gen']) > p75:
                    over += 1
            print(f'  {name} {tag}: hi 中位 {st.median(his):.0f}  '
                  f'超 hi {over}/{len(sub)} ({over/len(sub)*100:.0f}%)  '
                  f'gen汉字中位 {st.median([han(x["gen"]) for x in sub]):.0f}')
        # 旧 vs 新 的 hi 差
        diffs = []
        for x in sub:
            b = bin_of(len(x['content'] or ''))
            h_old = next(c for l, a, bb, c in old if l == b)
            h_new = next(c for l, a, bb, c in new if l == b)
            diffs.append(h_new - h_old)
        print(f'    hi 变化（新-旧）均值 {st.mean(diffs):+.1f}  '
              f'变宽 {sum(1 for d in diffs if d>0)} / 变窄 {sum(1 for d in diffs if d<0)} / 不变 {sum(1 for d in diffs if d==0)}')


if __name__ == '__main__':
    rows = load()
    rep = [x for x in rows if x['article_type'] == '报道类']
    com = [x for x in rows if x['article_type'] == '评述类']
    print(f'语料：报道类 {len(rep)}，评述类 {len(com)}，合计 {len(rows)}')
    show('报道类', rep, OLD_REPORT)
    show('评述类', com, OLD_COMMENT)
    nr, _ = suggest(rep, OLD_REPORT)
    nc, _ = suggest(com, OLD_COMMENT)
    print('\n## 建议新表')
    print('_LEN_DIST_REPORT = [')
    for t in nr:
        print(f'    ({t[0]}, {t[1]}, {t[2]}, {t[3]}),')
    print(']')
    print('_LEN_DIST_COMMENT = [')
    for t in nc:
        print(f'    ({t[0]}, {t[1]}, {t[2]}, {t[3]}),')
    print(']')
    gate_check()
