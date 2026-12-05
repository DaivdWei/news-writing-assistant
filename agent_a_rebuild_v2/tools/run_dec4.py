# -*- coding: utf-8 -*-
"""4 条盲测 + 成本/耗时实测。

记录每条：抓原文耗时、生成耗时、LLM 调用次数、输入/输出 token。
"""
import sys, os, json, re, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   'data/cache/eval_v4/_dec4.json')


def hz(t):
    return len(re.sub(r'[^\u4e00-\u9fa5]', '', t or ''))


def main():
    import backend.generator as G
    from backend.crawler import fetch_article
    from backend.example_loader import load_style

    # ── 挂一个统计钩子：记录每次 _chat 的输入/输出字符数 ──
    stats = {'calls': 0, 'in_chars': 0, 'out_chars': 0}
    orig_chat = G.QwenClient._chat

    def counting_chat(self, messages, **kw):
        t0 = time.time()
        r = orig_chat(self, messages, **kw)
        stats['calls'] += 1
        stats['in_chars'] += sum(len(m.get('content') or '') for m in messages)
        stats['out_chars'] += len(getattr(r, 'text', '') or '')
        stats['last_llm_sec'] = time.time() - t0
        return r

    G.QwenClient._chat = counting_chat

    items = json.load(open(SET, encoding='utf-8'))
    out = []
    for i, it in enumerate(items, 1):
        url = (it.get('urls') or [''])[0]
        rec = {'title': it['title'], 'type': it['article_type'],
               'gold': it['summary'], 'gold_len': hz(it['summary']), 'url': url}
        c0 = stats['calls']; ic0 = stats['in_chars']; oc0 = stats['out_chars']

        t = time.time()
        fa = fetch_article(url)
        content = fa.get('content') or ''
        rec['crawl_sec'] = round(time.time() - t, 1)
        rec['content_len'] = len(content)
        if len(content) < 200:
            rec['err'] = f'原文过短({len(content)})'
            print(f"[{i}/4] ✗ 抓取失败 {it['title'][:24]}", flush=True)
            out.append(rec)
            continue

        t = time.time()
        r = G.QwenClient().generate_summary(
            {'content': content, 'source': it.get('source'),
             'title': it['title'], 'url': url},
            style_analysis=load_style(it['article_type']), topic='',
            article_type=it['article_type'])
        rec['gen_sec'] = round(time.time() - t, 1)
        rec['gen'] = r.get('summary') or ''
        rec['gen_len'] = hz(rec['gen'])
        rec['degraded'] = r.get('degraded')
        rec['calls'] = stats['calls'] - c0
        rec['in_chars'] = stats['in_chars'] - ic0
        rec['out_chars'] = stats['out_chars'] - oc0
        rec['ratio'] = round(rec['gen_len'] / rec['gold_len'], 2) if rec['gold_len'] else 0
        print(f"[{i}/4] {it['article_type'][:2]} 编辑{rec['gold_len']}→{rec['gen_len']} "
              f"({rec['ratio']:.2f}) | 抓{rec['crawl_sec']}s 生成{rec['gen_sec']}s "
              f"| {rec['calls']}次调用 {rec['in_chars']}字入/{rec['out_chars']}字出 "
              f"| {it['title'][:22]}", flush=True)
        out.append(rec)

    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     'data/cache/verify3_dec4.json')
    json.dump(out, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('\n->', p)


if __name__ == '__main__':
    main()
