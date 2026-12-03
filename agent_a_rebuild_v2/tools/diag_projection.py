# -*- coding: utf-8 -*-
"""投影：若删掉 报告类(rate)/日期类(date)/政策参数类(param) 分句，只留规模类(scale)，
系统输出会退到多少，和编辑差多少。同时给出材料侧(原文)同样的投影。
"""
import json
import re

NUM = re.compile(r'\d+(?:\.\d+)?')
DATE = re.compile(r'20\d\d\s*年|(?:^|[^0-9])\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?|\d{1,2}\s*月\s*\d{1,2}\s*日|\d{1,2}\s*[日号]|第[一二三四五六七八九十\d]+[届批版]')
RATE = re.compile(r'\d+(?:\.\d+)?\s*(?:%|％|倍|个百分点)|(?:同比|环比|增长|上涨|下降|下滑|上升|增加|减少|较去|翻)|(?:年薪|月薪|年包|薪酬|薪资|时薪)|\d+\s*[kK]\b|\d+\s*(?:~|-|至|到)\s*\d+')
PARAM = re.compile(r'(?:至少|不超过|不少于|以上|以下|最多|最长|最短|不低于)\s*\d|\d+\s*(?:类|项|个方面|方面|条|次|小时|年|天|个月)|每月|每年|每周')
CLAUSE = re.compile(r'[^，。；！？\n]+[，。；！？\n]?')


def kind(c):
    if not NUM.search(c):
        return None
    if RATE.search(c):
        return 'rate'
    if DATE.search(c):
        return 'date'
    if PARAM.search(c):
        return 'param'
    return 'scale'


def strip_noise(text):
    """删 rate/date/param 分句，保留其余；整段删空则回退。"""
    out = []
    for line in (text or '').split('\n'):
        kept = [m.group(0) for m in CLAUSE.finditer(line) if kind(m.group(0)) not in ('rate', 'date', 'param')]
        s = ''.join(kept).strip()
        out.append(s if s else line)
    return '\n'.join(out)


def cnt(text, k):
    return sum(1 for c in CLAUSE.findall(text or '') if kind(c) == k)


S = json.load(open('data/cache/verify3_set.json', encoding='utf-8'))
G = {x['id']: x for x in json.load(open('data/cache/verify3_fix8.json', encoding='utf-8'))}

print(f"{'id':7s} {'type':5s} {'gold scale':>10s} {'gen scale':>9s} {'过滤后 scale':>12s}  gen字数→过滤后")
for a in S:
    gen = G[a['id']].get('gen', '')
    keep = strip_noise(gen)
    print(f"{a['id']:7s} {a['article_type']} {cnt(a['gold_summary'],'scale'):10d} "
          f"{cnt(gen,'scale'):9d} {cnt(keep,'scale'):12d}  {len(gen)}→{len(keep)}")

print()
print('=== 材料侧（原文）投影 ===')
for a in S:
    c = a['content']
    keep = strip_noise(c)
    before, after = len(NUM.findall(c)), len(NUM.findall(keep))
    print(f"{a['id']:7s} 原文数字 {before:3d}→{after:3d}  字数 {len(c)}→{len(keep)}  gold_scale={cnt(a['gold_summary'],'scale')}")
