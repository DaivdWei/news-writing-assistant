# -*- coding: utf-8 -*-
"""统计：编辑标准摘要 vs 系统输出，各自保留的数字属于哪一类。
用于判断"按数字类型过滤"是否可行、会不会误伤。
"""
import json
import re

NUM = re.compile(r'\d+(?:\.\d+)?')

RATE = re.compile(r'\d+(?:\.\d+)?\s*(?:%|％|倍|个百分点)|(?:同比|环比|增长|上涨|下降|下滑|上升|增加|减少|较去|翻)')
MONEY = re.compile(r'(?:年薪|月薪|年包|薪酬|薪资|月工资|时薪|元/月)|\d+\s*[kK]\b')
PROC = re.compile(r'(?:简历|面试|录用|offer|周期|占比|比例|录取率|淘汰)')
RANGE = re.compile(r'\d+\s*(?:~|-|至|到)\s*\d+')


def classify(clause):
    if RANGE.search(clause):
        return 'range'
    if RATE.search(clause):
        return 'rate'
    if MONEY.search(clause):
        return 'money'
    if PROC.search(clause):
        return 'proc'
    return 'abs'


def clauses(text):
    return [c for c in re.split(r'(?<=[，。；！？、])', text or '') if NUM.search(c)]


def stat(texts, label):
    tot = {}
    detail = []
    for aid, t in texts:
        cs = clauses(t)
        kinds = [classify(c) for c in cs]
        for k in kinds:
            tot[k] = tot.get(k, 0) + 1
        if 'v3-10' in aid or 'v3-12' in aid:
            detail.append((aid, len(NUM.findall(t)), kinds))
    n = sum(tot.values()) or 1
    print(f"[{label}] 含数字分句 {n} 个 → " + "  ".join(
        f"{k}={v}({v*100//n}%)" for k, v in sorted(tot.items(), key=lambda x: -x[1])))
    for aid, c, kinds in detail:
        print(f"    {aid}: 数字 {c} 个, 分句类型 {kinds}")


S = json.load(open('data/cache/verify3_set.json', encoding='utf-8'))
G = json.load(open('data/cache/verify3_fix8.json', encoding='utf-8'))
gmap = {x['id']: x for x in G}

stat([(x['id'], x['gold_summary']) for x in S], '编辑标准摘要 30篇')
stat([(x['id'], gmap.get(x['id'], {}).get('gen', '')) for x in S], '系统输出 30篇')

print()
print('=== 逐篇：编辑数字数 vs 系统数字数 vs (编辑绝对值数/系统绝对值数) ===')
for x in S:
    gs, gn = x['gold_summary'], gmap.get(x['id'], {}).get('gen', '')
    gk = [classify(c) for c in clauses(gs)]
    nk = [classify(c) for c in clauses(gn)]
    print(f"{x['id']:7s} {x['article_type']} gold={len(NUM.findall(gs)):2d}(abs{gk.count('abs'):2d}) "
          f"gen={len(NUM.findall(gn)):2d}(abs{nk.count('abs'):2d} rate{nk.count('rate'):2d} "
          f"money{nk.count('money'):2d} proc{nk.count('proc'):2d} range{nk.count('range'):2d})")
