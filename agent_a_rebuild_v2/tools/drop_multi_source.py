"""剔除多源合并稿（2026-12-04）。

## 为什么剔除

用户明确：**"多源稿是编辑后期整合的，系统只会遇到单源稿"**。

我们的评测集和 few-shot 语料里混着一批"一条摘要里写了两件事、各标一个来源"的稿子。
它们带来两个污染：

1. **评测污染**：gold 是两条新闻合写的，而系统只拿到第一条原文。
   系统永远写不出第二条，会被判"漏信息"——**这是假问题**。
   标本 v4-061：gold 里有"头条号'中国劳动保障报'报道：失业率5.2%"，
   而原文只有南方+那一篇，根本没有"失业率"三个字。
   曾据此误判为"系统编造统计口径"，实际是 gold 混了两个来源。

2. **few-shot 污染**：309 条多源稿作为范例，会教模型"一条摘要塞两个来源"，
   而系统实际拿不到第二源。学了一个用不上的写法。

## 怎么识别

**主判据**：摘要里出现 ≥2 个「据XX报道/刊文称/发表评论性文章称/发文称」。

**辅助判据**（防漏）：标题里有「；」分隔两件事，且标题很长（>40 字）。

**为什么只看摘要、不看原文**：
多源合并是**编辑后期做的**，原文本身是单篇——所以原文里不会有第二个来源标记。
判据必须落在 gold 上。

## 用法

    # 先看会删多少（不写盘）
    python tools/drop_multi_source.py --dry-run

    # 真删
    python tools/drop_multi_source.py

    # 只处理某个文件
    python tools/drop_multi_source.py --target data/cache/eval_v4/set_report.json
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 「据XX报道/刊文称/发表评论性文章称/发文称」
_SRC_PAT = re.compile(r'据[^，。]{2,26}?(?:报道|刊文称|发表评论性文章称|发文称)')


def src_count(summary: str) -> int:
    return len(_SRC_PAT.findall(summary or ''))


def is_multi_source(item: dict) -> bool:
    """判断一条是否多源合并稿。

    判据一（主）：摘要里 ≥2 个来源表述。
    判据二（辅）：标题含「；」且长度 > 40 字——一题两稿的典型形态。
    """
    sum_text = item.get('gold_summary') or item.get('summary') or ''
    if src_count(sum_text) >= 2:
        return True
    title = item.get('title') or ''
    if '；' in title and len(title) > 40:
        return True
    return False


def process_file(path: Path, dry_run: bool, mark_only: bool = False) -> tuple:
    """处理单个 json（list 或 {'entries': [...]}）。

    mark_only=True 时**不删**，只给多源稿加 `multi_source: True` 标记。
    为什么需要这个模式：难例集只有 30 条，删掉 11 条会腰斩样本量——
    留着并打标，评测时按标记跳过即可，文件本身完整可查。

    返回 (原始条数, 保留条数, 剔除或标记的id列表)。
    """
    data = json.loads(path.read_text(encoding='utf-8'))
    is_wrapped = isinstance(data, dict) and 'entries' in data
    items = data['entries'] if is_wrapped else data
    if not isinstance(items, list):
        return 0, 0, []

    kept, dropped = [], []
    for it in items:
        if not isinstance(it, dict):
            kept.append(it)
            continue
        if is_multi_source(it):
            dropped.append(it.get('id') or it.get('url') or '?')
            if mark_only:
                it['multi_source'] = True
                kept.append(it)
        else:
            it.pop('multi_source', None)
            kept.append(it)

    if not dry_run and dropped:
        # 备份一次，绝不静默覆盖
        bak = path.with_suffix(path.suffix + '.bak-multisrc')
        if not bak.exists():
            shutil.copy2(path, bak)
        final = kept if not mark_only else items
        if is_wrapped:
            data['entries'] = final
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        else:
            path.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding='utf-8')
    return len(items), len(kept), dropped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true', help='只统计，不写盘')
    ap.add_argument('--target', action='append', default=None,
                    help='只处理指定文件（可多次）；不传则处理默认清单')
    ap.add_argument('--mark-only', action='append', default=None,
                    help='这些文件只打 multi_source 标记、不删（可多次）。'
                         '难例集用这个——样本量小，删了会腰斩')
    args = ap.parse_args()

    if args.target:
        targets = [Path(t) if Path(t).is_absolute() else ROOT / t for t in args.target]
    else:
        targets = [
            ROOT / 'data' / 'corpus' / 'corpus.json',
            ROOT / 'data' / 'cache' / 'eval_v4' / 'set_report.json',
            ROOT / 'data' / 'cache' / 'eval_v4' / 'set_hard.json',
        ]
    mark_targets = set()
    if args.mark_only:
        for t in args.mark_only:
            p = Path(t) if Path(t).is_absolute() else ROOT / t
            mark_targets.add(str(p.resolve()))

    total_dropped = 0
    for p in targets:
        if not p.exists():
            print(f'跳过（不存在）: {p}')
            continue
        _mark = str(p.resolve()) in mark_targets
        before, after, dropped = process_file(p, args.dry_run, mark_only=_mark)
        total_dropped += len(dropped)
        if _mark:
            mark = '[预览·打标]' if args.dry_run else '[已打标]'
            print(f'{mark} {p.name}: {before} 条不变，标记 {len(dropped)} 条多源稿')
        else:
            mark = '[预览]' if args.dry_run else '[已删]'
            print(f'{mark} {p.name}: {before} → {after} 条（剔除 {len(dropped)} 条多源稿）')
        if dropped and len(dropped) <= 20:
            print(f'        id: {dropped}')

    print()
    print(f'合计剔除 {total_dropped} 条')
    if args.dry_run:
        print('（这是预览，未写盘。去掉 --dry-run 才会真删，删前自动备份 .bak-multisrc）')
    else:
        print('提示：few-shot 索引缓存需要重建才会生效：')
        print('      python -c "import sys;sys.path.insert(0,\'.\');from backend.fewshot import build_index;build_index()"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
