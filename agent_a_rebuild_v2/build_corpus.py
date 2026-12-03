#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""构建全量语料库：data/corpus/corpus.json（2330 条 原文→标准摘要 对）。

数据来源（均为已提取好的 JSON，不再依赖原始 docx 是否还在磁盘上）：
  · _crawl_std.json  —— 3238 条标准简报条目，其中 2330 条成功回抓到原文
  · _std_items.json  —— 3260 条标准简报条目（原始，3260 条中约 908 条无原文）

为什么要建库（2026-11-30）：
  旧的前端「语料」页只读 data/examples/ 那 41 份 docx 提取的 951 条，
  而真正全量的 2330 条（带原文，可做 few-shot 范例）没进系统。
  本脚本把全量语料固化成一个正式数据文件，供：
    ① 前端语料页展示（不再只有 900 来条）
    ② 动态 few-shot 检索（检索同题材的真实标准摘要当范例）

用法：python build_corpus.py
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from backend.config import CORPUS_FILE, CORPUS_DIR  # noqa: E402

SRC_CRAWL = BASE / "_crawl_std.json"
SRC_ITEMS = BASE / "_std_items.json"


def clean_std_summary(body: str) -> str:
    """清洗标准摘要正文：去掉转发标记、结尾 URL 行、压缩空白。

    标准简报条目形如：
        （转发317条）据中国青年报报道，……正文……
        https://news.cyol.com/xxx.html
    few-shot 只需要中间那段「据…报道，……」。
    """
    s = (body or '').strip()
    s = re.sub(r'^（?转?发[^））]{0,12}条?）?', '', s)
    s = re.sub(r'^（?相关转发[^））]{0,12}）?', '', s)
    # 去掉尾部 URL 行
    lines = [ln.strip() for ln in s.split('\n') if ln.strip()]
    lines = [ln for ln in lines if not ln.lower().startswith('http')]
    s = '\n'.join(lines).strip()
    # 标题与正文之间可能有多余空行，压成单换行
    s = re.sub(r'\n{2,}', '\n', s)
    return s


def classify(body: str) -> str:
    """按标准摘要的来源表述判断类型：刊文/评述 → 评述类，其余 → 报道类。"""
    if re.search(r'据[^，。\n]{1,30}?(?:刊文称|发表评论性文章称|评述)', body or ''):
        return '评述类'
    return '报道类'


# 抓取噪声：整行删除
_NOISE_LINES = re.compile(
    r'^\s*(?:原标题|视频加载中|图片由.{0,10}(?:生成|提供|拍摄)|点击查看|扫描二维码|'
    r'责任编辑|本文来自|本文系|免责声明|更多精彩|扫码|关注.{0,8}公众号|'
    r'原标题[:：]|来源[:：]\s*[\u4e00-\u9fa5A-Za-z]{2,12}\s*$)'
)


def clean_content(content: str) -> str:
    """清洗回抓原文里的噪声行（这些原文是早期抓的，没经过后来改进的清洗）。"""
    if not content:
        return ''
    kept = []
    for ln in content.split('\n'):
        s = ln.strip()
        if not s:
            continue
        if _NOISE_LINES.search(s):
            continue
        kept.append(s)
    return '\n'.join(kept).strip()


def is_garbled(text: str) -> bool:
    """判断是否乱码（老报纸 GBK 解码失败 / 抓到错误页）。"""
    if not text:
        return False
    if '\ufffd' in text:
        return True
    cjk = len(re.findall(r'[\u4e00-\u9fa5]', text))
    other = len(re.findall(r'[^\u4e00-\u9fa5\s]', text))
    if other == 0:
        return False
    # 中文占比过低 = 乱码；错误页（大量英文）也归为乱码
    return cjk / (cjk + other) < 0.55


def main():
    if not SRC_CRAWL.exists():
        print(f'❌ 缺少 {SRC_CRAWL.name}')
        return 1

    crawl = json.loads(SRC_CRAWL.read_text(encoding='utf-8'))
    items = json.loads(SRC_ITEMS.read_text(encoding='utf-8')) if SRC_ITEMS.exists() else []

    # 以 crawl 为主表：它带 orig_* 原文字段
    by_url = {}
    for x in items:
        u = (x.get('url') or '').strip()
        if u:
            by_url[u] = x

    entries = []
    seen_keys = set()
    n_garbled = 0
    for x in crawl:
        content = (x.get('orig_content') or '').strip()
        body = clean_std_summary(x.get('body', ''))
        title = (x.get('title') or '').strip()
        url = (x.get('url') or '').strip()
        key = url or f"{x.get('file')}|{x.get('no')}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        # 乱码原文（老报纸 GBK / 抓到错误页）不参与 few-shot 检索，但仍入库供展示
        garbled = is_garbled(content)
        if garbled:
            n_garbled += 1
            content = ''
        else:
            content = clean_content(content)
        # 伪来源清洗（2026-12-01）：语料里的 orig_source 常是记者署名而非媒体名
        # （'工人日报-中工网记者'、'新华社记者 陈柱佐'、'本报记者 张三'）。
        # 这不影响 few-shot（format_fewshot_block 不输出 source），但会影响前端列表展示、
        # 以及将来做"按来源统计"时失真。改在**源头**而不是回改 4123 条已有数据。
        _raw_src = (x.get('orig_source') or '').strip() or ''
        try:
            from backend.source_resolver import clean_pseudo_source
            source = clean_pseudo_source(_raw_src)
        except Exception:
            source = _raw_src
        entries.append({
            'id': len(entries),
            'title': title,
            'summary': body,
            'content': content,
            'source': source,
            'article_type': classify(body),
            'url': url,
            'file': x.get('file', ''),
            'no': x.get('no', 0),
            'has_content': bool(content),
            'garbled': garbled,
            'summary_len': len(re.sub(r'[^\u4e00-\u9fa5]', '', body)),
            'content_len': len(re.sub(r'[^\u4e00-\u9fa5]', '', content)),
        })

    # 补充：_std_items 里 crawl 没覆盖到的（无原文的条目也入库，供前端展示）
    covered = {(e['file'], e['no']) for e in entries}
    for x in items:
        key = (x.get('file'), x.get('no'))
        if key in covered:
            continue
        body = clean_std_summary(x.get('body', ''))
        if not body:
            continue
        entries.append({
            'id': len(entries),
            'title': (x.get('title') or '').strip(),
            'summary': body,
            'content': '',
            'source': '',
            'article_type': classify(body),
            'url': (x.get('url') or '').strip(),
            'file': x.get('file', ''),
            'no': x.get('no', 0),
            'has_content': False,
            'garbled': False,
            'summary_len': len(re.sub(r'[^\u4e00-\u9fa5]', '', body)),
            'content_len': 0,
        })

    # 补充：examples_cache（data/examples/ 那 41 份 docx 提取的 951 条）——
    # 这批与 _std_items 的 296 份 docx 无交集，是用户另外投喂的范文，一并入库。
    try:
        from backend.stores import load_json
        from backend.config import EXAMPLES_CACHE
        legacy = load_json(EXAMPLES_CACHE, default={})
        have_url = {e['url'] for e in entries if e.get('url')}
        have_title = {e['title'] for e in entries if e.get('title')}
        n_legacy = 0
        for e in legacy.get('entries', []):
            title = (e.get('title') or '').strip()
            if not title or title in have_title:
                continue
            body = clean_std_summary(e.get('summary', ''))
            if not body:
                continue
            entries.append({
                'id': len(entries),
                'title': title,
                'summary': body,
                'content': '',
                'source': (e.get('source') or '').strip(),
                'article_type': classify(body),
                'url': (e.get('url') or '').strip(),
                'file': e.get('file', ''),
                'no': 0,
                'has_content': False,
                'garbled': False,
                'summary_len': len(re.sub(r'[^\u4e00-\u9fa5]', '', body)),
                'content_len': 0,
            })
            have_title.add(title)
            n_legacy += 1
        print(f'   已合并旧范文库 {n_legacy} 条')
    except Exception as ex:
        print(f'   ⚠️ 合并旧范文库失败：{ex}')

    n_cont = sum(1 for e in entries if e['has_content'])
    n_rep = sum(1 for e in entries if e['article_type'] == '报道类')
    n_com = len(entries) - n_rep

    CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    CORPUS_FILE.write_text(json.dumps({
        'built_at': '2026-11-30',
        'total': len(entries),
        'with_content': n_cont,
        'garbled_skipped': n_garbled,
        'report_count': n_rep,
        'comment_count': n_com,
        'entries': entries,
    }, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'✅ 语料库已建：{CORPUS_FILE}')
    print(f'   总条目 {len(entries)} 条（带原文 {n_cont} 条，剔除乱码 {n_garbled} 条）')
    print(f'   报道类 {n_rep} / 评述类 {n_com}')
    print(f'   文件大小 {CORPUS_FILE.stat().st_size / 1024 / 1024:.2f} MB')
    return 0


if __name__ == '__main__':
    sys.exit(main())
