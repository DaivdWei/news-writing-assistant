# -*- coding: utf-8 -*-
"""诊断：长文走 map-reduce 时，_map_extract_points 的要点池保留了多少数字？
实测 v3-10（原文3973字/74个数字，编辑只写2个）。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 载入 .env
_envf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env')
if os.path.exists(_envf):
    for line in open(_envf, encoding='utf-8'):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

from backend.generator import QwenClient

NUM = re.compile(r'\d+(?:\.\d+)?')
raw_alpha = re.compile(r'\d+(?:\.\d+)?\s*(?:%|％|万|亿|千|百|个|人|家|所|元|倍|个百分点|万人|亿元|万元)')

setp = json.load(open('data/cache/verify3_set.json', encoding='utf-8'))
gold = {x['id']: x for x in setp}

client = QwenClient()

for aid in ('v3-10', 'v3-12'):
    art = gold[aid]
    content = art['content']
    print('=' * 70)
    print(f"{aid}  原文{len(content)}字  数字{len(NUM.findall(content))}个  "
          f"编辑摘要{len(art['gold_summary'])}字/数字{len(NUM.findall(art['gold_summary']))}个")
    if len(content) <= 1200:
        print("  → 短文，不走 map-reduce，直接从原文写")
        continue
    chunks = QwenClient._split_into_chunks(content, max_chars=1200, overlap=150)
    print(f"  → 切 {len(chunks)} 块，走 map-reduce")
    pool = []
    for i, ch in enumerate(chunks):
        print(f"    块{i+1}: {len(ch)}字 数字{len(NUM.findall(ch))}个")
    # 只跑前 2 块，够看模式
    for i, ch in enumerate(chunks[:2]):
        p = client._map_extract_points(ch, None)
        if not p.strip():
            p = ch
        pool.append(p)
        print(f"  --- 块{i+1} 原文数字{len(NUM.findall(ch))} → 要点数字{len(NUM.findall(p))}")
        print('  要点:\n' + '\n'.join('    ' + l for l in p.strip().split('\n')[:8]))
    joined = '\n'.join(pool)
    print(f"  [合计 前2块] 原文数字{sum(len(NUM.findall(c)) for c in chunks[:2])} → 要点数字{len(NUM.findall(joined))}")
