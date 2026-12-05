"""按 URL 重算 source_raw（2026-12-04）。

## 为什么必须做

生成流程里：
    news_source = article_data.get('source', '未知来源')   # generator.py:2120
**直接用传进来的 source 字段，从不看 URL。**

而 `source_raw` 是当初抓取时存下的值，有一批是错的：
- v4-070：存「中国政府网」，实际 URL 是 edu.sc.gov.cn（四川省教育厅）
- v4-074：存「蔡东海」（网页编辑名），实际是 cn.chinadaily.com.cn（中国日报网）

12-03 修的 `detect_media_source()` 本身是对的，**但因为流程不用它，修复一直没生效**。

## 做法

对每条有 url 的条目，调用 `detect_media_source(url)` 重算；
**只在「新判定明确、且与旧值不同」时替换**，并记录变更，便于人工复核。

## 安全原则

1. **默认 dry-run**，只看不写
2. 写盘前自动备份 `.bak-srcfix`
3. **不动 gold、不动正文**，只改 source_raw
4. **疑似人名的旧值单独列出来**（2~4 个汉字、无媒体特征）——这类最可能是记者名

## 用法

    python tools/fix_source_by_url.py --dry-run
    python tools/fix_source_by_url.py
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.source_resolver import detect_media_source  # noqa: E402

# 平台前缀——detect 返回这类值时不该覆盖人工标注的媒体名
_PLATFORM_PREFIX = ('头条号', '微信公众号', '网易号')

# 疑似人名：2~4 个纯汉字，且不含媒体常用字
_MEDIA_CHARS = set('报网台社局频道刊视听媒讯讯')


def _is_bare_domain(s: str) -> bool:
    """判断一个值是不是裸域名（如 m.yunnan.cn / www.zaobao.com）。

    为什么单独成函数：这个判据要在两处用——
    ① 判断旧值是不是裸域名（需要修）
    ② 判断 detect 的返回值是不是裸域名（不可用，必须挡掉）
    """
    s = (s or '').strip()
    return bool(re.fullmatch(r'[a-z0-9][a-z0-9.\-]*\.[a-z]{2,6}(\.[a-z]{2})?', s, re.I))


def is_multi_person(s: str) -> bool:
    """判断 source 是不是「逗号分隔的多人名」（2026-12-05 加）。

    实测来源：语料库 7 条 source_raw 存的是「潘圆,宁迪,王国强」「王聪聪,孟佩佩」
    ——抓取时把作者字段当成了来源，URL 全是 s.cyol.com（中国青年报）。

    判据：用逗号/顿号切开后 ≥2 段，且每段都是 2~4 个纯汉字（可带"实习生/记者"后缀）。
    """
    s = (s or '').strip()
    if not s:
        return False
    parts = [p.strip() for p in re.split(r'[，,、]', s) if p.strip()]
    if len(parts) < 2:
        return False
    for p in parts:
        if not (re.fullmatch(r'[\u4e00-\u9fa5]{2,4}', p)
                or re.fullmatch(r'[\u4e00-\u9fa5]{2,4}(实习生|记者|通讯员)', p)):
            return False
    return True


def looks_like_person_name(s: str) -> bool:
    """判断 source_raw 是不是一个记者名（而不是媒体名）。

    典型错误值：「蔡东海」。特征是纯 2~4 汉字、无任何媒体标识字。
    """
    s = (s or '').strip()
    if not re.fullmatch(r'[\u4e00-\u9fa5]{2,4}', s):
        return False
    return not (set(s) & _MEDIA_CHARS)


def should_replace(old: str, new: str) -> tuple:
    """判断「旧值 → 新值」该不该替换。返回 (是否替换, 原因)。

    ## 🔴 为什么不能无脑替换（2026-12-04 踩到的坑）

    第一版工具对每条都做 `detect_media_source(url)` 覆盖，dry-run 出来是：
        头条号"中国兰州网"  →  今日头条
    这是**严重退化**——把「具体媒体账号」降级成「平台名」，
    等于把消息来源从中国兰州网变成了"今日头条"，读者再也看不出是哪家媒体。

    根因：`source_raw` / `source` 是**人工标注的细粒度值**
    （「头条号"中国兰州网"」= 平台 + 账号名），
    而 `detect_media_source(url)` 只能给出**域名级的媒体名**（今日头条的域名就是 toutiao.com）。
    **两个粒度不同，粗粒度不能覆盖细粒度。**

    ## 只在三种情况下替换（都是"旧值明显错"）

    1. **旧值是疑似人名**（「蔡东海」）——最典型的错误
    2. **旧值是裸域名**（「m.yunnan.cn」）——抓取没解析出来
    3. **旧值带「电子报」后缀**（「光明日报电子报」）——编辑从不这么写
    4. **旧值是明确的中央/地方错配**（「中国政府网」但 URL 是 edu.sc.gov.cn）

    其余情况一律保留人工标注。
    """
    old = (old or '').strip()

    # 0) 新判定本身是裸域名 → 说明域名表里没配，不可用（2026-12-04）
    # 实测 v4-070：detect 对 edu.sc.gov.cn 返回的就是「edu.sc.gov.cn」自己，
    # 拿它替换「中国政府网」会让值更糟（从错的媒体名变成域名）。
    # detect_media_source 的兜底行为就是"查不到返回裸域名"，这里必须挡掉。
    if _is_bare_domain(new):
        return False, ''

    # 1) 疑似人名（单个 / 逗号分隔的多人）
    if is_multi_person(old):
        return True, '旧值是多人名（作者字段被当成来源）'
    if looks_like_person_name(old):
        return True, '旧值是疑似人名'

    # 2) 裸域名
    if _is_bare_domain(old):
        return True, '旧值是裸域名'

    # 3) 带「电子报」后缀
    if old.endswith('电子报') or '电子报' in old:
        return True, '旧值带「电子报」后缀'

    # 4) 政府域名错配：旧值说中国政府网，但 URL 不是 www.gov.cn
    if '中国政府网' in old and new != '中国政府网':
        return True, '中央/地方网站错配'

    # 其余：保留人工标注（含平台+账号名的细粒度值）
    return False, ''


def fix_file(path: Path, dry_run: bool):
    data = json.loads(path.read_text(encoding='utf-8'))
    is_wrapped = isinstance(data, dict) and 'entries' in data
    items = data['entries'] if is_wrapped else data
    if not isinstance(items, list):
        return []

    changes = []
    kept = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        url = (it.get('url') or '').strip()
        old = (it.get('source_raw') or it.get('source') or '').strip()
        if not url:
            continue
        new = detect_media_source(url)
        if not new or new == old:
            continue
        ok, why = should_replace(old, new)
        if not ok:
            kept += 1
            continue
        changes.append({
            'id': it.get('id') or url,
            'old': old,
            'new': new,
            'url': url[:70],
            'why': why,
            'person_name': looks_like_person_name(old),
        })
        if not dry_run:
            if 'source_raw' in it:
                it['source_raw'] = new
            if 'source' in it:
                it['source'] = new

    if not dry_run and changes:
        bak = path.with_suffix(path.suffix + '.bak-srcfix')
        if not bak.exists():
            shutil.copy2(path, bak)
        if is_wrapped:
            data['entries'] = items
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        else:
            path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
    return changes, kept


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--target', action='append', default=None)
    args = ap.parse_args()

    if args.target:
        targets = [Path(t) if Path(t).is_absolute() else ROOT / t for t in args.target]
    else:
        targets = [
            ROOT / 'data' / 'corpus' / 'corpus.json',
            ROOT / 'data' / 'cache' / 'eval_v4' / 'set_report.json',
            ROOT / 'data' / 'cache' / 'eval_v4' / 'set_hard.json',
        ]

    total = 0
    persons = []
    for p in targets:
        if not p.exists():
            print(f'跳过（不存在）: {p}')
            continue
        ch, kept = fix_file(p, args.dry_run)
        total += len(ch)
        mark = '[预览]' if args.dry_run else '[已改]'
        print(f'{mark} {p.name}: 改 {len(ch)} 处，保留人工标注 {kept} 处')
        for c in ch[:15]:
            flag = ' 👤' if c['person_name'] else ''
            print(f"    {c['id']}: {c['old']!r} → {c['new']!r}（{c['why']}）{flag}")
        if len(ch) > 15:
            print(f'    …还有 {len(ch) - 15} 处')
        persons += [c for c in ch if c['person_name']]

    print()
    print(f'合计 {total} 处待改/已改')
    if persons:
        print(f'⚠️ 其中 {len(persons)} 处旧值是疑似人名（最可能把记者/编辑当媒体）：')
        for c in persons[:10]:
            print(f"    {c['id']}: {c['old']} → {c['new']}")
    if args.dry_run:
        print('\n（预览，未写盘。去掉 --dry-run 才真改，改前备份 .bak-srcfix）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
