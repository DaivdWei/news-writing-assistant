# -*- coding: utf-8 -*-
"""细分：把数字分成 4 类，看系统多写的是哪一类。
1 date   时间点（2026年、7月、12月、7月至12月、2023年秋）
2 param  政策参数/门槛（每月35小时、最长3年、不足5年、11类、至少1次、3次）
3 rate   比较/比率/薪酬/区间
4 scale  规模/总量（4533个岗位、32名学生、1180家、5亿元）
编辑只写 scale。
"""
import json
import re

NUM = re.compile(r'\d+(?:\.\d+)?')
DATE = re.compile(r'20\d\d\s*年|(?:^|[^0-9])\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?|\d{1,2}\s*月\s*\d{1,2}\s*日|\d{1,2}\s*[日号]|第[一二三四五六七八九十\d]+[届批版]|\d{4}\.\d{1,2}')
RATE = re.compile(r'\d+(?:\.\d+)?\s*(?:%|％|倍|个百分点)|(?:同比|环比|增长|上涨|下降|下滑|上升|增加|减少|较去|翻)|(?:年薪|月薪|年包|薪酬|薪资|时薪)|\d+\s*[kK]\b|\d+\s*(?:~|-|至|到)\s*\d+')
PARAM = re.compile(r'(?:至少|不超过|不少于|以上|以下|最多|最长|最短|不低于|不少于)\s*\d|\d+\s*(?:类|项|个方面|方面|条|次|小时|年|天|个月)|每月|每年|每周|每\d')
SCALE = re.compile(r'\d+(?:\.\d+)?\s*(?:万|亿|千人|人|名|家|所|套|台|支|个(?=[^类项方面])|元|吨|平方米|亩|万人|亿元|万元|个岗位|个岗位)')

CLAUSE = re.compile(r'[^，。；！？]+[，。；！？]?')


def ntype(clause):
    if not NUM.search(clause):
        return None
    if RATE.search(clause):
        return 'rate'
    if DATE.search(clause):
        return 'date'
    if PARAM.search(clause):
        return 'param'
    return 'scale'


def counts(text):
    d = {}
    for c in CLAUSE.findall(text or ''):
        t = ntype(c)
        if t:
            d[t] = d.get(t, 0) + 1
    return d


S = json.load(open('data/cache/verify3_set.json', encoding='utf-8'))
G = {x['id']: x for x in json.load(open('data/cache/verify3_fix8.json', encoding='utf-8'))}

agg_g, agg_n = {}, {}
print(f"{'id':7s} {'type':5s} {'gold(date/param/rate/scale)':32s} gen(date/param/rate/scale)")
for a in S:
    cg, cn = counts(a['gold_summary']), counts(G[a['id']].get('gen', ''))
    for k, v in cg.items():
        agg_g[k] = agg_g.get(k, 0) + v
    for k, v in cn.items():
        agg_n[k] = agg_n.get(k, 0) + v
    f = lambda d: '/'.join(str(d.get(k, 0)) for k in ('date', 'param', 'rate', 'scale'))
    print(f"{a['id']:7s} {a['article_type']} {f(cg):32s} {f(cn)}")

print('\n30篇合计   编辑:', agg_g)
print('30篇合计   系统:', agg_n)
print('\n编辑 scale 中位:', sorted([counts(a['gold_summary']).get('scale', 0) for a in S])[15])
print('系统 scale 中位:', sorted([counts(G[a['id']].get('gen', '')).get('scale', 0) for a in S])[15])
rep = [a for a in S if a['article_type'] == '报道类']
print('报道类 编辑 scale 中位:', sorted([counts(a['gold_summary']).get('scale', 0) for a in rep])[9])
print('报道类 系统 scale 中位:', sorted([counts(G[a['id']].get('gen', '')).get('scale', 0) for a in rep])[9])
