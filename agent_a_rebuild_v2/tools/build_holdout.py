"""
用 12月1日/2日 真实简报作标准答案，抓原文建"无回声验收集"。

背景：此前所有评测集都在 few-shot 语料库里，生成时会检索到本篇标准答案（回声）。
这两份简报是真实成品、不在 corpus 里，只用作验收，不导入 few-shot。

用法：python tools/build_holdout.py
输出：data/cache/holdout_set.json  [{id, date, no, title, url, source, article_type, content, gold_summary}]
"""
import json
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backend.crawler import fetch_article  # noqa: E402
from backend.source_resolver import normalize_source  # noqa: E402

ITEMS = BASE / "data" / "cache" / "ground_truth_items.json"
OUT = BASE / "data" / "cache" / "holdout_set.json"

# 简报正文开头的信源表述 → 推断 article_type / source
COMMENT_MARKS = ("刊文称", "发表评论性文章称", "评述")
PLATFORM_PREFIX = ("头条号", "微信公众号", "网易号")


def infer_meta(body: str, title: str):
    """从简报正文的『据…』句式推断来源与文体"""
    m = re.match(r"^据(.+?)(报道|刊文称|发表评论性文章称|发文称|等媒体报道)", body)
    raw_src = m.group(1) if m else ""
    verb = m.group(2) if m else ""
    is_comment = verb in ("刊文称", "发表评论性文章称") or "评述" in title
    art_type = "评述类" if is_comment else "报道类"
    # 归一化媒体名
    src = raw_src
    try:
        n = normalize_source(raw_src, title)
        if n:
            src = n
    except Exception:
        pass
    return art_type, src


def main():
    items = json.loads(ITEMS.read_text(encoding="utf-8"))
    out = []
    for i, it in enumerate(items, 1):
        url = it.get("url", "")
        body = it.get("body", "")
        title = it.get("title", "")
        art_type, src = infer_meta(body, title)
        rec = {
            "id": f"{it['date']}-{it['no']}",
            "date": it["date"],
            "no": it["no"],
            "title": title,
            "url": url,
            "source_raw": src,
            "article_type": art_type,
            "gold_summary": body,
            "content": "",
            "fetch_ok": False,
        }
        if url:
            try:
                r = fetch_article(url)
                if isinstance(r, dict):
                    c = (r.get("content") or "").strip()
                    if len(c) >= 200:
                        rec["content"] = c
                        rec["fetch_ok"] = True
                        # 抓到的标题更准
                        if r.get("title"):
                            rec["crawled_title"] = r["title"]
            except Exception as e:
                rec["fetch_err"] = f"{type(e).__name__}: {str(e)[:80]}"
            time.sleep(0.8)
        out.append(rec)
        print(f"[{i}/{len(items)}] {it['date']}-{it['no']} {'OK ' if rec['fetch_ok'] else 'FAIL'} "
              f"{len(rec['content'])}字 {title[:30]}")

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for x in out if x["fetch_ok"])
    print(f"\n抓取成功 {ok}/{len(out)} -> {OUT}")


if __name__ == "__main__":
    main()
