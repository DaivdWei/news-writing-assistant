# -*- coding: utf-8 -*-
"""验证：输出侧 _check_number_role —— 只点名"变化率/薪酬/区间/过程率"分句，
看它在 fix8 现有输出上会命中多少、会不会误伤（尤其是 v3-12 成绩单型）。
"""
import json
import re

NUM = re.compile(r'\d+(?:\.\d+)?')
RATE = re.compile(r'\d+(?:\.\d+)?\s*(?:%|％|倍|个百分点)|(?:同比|环比|增长|上涨|下降|下滑|上升|增加|减少|较去|翻)')
MONEY = re.compile(r'(?:年薪|月薪|年包|薪酬|薪资|月工资|时薪)|\d+\s*[kK]\b|元年薪')
PROC = re.compile(r'(?:简历|面试|录用|offer|周期|占比|比例|录取率|淘汰|通过率)')
RANGE = re.compile(r'\d+\s*(?:~|-|至|到)\s*\d+')
CLAUSE = re.compile(r'[^，。；！？]+[，。；！？]?')


def role(c):
    if not NUM.search(c):
        return None
    if RANGE.search(c):
        return 'range'
    if RATE.search(c):
        return 'rate'
    if MONEY.search(c):
        return 'money'
    if PROC.search(c):
        return 'proc'
    return 'abs'


S = json.load(open('data/cache/verify3_set.json', encoding='utf-8'))
G = {x['id']: x for x in json.load(open('data/cache/verify3_fix8.json', encoding='utf-8'))}

print(f"{'id':7s} {'type':5s} {'gen数':>4s}{'命中':>4s}{'剩abs':>5s} gold数  判定")
hit_total = 0
for a in S:
    gen = G.get(a['id'], {}).get('gen', '')
    hits = [c for c in CLAUSE.findall(gen) if role(c) in ('rate', 'money', 'range', 'proc')]
    absn = len(NUM.findall(''.join(c for c in CLAUSE.findall(gen) if role(c) == 'abs')))
    n = len(NUM.findall(gen))
    goldn = len(NUM.findall(a['gold_summary']))
    hit_total += len(hits)
    flag = '触发重写' if hits else '不动'
    ok = '  <<< 命中=0，零误伤' if not hits else ''
    print(f"{a['id']:7s} {a['article_type']} {n:4d}{len(hits):4d}{absn:5d} {goldn:3d}    {flag}{ok}")
print('\n总命中分句:', hit_total)
