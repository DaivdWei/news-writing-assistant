# 判断词密度：衡量"编辑给结论 vs 系统复述过程"的核心指标
# 用法：python tools/judge_density.py
import json
import re
import statistics as st
import os

BASE = os.path.join(os.path.dirname(__file__), '..', 'data', 'cache')

# 判断/主张类词（编辑用来给结论、下判断）
JUDGE = re.compile(
    r'(?:应当|应|需|必须|关键在|核心是|问题在于|意味着|说明|反映出|暴露出|'
    r'本质|要害|亟待|亟须|不能|不应|才是|并非|而非|要|趋于|转向)'
)
# 过程/引述类词（复述原文展开过程）
PROC = re.compile(
    r'(?:随后|接着|之后|最终|先后|进而|据了解|记者|据介绍|截至目前|下一步|'
    r'首先|其次|再次|此外|同时|目前)'
)


def dens(text, pat):
    n = len(re.sub(r'[^\u4e00-\u9fa5]', '', text or '')) or 1
    return len(pat.findall(text or '')) / n * 100


def load(name):
    with open(os.path.join(BASE, name), encoding='utf-8') as f:
        return {x['id']: x for x in json.load(f)}


def main():
    S = load('verify3_set.json')
    print('判断词密度（每百字，中位）:')
    print(f'  编辑金标            {st.median([dens(x["gold_summary"], JUDGE) for x in S.values()]):.3f}')
    for f in ['verify3_base.json', 'verify3_fix5.json', 'verify3_fix6.json', 'verify3_fix8.json']:
        try:
            D = load(f)
        except FileNotFoundError:
            continue
        v = [dens(D[i]['gen'], JUDGE) for i in D if D[i].get('gen')]
        if v:
            print(f'  {f:22} {st.median(v):.3f}')

    print('\n过程/引述词密度（每百字，中位）:')
    print(f'  编辑金标            {st.median([dens(x["gold_summary"], PROC) for x in S.values()]):.3f}')
    for f in ['verify3_base.json', 'verify3_fix8.json']:
        try:
            D = load(f)
        except FileNotFoundError:
            continue
        v = [dens(D[i]['gen'], PROC) for i in D if D[i].get('gen')]
        if v:
            print(f'  {f:22} {st.median(v):.3f}')


if __name__ == '__main__':
    main()
