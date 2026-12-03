"""建主评测集（C 方案第一层）。

## 为什么要重建

现有 verify3 的 30 篇是"较长的例子"：P50=210，而真实日报 P50=133（报道类 118）。
用它评测，等于一直在测"怎么把长摘要写对"，而不是"怎么写出编辑那样的短简报"。
→ 结果就是：模型写出 227 字被判"差不多"，其实超出编辑分布很远。

## 抽样规则（防过拟合，逐条有理由）

1. **按真实长度分布分层抽样**，不偏向长摘要
   —— 否则会重复旧集的偏倚
2. **同一话题最多 2 条**
   —— 防止"人民日报/黄益平"式的反复调参（历史教训：_eval_r3~r13 共 11 轮
      URL hash 全同，固定集早就在用且已过拟合）
3. **单一来源不超过 15%**
   —— 防止模型学到某家媒体的写法
4. **人工可核查性优先**：正文完整、无明显乱码、摘要本身不抄导语
   —— 摘要若逐字抄原文前段，等于把"抄导语"当标准答案（红队实测 30 篇里
      12 篇对原文逐字覆盖≥0.85）

## 输出

- data/cache/eval_v4/set_report.json   主集（报道70 + 评述50 = 120）
- data/cache/eval_v4/set_hard.json     难例集（30）
- data/cache/eval_v4/sample_preview.md 人工抽查用的预览
"""
from __future__ import annotations

import json
import os
import random
import re
import statistics as st
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(BASE, 'data', 'corpus', 'corpus.json')
OUT_DIR = os.path.join(BASE, 'data', 'cache', 'eval_v4')


def hz(t: str) -> int:
    return len(re.sub(r'[^\u4e00-\u9fa5]', '', t or ''))


def load_corpus():
    d = json.load(open(CORPUS, encoding='utf-8'))
    entries = d['entries']
    ok = []
    for x in entries:
        c = x.get('content') or ''
        s = x.get('summary') or ''
        if not c or not s:
            continue
        if x.get('garbled'):
            continue
        # 原文与摘要的长度双重过滤：太短的原文没东西可摘要，太长的是书稿级
        if not (400 <= len(c) <= 4000):
            continue
        if not (80 <= hz(s) <= 420):
            continue
        ok.append(x)
    return ok


def is_copy_lead(x) -> bool:
    """摘要是否逐字抄了原文开头（这种样本会把"抄导语"训练成标准答案）。"""
    s = re.sub(r'^据[^，]{2,30}?(?:报道|刊文称|发表评论性文章称|发文称)[，,]', '', x['summary'])
    s_norm = re.sub(r'[，。；：、\s]', '', s)
    c_norm = re.sub(r'[，。；：、\s]', '', (x.get('content') or '')[:400])
    if len(s_norm) < 20:
        return False
    # 取摘要前 20 字，看是否原样出现在原文开头
    return s_norm[:20] in c_norm


def topic_key(x) -> str:
    """话题键：取标题里最长的一段汉字词（粗粒度，用于"同话题最多2条"）。"""
    t = (x.get('title') or '')[:30]
    words = re.findall(r'[\u4e00-\u9fa5]{2,6}', t)
    return max(words, key=len) if words else t[:4]


def pick(pool, n, seed=20261203, max_per_topic=2, max_per_source_ratio=0.15):
    """分层抽：先按总结长度分档，再在档内随机，并施加话题/来源约束。"""
    rnd = random.Random(seed)
    # 按摘要长度分三档（短/中/长），确保不偏向长摘要
    lens = sorted(hz(x['summary']) for x in pool)
    t1, t2 = lens[len(lens) // 3], lens[len(lens) * 2 // 3]
    buckets = defaultdict(list)
    for x in pool:
        h = hz(x['summary'])
        buckets['短' if h <= t1 else ('中' if h <= t2 else '长')].append(x)

    picked, topic_cnt, source_cnt = [], Counter(), Counter()
    max_src = max(3, int(n * max_per_source_ratio))
    # 三档按 4:4:2 取（真实分布偏短，所以短档略多）
    quota = {'短': int(n * 0.4), '中': int(n * 0.4), '长': n - int(n * 0.8)}
    for bucket in ('短', '中', '长'):
        cand = buckets[bucket][:]
        rnd.shuffle(cand)
        got = 0
        for x in cand:
            if got >= quota[bucket]:
                break
            tk = topic_key(x)
            src = x.get('source') or ''
            if topic_cnt[tk] >= max_per_topic:
                continue
            if source_cnt[src] >= max_src:
                continue
            picked.append(x)
            topic_cnt[tk] += 1
            source_cnt[src] += 1
            got += 1
    return picked


def clean_gold(g: str) -> str:
    """清洗编辑摘要里的常见录入错误。

    实测发现的两类（语料原始录入错误，不清会把错字当标准答案）：
      · 「局头条号"XX"报道」→「据头条号…」（"据"打成"局"）
      · 「22026年」→「2026年」（多打一个 2）
    """
    g = re.sub(r'^[局聚巨]头条号', '据头条号', g)
    g = re.sub(r'(?<!\d)22026年', '2026年', g)
    return g


def to_item(x, prefix) -> dict:
    return {
        'id': f'{prefix}-{len(str(x.get("id", "")))}-{abs(hash(x.get("url") or x.get("title") or "")) % 100000:05d}',
        'title': x.get('title') or '',
        'content': x.get('content') or '',
        'gold_summary': clean_gold(x.get('summary') or ''),
        'source_raw': x.get('source') or '',
        'url': x.get('url') or '',
        'article_type': x.get('article_type') or '报道类',
        # 保留原始出处，便于回溯核查
        'origin_id': x.get('id'),
        'origin_file': x.get('file'),
    }


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    ok = load_corpus()
    print(f'语料初筛合格: {len(ok)}')

    # 排除抄导语的（会把"抄开头"当标准答案）
    no_copy = [x for x in ok if not is_copy_lead(x)]
    print(f'排除抄导语后: {len(no_copy)}')

    rep = [x for x in no_copy if (x.get('article_type') or '报道类') == '报道类']
    com = [x for x in no_copy if x.get('article_type') == '评述类']
    print(f'  报道类 {len(rep)} / 评述类 {len(com)}')

    main_rep = pick(rep, 70)
    main_com = pick(com, 50)
    print(f'主集抽取: 报道 {len(main_rep)} / 评述 {len(main_com)}')

    main_set = [to_item(x, 'v4r') for x in main_rep] + \
               [to_item(x, 'v4c') for x in main_com]
    # 重新编号保证唯一
    for idx, it in enumerate(main_set, 1):
        it['id'] = f'v4-{idx:03d}'

    # ── 难例集：三类硬骨头各 10 条 ──
    used = {x.get('url') for x in main_rep + main_com}
    rest = [x for x in no_copy if x.get('url') not in used]

    hard_pool = {
        # ① 长文取舍：原文 ≥2500 字而编辑只写 ≤160 字（压缩比 > 15:1）
        '长文取舍': [x for x in rest if len(x['content']) >= 2500 and hz(x['summary']) <= 160],
        # ② 政策文件型：摘要里出现书名号文件
        '政策文件': [x for x in rest if re.search(r'《[^》]{6,}》', x['summary'])],
        # ③ 多源合成：摘要里出现 ≥2 处来源表述
        '多源合成': [x for x in rest
                     if len(re.findall(r'据[^，。]{2,20}?(?:报道|刊文称|称)', x['summary'])) >= 2],
    }

    hard_set = []
    for name, pool in hard_pool.items():
        rnd = random.Random(hash(name) % 9999)
        cand = pool[:]
        rnd.shuffle(cand)
        chosen = cand[:10]
        print(f'  难例-{name}: 候选 {len(pool)} → 取 {len(chosen)}')
        for x in chosen:
            it = to_item(x, 'v4h')
            it['hard_type'] = name
            hard_set.append(it)
    for idx, it in enumerate(hard_set, 1):
        it['id'] = f'v4h-{idx:02d}'

    json.dump(main_set, open(os.path.join(OUT_DIR, 'set_report.json'), 'w',
                             encoding='utf-8'), ensure_ascii=False, indent=1)
    json.dump(hard_set, open(os.path.join(OUT_DIR, 'set_hard.json'), 'w',
                             encoding='utf-8'), ensure_ascii=False, indent=1)

    # ── 统计与预览 ──
    def stat(items, label):
        lens = sorted(hz(x['gold_summary']) for x in items)   # 必须先排序再取分位
        srcs = Counter(x['source_raw'] for x in items)
        print(f'\n{label} n={len(items)}')
        print(f'  摘要长度 P25={lens[len(lens)//4]} '
              f'P50={int(st.median(lens))} '
              f'P75={lens[len(lens)*3//4]} P90={lens[int(len(lens)*0.9)]}')
        print(f'  来源数={len(srcs)} 最多一家={srcs.most_common(1)}')
        for t in ('报道类', '评述类'):
            v = sorted(hz(x['gold_summary']) for x in items if x['article_type'] == t)
            if v:
                print(f'    {t} n={len(v)} P50={v[len(v)//2]} P90={v[int(len(v)*0.9)]}')

    stat(main_set, '主集')
    stat(hard_set, '难例集')

    print('\n真实日报基准（1500条）：报道 P50=118 P90=187 / 评述 P50=216 P90=300')

    # 预览文件（人工抽查用）
    lines = ['# 主评测集预览（人工抽查用）\n',
             f'共 {len(main_set)} 条：报道 70 / 评述 50\n']
    for it in main_set[:12]:
        lines.append(f'\n## {it["id"]} · {it["article_type"]} · {hz(it["gold_summary"])}字')
        lines.append(f'**标题**：{it["title"]}')
        lines.append(f'**来源**：{it["source_raw"]}')
        lines.append(f'**编辑摘要**：{it["gold_summary"]}')
        lines.append(f'**原文长度**：{len(it["content"])} 字')
    open(os.path.join(OUT_DIR, 'sample_preview.md'), 'w',
         encoding='utf-8').write('\n'.join(lines))

    print(f'\n-> {OUT_DIR}')


if __name__ == '__main__':
    main()
