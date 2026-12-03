#!/usr/bin/env python3
"""评测归档与追溯对比。

## 为什么不是「固定 10 条评测集」
2026-12-01 评审核实出一个事实：`_eval_r3.json` ~ `_eval_r13.json` 共 11 轮，
**URL 集合 hash 完全一致**（378f5bdd）——所谓"固定评测集"，我们早就在做，而且已经做坏了：
从这 20 条里挑出"人民日报""黄益平"两条反复调试，被用户批评"你一直用这两条跑"。

固定样本的代价是**过拟合**：两轮之后你会记住"第 3 条是秒回师"，然后为救第 3 条加一条规则。
而收益（纵向可比）其实不需要冻结样本——**只要存下旧输出，就能和新随机批次的同 url 输出对比**。

## 做法
    # 存一次结果（跑完 API 后）
    python tests/eval_archive.py record _sample10_out2.json --tag 清单拆除后

    # 列出所有历史
    python tests/eval_archive.py list

    # 对比两次：只比 url 交集，逐条并排
    python tests/eval_archive.py diff 20261201_0210 20261201_0240

## 归档里存什么
- 每条：url / 标题 / 类型 / 摘要 / 是否降级
- 本轮：tag / 时间 / 样本文件 / 条数 / 降级数 / 提示词长度（有则存）
- **不存原文和标准答案**（那是 `_sample10.json` / corpus 的事，避免重复膨胀）

## 名字覆盖怎么算（对比时的核心指标）
不从规则来，从**标准摘要**来：标准摘要里出现的引号串、且原原文也有，就是"人类编辑认为该留的名字"。
这正是蓝队与红队唯一达成一致的判据——标准答案天然回答了"哪个词重要"，不需要我们再定义。
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = Path(__file__).resolve().parent / 'runs'

QUOTE = re.compile(r'[“"「]([^”"」]{2,20})[”"」]')
HAN = re.compile(r'[\u4e00-\u9fa5]')
# 引号串里明显不是"名字"的：机构媒体后缀、纯数字
_NOT_NAME = re.compile(r'(日报|晚报|周报|时报|网|社|台|中心|协会|公司|集团|大学|学院)$')


def han_len(s):
    return len(HAN.findall(s or ''))


def gold_names(std, content):
    """标准摘要里保留的、且原文也有的引号串 = 人类编辑认可的"名字"。"""
    if not std:
        return []
    out = []
    for q in QUOTE.findall(std):
        q = q.strip()
        if not q or q in out:
            continue
        if _NOT_NAME.search(q) or re.fullmatch(r'[\d.]+', q):
            continue
        if content and q not in content:
            continue
        out.append(q)
    return out


def _load_corpus_index():
    """title → (content, std)，用于算名字覆盖。语料缺失时返回空表。"""
    p = ROOT / 'data' / 'corpus' / 'corpus.json'
    if not p.exists():
        return {}
    try:
        entries = json.loads(p.read_text(encoding='utf-8'))['entries']
    except Exception:
        return {}
    return {e.get('title', ''): (e.get('content', ''), e.get('summary', ''))
            for e in entries if e.get('title')}


def cmd_record(args):
    src = Path(args.file)
    if not src.exists():
        print(f'❌ 文件不存在：{src}')
        return 1
    results = json.loads(src.read_text(encoding='utf-8'))
    if not isinstance(results, list):
        print('❌ 结果文件应为数组')
        return 1
    # 关联样本文件（按顺序一一对应），把"黄金名字"存进归档。
    # 为什么存 gold_names 而不是存整份标准答案：只有几个短串，不膨胀，
    # 且让归档**自包含**——以后 diff 不需要语料库、不需要重跑生成。
    samples = []
    if args.set:
        sp = Path(args.set)
        if sp.exists():
            samples = json.loads(sp.read_text(encoding='utf-8'))
        else:
            print(f'⚠️  样本文件不存在：{sp}（将不带 gold_names）')
    RUNS.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime('%Y%m%d_%H%M')
    run_id = f'{ts}_{re.sub(r"[^\w-]", "_", args.tag)[:20]}'
    items = []
    degraded = 0
    for i, r in enumerate(results):
        deg = bool(r.get('degraded'))
        degraded += 1 if deg else 0
        smp = samples[i] if i < len(samples) else {}
        items.append({
            'url': r.get('url', ''),
            'orig_title': smp.get('title', ''),
            'gold_names': gold_names(smp.get('std', ''), ''),
            'title': r.get('title', ''),
            'type': r.get('article_type', ''),
            'len': han_len(r.get('summary', '')),
            'summary': r.get('summary', ''),
            'degraded': deg,
            'degrade_reason': r.get('degrade_reason', '') if deg else '',
        })
    payload = {
        'meta': {
            'run_id': run_id,
            'tag': args.tag,
            'time': datetime.now().isoformat(timespec='seconds'),
            'n': len(items),
            'degraded': degraded,
            'source_file': src.name,
        },
        'items': items,
    }
    out = RUNS / f'{run_id}.json'
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'✅ 已归档 {len(items)} 条 → tests/runs/{out.name}')
    if degraded:
        print(f'⚠️  其中 {degraded} 条降级（模板模式）——这批**不可用于判断质量**')
    return 0


def cmd_list(args):
    if not RUNS.exists():
        print('（还没有任何归档）')
        return 0
    runs = sorted(RUNS.glob('*.json'))
    if not runs:
        print('（还没有任何归档）')
        return 0
    print(f'{"run_id":<34}{"条数":>5}{"降级":>5}  标签')
    for p in runs:
        d = json.loads(p.read_text(encoding='utf-8'))
        m = d.get('meta', {})
        flag = ' ⚠️' if m.get('degraded') else ''
        print(f'{p.stem:<34}{m.get("n", 0):>5}{m.get("degraded", 0):>5}  {m.get("tag", "")}{flag}')
    return 0


def cmd_diff(args):
    a_p, b_p = RUNS / f'{args.run_a}.json', RUNS / f'{args.run_b}.json'
    for p in (a_p, b_p):
        if not p.exists():
            # 允许用前缀匹配
            cand = list(RUNS.glob(f'*{p.stem}*.json'))
            if len(cand) == 1:
                if p is a_p:
                    a_p = cand[0]
                else:
                    b_p = cand[0]
            else:
                print(f'❌ 找不到或不唯一：{p.stem}')
                return 1
    A = json.loads(a_p.read_text(encoding='utf-8'))
    B = json.loads(b_p.read_text(encoding='utf-8'))
    amap = {x['url']: x for x in A['items'] if x.get('url')}
    bmap = {x['url']: x for x in B['items'] if x.get('url')}
    common = sorted(set(amap) & set(bmap))
    idx = _load_corpus_index()

    print(f'A = {a_p.stem}（{A["meta"].get("tag","")}，{A["meta"]["n"]} 条，降级 {A["meta"]["degraded"]}）')
    print(f'B = {b_p.stem}（{B["meta"].get("tag","")}，{B["meta"]["n"]} 条，降级 {B["meta"]["degraded"]}）')
    for tag, d in (('A', A), ('B', B)):
        if d['meta'].get('degraded'):
            print(f'⚠️  {tag} 组存在降级，对比结果**不可解读**，请先查降级原因')
    if not common:
        print('\n两组没有共同 url——说明是两批完全不同的随机样本，无法逐条对比。')
        print('（这正是"随机抽样"的固有代价；要纵向对比，需要同一批 url 各跑一次。）')
        return 0

    print(f'\n共同 url：{len(common)} 条\n')
    head = f'{"url":<6}{"类型":<6}{"A字数":>6}{"B字数":>6}{"名字A":>7}{"名字B":>7}'
    print(head)
    print('-' * len(head))
    wins = {'A': 0, 'B': 0, 'same': 0}
    for u in common:
        a, b = amap[u], bmap[u]
        names = a.get('gold_names') or b.get('gold_names') or []
        if not names:
            content, std = idx.get(a.get('orig_title') or a['title'], ('', ''))
            names = gold_names(std, content)
        na = sum(1 for n in names if n in a['summary'])
        nb = sum(1 for n in names if n in b['summary'])
        if not names:
            mark = '—'
        elif nb > na:
            mark = 'B+'; wins['B'] += 1
        elif na > nb:
            mark = 'A+'; wins['A'] += 1
        else:
            mark = '='; wins['same'] += 1
        print(f'{u:<6}{a["type"]:<6}{a["len"]:>6}{b["len"]:>6}'
              f'{f"{na}/{len(names)}" if names else "-":>7}'
              f'{f"{nb}/{len(names)}" if names else "-":>7}  {mark}')

    print(f'\n名字覆盖：A 更好 {wins["A"]} · B 更好 {wins["B"]} · 持平 {wins["same"]}')
    print('\n⚠️  名字覆盖是**客观计数**，只用来定位"哪几条变了"，'
          '不能当结论。判断好坏必须读正文（元规则 4）。')
    if args.show:
        print('\n' + '=' * 78)
        for u in common:
            a, b = amap[u], bmap[u]
            content, std = idx.get(a.get('orig_title') or a['title'], ('', ''))
            print(f'\n【{a["title"][:46]}】')
            if std:
                print(f'  标准({han_len(std)}): {std[:180]}')
            print(f'  A  ({a["len"]}): {a["summary"][:180]}')
            print(f'  B  ({b["len"]}): {b["summary"][:180]}')
    return 0


def main():
    ap = argparse.ArgumentParser(description='评测归档与追溯对比')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('record', help='把一次结果归档')
    p.add_argument('file')
    p.add_argument('--tag', default='未命名', help='这次改了什么')
    p.add_argument('--set', default='', help='样本文件（可按顺序关联，存下黄金名字）')
    p.set_defaults(func=cmd_record)

    p = sub.add_parser('list', help='列出所有归档')
    p.set_defaults(func=cmd_list)

    p = sub.add_parser('diff', help='对比两次归档（比 url 交集）')
    p.add_argument('run_a')
    p.add_argument('run_b')
    p.add_argument('--show', action='store_true', help='并排打印正文')
    p.set_defaults(func=cmd_diff)

    args = ap.parse_args()
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
