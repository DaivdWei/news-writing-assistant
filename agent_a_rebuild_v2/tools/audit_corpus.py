# -*- coding: utf-8 -*-
"""
audit_corpus.py —— 语料库「客观硬伤」筛查

只做一件事：找出不需要任何主观判断就能确认有问题的条目。
不评价摘要写得好不好、取舍对不对——那需要准则，不属于本脚本。

判据全部是客观可验证的（见 CHECKS），每条命中都给出原文证据供人工复核。
【只读】：不修改 corpus.json，结果单独写入 data/cache/corpus_audit.json 和 .md

用法：
  cd agent_a_rebuild_v2
  python tools/audit_corpus.py
"""
import json
import os
import re
import statistics
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(ROOT, "data", "corpus", "corpus.json")
OUT_JSON = os.path.join(ROOT, "data", "cache", "corpus_audit.json")
OUT_MD = os.path.join(ROOT, "data", "cache", "corpus_audit.md")


# ============ 客观判据 ============
# 每条判据：(代号, 级别, 人话说明, 正则/函数)
# 级别 fatal = 这条数据不能用来训练/当标准；warn = 可疑，需人工看一眼

# 1) 文末推广 / 版权 / 联系方式混进摘要
PROMO_PATTERNS = [
    (r'转载请注明', '版权声明'),
    (r'报料热线', '报料电话'),
    (r'点击关注|点个关注|关注我们|敬请关注', '关注引导'),
    (r'扫码|二维码|长按识别', '扫码引导'),
    (r'专属社群|同频人|提升认知', '社群推广'),
    (r'[0-9]{3,4}-[0-9]{7,8}', '电话号码'),
    (r'投稿邮箱|邮箱[:：]', '投稿/邮箱'),
    (r'责任编辑|责编[:：]|编辑[:：]', '责任编辑署名'),
    (r'本文为.{0,10}(原创|转载)|来源[:：][^\s]{2,20}$', '转载声明'),
    (r'(下载|打开).{0,4}(APP|客户端)', '客户端引导'),
    (r'更多精彩|精彩内容|详见.{0,6}(版|报)', '版面导引'),
]

# 2) 摘要长度异常
MIN_SUMMARY = 40      # < 40 字基本不是完整摘要
MAX_SUMMARY = 800     # > 800 字不是"摘要"

# 3) 原文长度异常
MIN_CONTENT = 150     # < 150 字多为抓取失败的空壳

# 4) 摘要与标题完全无关联（硬指标：2-gram 重叠为 0）
def _norm(t):
    return re.sub(r'[^\u4e00-\u9fa5A-Za-z0-9]', '', t or '')


def _grams(s, n=2):
    s = _norm(s)
    return set(s[i:i + n] for i in range(len(s) - n + 1))


# 5) 摘要里出现数字但原文里完全没有（抓取错页 / 幻觉）
NUM_RE_FULL = re.compile(r'\d+(?:\.\d+)?%?')


def _nums(t):
    return set(NUM_RE_FULL.findall(t or ''))


# 6) 疑似抓错页：摘要里出现域名
DOMAIN_RE = re.compile(r'(?:[a-zA-Z0-9-]+\.)+(?:com|cn|net|org|edu|gov|io|cc)\b')


def audit_entry(e):
    """返回该条命中的问题列表 [(代号, 级别, 说明, 证据)]"""
    hits = []
    summ = (e.get('summary') or '').strip()
    cont = (e.get('content') or '').strip()
    title = (e.get('title') or '').strip()

    # --- 1 推广/版权/联系方式 ---
    for pat, label in PROMO_PATTERNS:
        m = re.search(pat, summ)
        if m:
            s, t = max(0, m.start() - 15), min(len(summ), m.end() + 15)
            hits.append(('PROMO', 'fatal', f'摘要混入{label}', f'…{summ[s:t]}…'))

    # --- 2 摘要长度 ---
    if len(summ) < MIN_SUMMARY:
        hits.append(('LEN_SHORT', 'fatal', f'摘要过短（{len(summ)}字）', f'全文：{summ}'))
    elif len(summ) > MAX_SUMMARY:
        hits.append(('LEN_LONG', 'warn', f'摘要过长（{len(summ)}字）', summ[:80] + '…'))

    # --- 3 原文长度 ---
    if len(cont) < MIN_CONTENT:
        hits.append(('CONT_SHORT', 'fatal', f'原文过短（{len(cont)}字），疑似抓取失败', cont[:80]))

    # --- 4 摘要与标题无关联 ---
    if summ and title:
        gt, gs = _grams(title), _grams(summ)
        if gt and gs and not (gt & gs):
            hits.append(('NO_TITLE_OVERLAP', 'warn', '摘要与标题无任何 2-gram 重叠',
                         f'标题：{title[:40]}｜摘要：{summ[:50]}'))

    # --- 5 数字在原文里找不到 ---
    ns, nc = _nums(summ), _nums(cont)
    if ns and nc:
        missing = ns - nc
        # 只报"大部分数字都对不上"的，个别对不上可能是换算/四舍五入
        if len(missing) >= 2 and len(missing) / len(ns) >= 0.6:
            hits.append(('NUM_HALLUC', 'warn', f'摘要 {len(ns)} 个数字中 {len(missing)} 个原文找不到',
                         '、'.join(sorted(missing)[:6])))

    # --- 6 摘要里出现域名（疑似抓错页）---
    m = DOMAIN_RE.search(summ)
    if m:
        hits.append(('DOMAIN', 'fatal', '摘要里出现网址', m.group()))

    return hits


def main():
    d = json.load(open(CORPUS, encoding='utf-8'))
    entries = d.get('entries', [])
    print(f'语料库总数：{len(entries)}')
    print(f'带原文：{sum(1 for e in entries if e.get("has_content"))}')
    print()

    # 只审"有原文 + 有摘要"的，这是可用于训练的集合
    usable = [e for e in entries if (e.get('summary') or '').strip() and (e.get('content') or '').strip()]
    print(f'可审查（原文+摘要都有）：{len(usable)}')
    print('=' * 70)

    results = []
    counter = Counter()
    examples = defaultdict(list)

    for e in usable:
        hits = audit_entry(e)
        if hits:
            results.append({'id': e.get('id'), 'title': e.get('title'),
                            'url': e.get('url'), 'file': e.get('file'), 'no': e.get('no'),
                            'article_type': e.get('article_type'),
                            'summary_len': len((e.get('summary') or '').strip()),
                            'content_len': len((e.get('content') or '').strip()),
                            'hits': [{'code': c, 'level': l, 'msg': m, 'evidence': ev}
                                     for c, l, m, ev in hits]})
            for c, l, m, ev in hits:
                counter[c] += 1
                if len(examples[c]) < 5:
                    examples[c].append((e.get('title', '')[:40], m, ev))

    # 按级别汇总
    fatal_ids = {r['id'] for r in results if any(h['level'] == 'fatal' for h in r['hits'])}
    warn_only = {r['id'] for r in results if all(h['level'] == 'warn' for h in r['hits'])}

    print(f'命中问题的条目：{len(results)} / {len(usable)}'
          f'（{len(results)/max(1,len(usable))*100:.1f}%）')
    print(f'  含 fatal（不可用）：{len(fatal_ids)}')
    print(f'  仅 warn（可疑）：{len(warn_only)}')
    print(f'  完全干净：{len(usable) - len(results)}')
    print()
    print('--- 各类问题命中数 ---')
    LABEL = {
        'PROMO': '摘要混入推广/版权/联系方式',
        'LEN_SHORT': '摘要过短',
        'LEN_LONG': '摘要过长',
        'CONT_SHORT': '原文过短（抓取失败）',
        'NO_TITLE_OVERLAP': '摘要与标题无重叠',
        'NUM_HALLUC': '摘要数字原文找不到',
        'DOMAIN': '摘要出现网址',
    }
    for c, n in counter.most_common():
        print(f'  {c:18} {n:5}  {LABEL.get(c, "")}')
    print()
    print('--- 各类样例（最多5条）---')
    for c in counter:
        print(f'\n【{LABEL.get(c, c)}】')
        for title, msg, ev in examples[c]:
            print(f'  · {title}')
            print(f'    {msg}')
            print(f'    证据：{ev}')

    # 落盘
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, 'w', encoding='utf-8') as f:
        json.dump({'total': len(usable), 'flagged': len(results),
                   'fatal_ids': sorted(fatal_ids),
                   'counts': dict(counter), 'items': results}, f, ensure_ascii=False, indent=1)
    print(f'\n✅ 明细：{OUT_JSON}')

    # 生成可读的 md
    lines = ['# 语料库客观硬伤筛查', '',
             f'- 审查范围：{len(usable)} 条（原文 + 摘要都有）',
             f'- 命中：{len(results)} 条（{len(results)/max(1,len(usable))*100:.1f}%）',
             f'- 其中 fatal（建议剔除）：{len(fatal_ids)} 条',
             f'- 仅 warn（建议人工过目）：{len(warn_only)} 条', '',
             '## 问题分布', '', '| 代号 | 说明 | 命中数 |', '|---|---|---|']
    for c, n in counter.most_common():
        lines.append(f'| {c} | {LABEL.get(c, "")} | {n} |')
    lines += ['', '## 明细（按 fatal 优先）', '']
    for r in sorted(results, key=lambda x: (0 if any(h['level'] == 'fatal' for h in x['hits']) else 1, -(x['id'] or 0))):
        lines.append(f"### #{r['id']} {r['title']}")
        lines.append(f"- 类型：{r['article_type']}｜摘要 {r['summary_len']} 字｜原文 {r['content_len']} 字")
        lines.append(f"- 出处：{r['file']} 第 {r['no']} 条")
        for h in r['hits']:
            mark = '🔴' if h['level'] == 'fatal' else '🟡'
            lines.append(f"- {mark} {h['msg']}｜证据：{h['evidence'][:120]}")
        lines.append('')
    open(OUT_MD, 'w', encoding='utf-8').write('\n'.join(lines))
    print(f'✅ 报告：{OUT_MD}')


if __name__ == '__main__':
    main()
