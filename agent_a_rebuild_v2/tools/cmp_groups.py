# 通用：对比多组跑批结果的关键指标（数字密度/字数/降级/来源短语）
import json, re, statistics as st, sys, os

BASE = os.path.join(os.path.dirname(__file__), '..', 'data', 'cache')


def load(name):
    with open(os.path.join(BASE, name), encoding='utf-8') as f:
        return {x['id']: x for x in json.load(f)}


def ncount(t):
    return len(re.findall(r'\d+(?:\.\d+)?', t or ''))


def hanzi(t):
    return len(re.sub(r'[^\u4e00-\u9fa5]', '', t or ''))


def main(names):
    groups = [(n, load(n)) for n in names]
    print('=== 数字密度中位 ===')
    for nm, D in groups:
        row = []
        for t in ['报道类', '评述类']:
            v = [ncount(D[i]['gen']) for i in D if D[i].get('article_type') == t and D[i].get('gen')]
            row.append(f'{t}={st.median(v) if v else 0}')
        print(f'  {nm}: ' + ' | '.join(row))

    print('\n=== 降级 ===')
    for nm, D in groups:
        print(f'  {nm}: {sum(1 for i in D if D[i].get("degraded"))}/{len(D)}')

    print('\n=== 字数 ===')
    for nm, D in groups:
        v = [hanzi(D[i]['gen']) for i in D if D[i].get('gen')]
        if v:
            print(f'  {nm}: 中位={int(st.median(v))} 最短={min(v)} 最长={max(v)} <150字={sum(1 for x in v if x < 150)}篇')

    if len(groups) >= 2:
        a_nm, A = groups[0]
        print(f'\n=== 数字增减（相对 {a_nm}）===')
        for nm, X in groups[1:]:
            rows = [(i, ncount(A[i]['gen']), ncount(X[i]['gen']))
                    for i in A if A[i].get('gen') and X.get(i, {}).get('gen')]
            if rows:
                print(f'  {nm}: 减少={sum(1 for r in rows if r[2]<r[1])} 增加={sum(1 for r in rows if r[2]>r[1])} 持平={sum(1 for r in rows if r[2]==r[1])}')

    print('\n=== 分号合并条目复核（v3-14/18/27）===')
    for i in ['v3-14', 'v3-18', 'v3-27']:
        for nm, D in groups:
            if i in D and D[i].get('gen'):
                g = D[i]['gen']
                srcs = len(re.findall(r'据[^，。]{2,20}?(?:报道|刊文|称)', g))
                print(f'  [{nm}] {i}: 来源短语={srcs} 长度={len(g)}')
                print(f'        {g[:150]}')


if __name__ == '__main__':
    main(sys.argv[1:] or ['verify3_fix5.json'])
