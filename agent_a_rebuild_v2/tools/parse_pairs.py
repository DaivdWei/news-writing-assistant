# -*- coding: utf-8 -*-
"""从简报 docx 精确解析「条目 ↔ URL」配对。

结构规律（实测）：
    段 N   : 【标题】（转发X条）据XX报道，正文……
    段 N+1 : https://...

坑：`_split_entries` 会把栏目标题（"二  重点关注"）和正文里带【】的引用也当条目，
导致"第 i 个条目配第 i 个 URL"整体错位。这里改成**严格按段落交替**配对。
"""
import re
from docx import Document


def parse_pairs(docx_path):
    """返回 [{title, summary, source, article_type, urls:[]}]，只保留有 URL 的。"""
    ts = [p.text.strip() for p in Document(docx_path).paragraphs if p.text.strip()]
    out = []
    i = 0
    while i < len(ts):
        line = ts[i]
        # 条目段判定：以「数字.【」开头，或直接以【开头，且长度 > 40（排除栏目名）
        is_item = bool(re.match(r'^\d+\.\s*【', line)) or (
            line.startswith('【') and len(line) > 40)
        if not is_item:
            i += 1
            continue

        text = re.sub(r'^\d+\.\s*', '', line)
        # 标题
        m = re.match(r'^【(.+?)】', text)
        title = m.group(1).strip() if m else ''
        body = text[m.end():] if m else text
        # 剥「（转发X条）」与 URL（有些 URL 就拼在正文里）
        body = re.sub(r'^[（(]转发\s*\d+\s*条[）)]', '', body)
        inline_urls = re.findall(r'https?://\S+', body)
        body = re.sub(r'https?://\S+', '', body).strip()

        # 收集紧随其后的纯 URL 段
        urls = list(inline_urls)
        j = i + 1
        while j < len(ts) and ts[j].startswith('http'):
            urls.append(ts[j])
            j += 1

        # 来源与分类
        sm = re.search(r'据\s*([^，。：:]{1,30}?)\s*(报道|刊文称|发表评论性文章称|发文称)', body)
        source = sm.group(1).strip() if sm else ''
        mark = sm.group(2) if sm else '报道'
        article_type = '报道类' if mark == '报道' else '评述类'

        if urls:
            out.append({'title': title, 'summary': body, 'source': source,
                        'article_type': article_type, 'urls': urls, 'file': ''})
        i = j
    return out


if __name__ == '__main__':
    import sys
    for p in sys.argv[1:]:
        ps = parse_pairs(p)
        print(f'{p.split("/")[-1]}: 有URL的条目 {len(ps)}')
        for x in ps[:3]:
            print(f'   [{x["article_type"]}] {x["title"][:40]}  URL数={len(x["urls"])}')
