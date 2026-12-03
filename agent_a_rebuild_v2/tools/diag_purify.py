# -*- coding: utf-8 -*-
"""原型验证：_purify_numbers —— 材料侧按"数字角色"删分句，不设个数上限。
目标：看过滤后材料还剩多少数字、掉多少字、会不会把段落掏空。
"""
import json
import re

NUM = re.compile(r'\d+(?:\.\d+)?')
RATE = re.compile(r'\d+(?:\.\d+)?\s*(?:%|％|倍|个百分点)|(?:同比|环比|增长|上涨|下降|下滑|上升|增加|减少|较去|翻)')
MONEY = re.compile(r'(?:年薪|月薪|年包|薪酬|薪资|月工资|时薪)|\d+\s*[kK]\b|元年薪')
PROC = re.compile(r'(?:简历|面试|录用|offer|周期|占比|比例|录取率|淘汰|通过率)')
RANGE = re.compile(r'\d+\s*(?:~|-|至|到)\s*\d+')

CLAUSE = re.compile(r'[^，。；！？\n]+[，。；！？\n]?')


def _is_noise(clause):
    if not NUM.search(clause):
        return False
    return bool(RANGE.search(clause) or RATE.search(clause)
                or MONEY.search(clause) or PROC.search(clause))


def purify(text, drop_abs=False):
    out, dropped = [], 0
    for line in (text or '').split('\n'):
        kept = []
        for m in CLAUSE.finditer(line):
            c = m.group(0)
            if _is_noise(c):
                dropped += 1
                continue
            kept.append(c)
        s = ''.join(kept)
        # 整行被删空 → 回退原文，避免掏空
        out.append(s if s.strip() else line)
    return '\n'.join(out), dropped


S = json.load(open('data/cache/verify3_set.json', encoding='utf-8'))
G = {x['id']: x for x in json.load(open('data/cache/verify3_fix8.json', encoding='utf-8'))}

print(f"{'id':7s} {'type':5s} {'数字前':>5s}{'→后':>4s} {'字数前':>6s}{'→后':>6s} {'删分句':>4s}  gold_digits")
tot_b = tot_a = 0
for a in S:
    c = a['content']
    p, d = purify(c)
    nb, na = len(NUM.findall(c)), len(NUM.findall(p))
    tot_b += nb
    tot_a += na
    print(f"{a['id']:7s} {a['article_type']} {nb:5d}→{na:4d} {len(c):6d}→{len(p):6d} {d:4d}   gold={len(NUM.findall(a['gold_summary']))}")
print(f"\n合计 数字 {tot_b} → {tot_a}  (保留 {tot_a*100//max(tot_b,1)}%)")
