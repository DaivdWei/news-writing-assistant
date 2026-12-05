# -*- coding: utf-8 -*-
"""12 月新简报盲测：抓原文 → 生成 → 与编辑摘要对比。

用法：python tools/run_dec20.py [条数]
产出：data/cache/verify3_dec20.json
"""
import sys, os, json, re, io, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   'data/cache/eval_v4/_dec20.json')


def hz(t):
    return len(re.sub(r'[^\u4e00-\u9fa5]', '', t or ''))


def main():
    from backend.crawler import fetch_article
    from backend.generator import QwenClient
    from backend.example_loader import load_style

    items = json.load(open(SET, encoding='utf-8'))
    out = []
    for i, it in enumerate(items, 1):
        rec = {'id': it['title'][:24], 'title': it['title'],
               'gold': it['summary'], 'gold_len': hz(it['summary']),
               'article_type': it['article_type'], 'url': (it.get('urls') or [''])[0]}
        # 1) 抓原文
        try:
            fa = fetch_article((it.get('urls') or [''])[0])
            content = fa.get('content') or ''
        except Exception as e:
            content = ''
            rec['crawl_error'] = str(e)[:80]
        rec['content_len'] = len(content)
        if len(content) < 200:
            rec['err'] = f"原文过短({len(content)})"
            out.append(rec)
            print(f"[{i}/{len(items)}] ✗ 抓取失败 {it['title'][:26]}", flush=True)
            continue

        # 2) 生成
        try:
            style = load_style(it['article_type'])
            art = {'content': content, 'source': it.get('source'),
                   'title': it['title'], 'url': (it.get('urls') or [''])[0]}
            r = QwenClient().generate_summary(
                art, style_analysis=style, topic='', article_type=it['article_type'])
            gen = r.get('summary') or ''
            rec['gen'] = gen
            rec['gen_len'] = hz(gen)
            rec['degraded'] = r.get('degraded')
            rec['degrade_reason'] = (r.get('degrade_reason') or '')[:120]
        except Exception as e:
            rec['err'] = f"{type(e).__name__}: {str(e)[:80]}"
            print(f"[{i}/{len(items)}] ✗ 生成异常 {it['title'][:26]}", flush=True)
            out.append(rec)
            continue

        ratio = rec['gen_len'] / rec['gold_len'] if rec['gold_len'] else 0
        rec['ratio'] = round(ratio, 2)
        print(f"[{i}/{len(items)}] {it['article_type'][:2]} 编辑{rec['gold_len']} → 生成{rec['gen_len']} "
              f"({ratio:.2f}) {it['title'][:24]}", flush=True)
        out.append(rec)
        time.sleep(1)

    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     'data/cache/verify3_dec20.json')
    json.dump(out, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('\n->', p)


if __name__ == '__main__':
    main()
