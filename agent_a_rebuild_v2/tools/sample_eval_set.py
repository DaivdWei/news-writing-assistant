# -*- coding: utf-8 -*-
"""
sample_eval_set.py —— 信息点评测集抽样（42 篇）

设计要点（经抽样方案审查后收敛）：
- 调参 12 / 冻结 30，两池互斥，冻结池抽完即封存
- 分层：报道 24（数字密度 × 并列措施）/ 评述 18（仅并列措施）
- 判断句位置只作记录字段，不做均衡配额（评述每格仅 2~3 篇，撑不起分层）
- 数字密度对评述不适用：评述类摘要非年份数字组 >=6 仅 14 条，硬凑会抽到脏样本
- 排除：5 篇试点、旧评测 47 个 URL、抓取残缺
- 候选排序用 hash(url)，固定种子；全程可复现，可留痕

【只读】：不修改 corpus.json，结果写入 data/cache/eval_sample_42.json / .md
用法：python tools/sample_eval_set.py
"""
import json
import os
import re
import hashlib
from collections import defaultdict, Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(ROOT, 'data', 'corpus', 'corpus.json')
RUNS_DIR = os.path.join(ROOT, 'tests', 'runs')
OUT_JSON = os.path.join(ROOT, 'data', 'cache', 'eval_sample_42.json')
OUT_MD = os.path.join(ROOT, 'data', 'cache', 'eval_sample_42.md')

PILOT_IDS = {7, 676, 995, 1, 1773}
TUNE_N, FROZEN_N = 12, 30
R_N, C_N = 24, 18

# 非年份数字（剔除 19xx/20xx 年份）
NUM_RE = re.compile(r'(?<!\d)(?:19|20)\d{2}(?!\d)|\d+(?:\.\d+)?%?')
PARALLEL_RE = re.compile(r'(开展|建立|完善|推进|实施|推动|强化|健全)[^，。；]{2,20}[、,，]')
JUDGE_RE = re.compile(r'关键|根本|实质|核心|在于|本质|不是|而是|必须|应当|需要|意味着|表明|说明|印证|折射')


def n_digit_groups(t):
    nums = [m.group() for m in NUM_RE.finditer(t or '')
            if not re.fullmatch(r'(?:19|20)\d{2}', m.group())]
    return len(set(nums))


def n_parallel(t):
    return len(PARALLEL_RE.findall(t or ''))


def judge_pos(t):
    """判断词密度最高的 1/3：前 / 中 / 后。仅作记录，不参与配额。"""
    t = t or ''
    n = len(t) // 3
    if n < 10:
        return '未知'
    parts = [t[:n], t[n:2 * n], t[2 * n:]]
    dens = [len(JUDGE_RE.findall(p)) / max(1, len(p)) for p in parts]
    return ['前', '中', '后'][max(range(3), key=lambda i: dens[i])]


def url_hash(u):
    return hashlib.sha256((u or '').encode('utf-8')).hexdigest()


def old_eval_urls():
    urls = set()
    if not os.path.isdir(RUNS_DIR):
        return urls
    for name in os.listdir(RUNS_DIR):
        if not name.endswith('.json'):
            continue
        d = json.load(open(os.path.join(RUNS_DIR, name), encoding='utf-8'))
        items = d.get('items', d) if isinstance(d, dict) else d
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            u = it.get('url') or ''
            if not u and isinstance(it.get('input'), dict):
                u = it['input'].get('url') or ''
            if u:
                urls.add(u)
    return urls


def main():
    d = json.load(open(CORPUS, encoding='utf-8'))
    excluded_urls = old_eval_urls()

    all_entries = d['entries']
    stats = Counter()
    pool = []
    for e in all_entries:
        stats['语料总数'] += 1
        if not e.get('has_content') or not (e.get('content') or '').strip():
            stats['排除_无原文'] += 1
            continue
        cont, summ = e['content'], (e.get('summary') or '').strip()
        if len(cont) < 500:
            stats['排除_原文过短'] += 1
            continue
        if len(summ) < 50:
            stats['排除_摘要过短'] += 1
            continue
        if e['id'] in PILOT_IDS:
            stats['排除_5篇试点'] += 1
            continue
        u = (e.get('url') or '').strip()
        if u in excluded_urls:
            stats['排除_旧评测URL'] += 1
            continue
        pool.append(e)

    print('=== 候选池过滤 ===')
    for k, v in stats.items():
        print(f'  {k}: {v}')
    print(f'  可用候选: {len(pool)}')
    print(f'    报道 {sum(1 for e in pool if e["article_type"] == "报道类")} / '
          f'评述 {sum(1 for e in pool if e["article_type"] == "评述类")}')

    # 特征计算 + 哈希排序（固定种子语义：不依赖 Python hash 随机化）
    for e in pool:
        e['_h'] = url_hash(e.get('url'))
        e['_dg'] = n_digit_groups(e.get('summary'))
        e['_pl'] = n_parallel(e.get('content'))
        e['_jp'] = judge_pos(e.get('content'))
        e['_t'] = (e.get('article_type') == '报道类')

    def dgrade(e):
        return '高' if e['_dg'] >= 6 else ('中' if e['_dg'] >= 3 else '低')

    def pgrade(e):
        return '多' if e['_pl'] >= 2 else '少'

    def take(cands, k, used):
        out = []
        for e in sorted(cands, key=lambda x: x['_h']):
            if e['id'] in used:
                continue
            out.append(e)
            if len(out) == k:
                break
        return out

    # 分层配额
    r_pool = [e for e in pool if e['_t']]
    c_pool = [e for e in pool if not e['_t']]

    # 报道：数字档 × 并列档，按候选存量比例分 24（保证每格至少 1）
    r_cells = defaultdict(list)
    for e in r_pool:
        r_cells[(dgrade(e), pgrade(e))].append(e)
    keys = sorted(r_cells)
    r_quota = {}
    for k in keys:
        r_quota[k] = max(1, round(R_N * len(r_cells[k]) / len(r_pool)))
    while sum(r_quota.values()) != R_N:
        diff = R_N - sum(r_quota.values())
        k = max(keys, key=lambda x: len(r_cells[x]))
        r_quota[k] = max(1, r_quota[k] + (1 if diff > 0 else -1))

    # 评述：仅并列档
    c_cells = defaultdict(list)
    for e in c_pool:
        c_cells[pgrade(e)].append(e)
    c_quota = {'多': max(1, round(C_N * len(c_cells['多']) / len(c_pool)))}
    c_quota['少'] = C_N - c_quota['多']

    selected = []
    used = set()
    print('\n=== 分层配额 ===')
    print('报道（数字档 × 并列档）：')
    for k in keys:
        print(f'  {k}: 候选 {len(r_cells[k]):4} → 抽 {r_quota[k]}')
        got = take(r_cells[k], r_quota[k], used)
        for e in got:
            used.add(e['id'])
        selected.extend((e, '报道', f'{k[0]}数字×{k[1]}并列') for e in got)
    print('评述（并列档）：')
    for k in ('多', '少'):
        print(f'  {k}: 候选 {len(c_cells[k]):4} → 抽 {c_quota[k]}')
        got = take(c_cells[k], c_quota[k], used)
        for e in got:
            used.add(e['id'])
        selected.extend((e, '评述', f'{k}并列') for e in got)

    assert len(selected) == 42, f'抽样数不对：{len(selected)}'

    # 分池：每个分层单元内部按哈希序，按比例切给调参/冻结
    # ⚠️ 必须逐单元切，不能先全局交替再校正——校正时 tune.pop() 从末尾弹，
    # 而 groups 迭代是报道在前评述在后，会把评述全挤进冻结池（2026-12-01 踩过）
    groups = defaultdict(list)
    for e, typ, cell in selected:
        groups[(typ, cell)].append(e)
    tune, frozen = [], []
    for g, items in groups.items():
        items.sort(key=lambda x: x['_h'])
        n = len(items)
        if n >= 2:
            # 每格至少给冻结留 1 篇，保证两池都覆盖该层
            nt = min(max(1, round(n * TUNE_N / 42)), n - 1)
        else:
            nt = 0
        for i, e in enumerate(items):
            (tune if i < nt else frozen).append((e, g[0], g[1]))

    assert len(tune) == TUNE_N and len(frozen) == FROZEN_N, \
        f'分池数不对：调参 {len(tune)} / 冻结 {len(frozen)}'
    # 两池都必须含两种文体，否则调参阶段看不到评述类的判断句问题
    assert {'报道', '评述'} <= {t for _, t, _ in tune}, '调参池缺文体'
    assert {'报道', '评述'} <= {t for _, t, _ in frozen}, '冻结池缺文体'

    def row(e, typ, cell, pool_name, seq):
        return {
            'pool': pool_name, 'seq': seq, 'id': e['id'],
            'article_type': typ, 'cell': cell,
            'title': e.get('title', ''),
            'url': e.get('url', ''),
            'url_hash': e['_h'][:12],
            'content_len': len(e['content']),
            'summary_len': len(e.get('summary') or ''),
            'digit_groups': e['_dg'],
            'parallel_marks': e['_pl'],
            'judge_pos': e['_jp'],
        }

    rows = [row(e, t, c, '调参', i + 1) for i, (e, t, c) in enumerate(tune)]
    rows += [row(e, t, c, '冻结', i + 1) for i, (e, t, c) in enumerate(frozen)]
    out = {'total': 42, 'tune': len(tune), 'frozen': len(frozen),
           'excluded_urls': len(excluded_urls), 'filter_stats': dict(stats),
           'rows': rows}
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    json.dump(out, open(OUT_JSON, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    lines = ['# 信息点评测集抽样（42 篇）', '',
             f'- 候选池 {len(pool)} 条；排除旧评测 URL {len(excluded_urls)} 个',
             '- 调参 12 / 冻结 30，两池互斥；冻结池抽完即封存', '',
             '| 池 | 序号 | id | 类型 | 分层单元 | 数字组 | 并列标记 | 判断句位置 | 标题 |',
             '|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        lines.append(f"| {r['pool']} | {r['seq']} | {r['id']} | {r['article_type']} | {r['cell']} | "
                     f"{r['digit_groups']} | {r['parallel_marks']} | {r['judge_pos']} | {r['title'][:34]} |")
    open(OUT_MD, 'w', encoding='utf-8').write('\n'.join(lines))

    print(f'\n=== 结果：调参 {len(tune)} / 冻结 {len(frozen)} ===')
    print(f'✅ {OUT_JSON}')
    print(f'✅ {OUT_MD}')
    print('\n--- 清单（池 | id | 类型 | 单元 | 数字组/并列/位置 | 标题）---')
    for r in rows:
        print(f"{r['pool']:2} | #{r['id']:4} | {r['article_type']} | {r['cell']:14} | "
              f"{r['digit_groups']}/{r['parallel_marks']}/{r['judge_pos']} | {r['title'][:40]}")


if __name__ == '__main__':
    main()
