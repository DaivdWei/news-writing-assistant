"""等长随机删除基线（2026-12-04）。

## 为什么需要（这是三份外部诊断共同点名的、一直没跑过的对照）

原来的评测方式只比「系统 vs 编辑」。这个比法有个致命漏洞：
**只要把摘要写短，完整度分数会变，但你不知道变的是"内容更准"还是"单纯变短"**。

举例：一条系统输出 250 字，编辑 180 字。
- A 方案：模型改写，删掉了废话，留下核心 → 180 字
- B 方案：随机删掉 70 字 → 同样 180 字

**两者的字数完全一样，但质量天差地别。** 只看"字数接近编辑"或者"完整度分数变化"，
无法区分 A 和 B。必须有一个 B 作为地板。

## 做法

对同一份输出，随机删掉句子/从句直到达到目标字数，重复 N 次取中位。
如果「真实改动」赢不了这个随机基线，说明改动没有实质作用。

## 用法

    python tools/baseline_random_delete.py --gen verify3_xxx.json \
        --set eval_v4/set_report.json --seeds 10

输出：真实改动 vs 随机删除基线的四维对比。
"""
import argparse
import json
import random
import re
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from judge_4d import evaluate_item  # noqa: E402


def hz(t: str) -> int:
    """汉字数（与项目其他地方的统计口径一致）。"""
    return len(re.sub(r'[^\u4e00-\u9fa5]', '', t or ''))


def split_sents(text: str):
    """切句：按 。； 切，保留标点。只切有实质内容的句子。"""
    parts = re.split(r'(?<=[。；])', text or '')
    return [p for p in parts if p.strip()]


def random_delete_to(text: str, target_chars: int, rng: random.Random) -> str:
    """随机删句直到汉字数 <= target_chars。

    为什么按句删而不是按字删：按字删会产生半截话（"……服务。"），
    那会同时破坏真实度和通顺度，让基线偏弱、显得真实改动"轻易就赢了"。
    按句删才是公平的地板——它保留的都是完整句子，只是删错了句子。
    """
    sents = split_sents(text)
    if not sents:
        return text
    # 打乱后从最不"重要"的开始删？不——随机才叫随机基线，不做任何重要性判断
    order = list(range(len(sents)))
    rng.shuffle(order)
    removed = set()
    cur = hz(text)
    for idx in order:
        if cur <= target_chars:
            break
        removed.add(idx)
        cur -= hz(sents[idx])
    kept = [s for i, s in enumerate(sents) if i not in removed]
    if not kept:            # 全删光了就退回原样（防止空摘要）
        return text
    return ''.join(kept)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--gen', required=True, help='生成结果文件名（data/cache 下）')
    ap.add_argument('--set', required=True, help='评测集路径（data/cache 下）')
    ap.add_argument('--seeds', type=int, default=10, help='随机种子数，取中位')
    ap.add_argument('--target', default='gold', choices=['gold', 'self'],
                    help='删到多少字：gold=对齐编辑字数；self=按自身比例的 P75')
    args = ap.parse_args()

    cache = Path(__file__).resolve().parent.parent / 'data' / 'cache'
    gen = {x['id']: x for x in json.loads((cache / args.gen).read_text(encoding='utf-8'))}
    sets = json.loads((cache / args.set).read_text(encoding='utf-8'))
    if isinstance(sets, dict):
        sets = list(sets.values())
    S = {x['id']: x for x in sets}

    ids = [i for i in gen if i in S and gen[i].get('gen') and not gen[i].get('degraded')]
    if not ids:
        print('没有可用样本')
        return 1

    real_scores = []
    base_scores = []
    rng = random.Random(20261204)

    for i in ids:
        real = gen[i]['gen']
        gold = S[i]['gold_summary']
        target = hz(gold) if args.target == 'gold' else int(hz(real) * 0.85)
        real_scores.append(evaluate_item(S[i], real))

        # 每个种子删一次，取该条的完整度中位（其余维度不受删除影响，但一起算便于看副作用）
        per_seed = []
        for _ in range(args.seeds):
            r = random_delete_to(real, target, rng)
            per_seed.append(evaluate_item(S[i], r))
        # 取完整度中位那一轮的整套分数，避免维度间不同步
        per_seed.sort(key=lambda x: x['完整']['score'])
        base_scores.append(per_seed[len(per_seed) // 2])

    def summarize(name, rows):
        out = {}
        for dim in ('有据', '完整', '真实', '简洁'):
            vals = [r[dim]['score'] for r in rows]
            passes = sum(1 for r in rows if r[dim]['pass'])
            out[dim] = (st.mean(vals), passes * 100 // len(rows))
        gate = sum(1 for r in rows if r.get('gate_pass'))
        return name, out, gate * 100 // len(rows)

    n1, a, ga = summarize('真实改动', real_scores)
    n2, b, gb = summarize('随机删除基线', base_scores)

    print('\n' + '=' * 74)
    print(f'等长随机删除基线 · {args.gen} · n={len(ids)} · 种子={args.seeds}')
    print('=' * 74)
    print(f'{"维度":6}{"真实改动 均值/通过":>22}{"随机删除 均值/通过":>22}{"差值":>12}')
    print('-' * 74)
    for dim in ('有据', '完整', '真实', '简洁'):
        d = a[dim][0] - b[dim][0]
        flag = '↑' if d > 0.02 else ('↓' if d < -0.02 else '≈')
        print(f'{dim:6}{a[dim][0]:>12.3f} / {a[dim][1]:>3}%'
              f'{b[dim][0]:>14.3f} / {b[dim][1]:>3}%{flag}{d:>10.3f}')
    print('-' * 74)
    print(f'{"四项全过":6}{ga:>15}%{gb:>19}%')
    print()

    # 判据：完整度必须明显赢过随机删除，否则"内容更好"这个说法不成立
    d_comp = a['完整'][0] - b['完整'][0]
    print('判据：完整度差值 > 0.02 才算真实改动有实质作用（不是单纯变短）')
    if d_comp > 0.02:
        print(f'  ✅ 通过（{d_comp:+.3f}）——内容确实更好，不只是变短')
    elif d_comp > -0.02:
        print(f'  ⚠️  打平（{d_comp:+.3f}）——看不出实质作用，可能只是字数变化')
    else:
        print(f'  ❌ 更差（{d_comp:+.3f}）——随机删都比它强')

    return 0


if __name__ == '__main__':
    sys.exit(main())
