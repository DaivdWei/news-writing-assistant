#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_summary_corpus.py —— 阶段A：把 examples_cache.json 的「现成摘要 + 原文链接」
配成 (原文正文, 摘要) 成对语料，供后续分析「摘要到底怎样从原文里长出来」。

为什么需要它：
  项目里 951 条素材每条都带「现成摘要 + 原文链接」，但本地没有原文正文。
  要对比「摘要 ↔ 原文」，得先把原文抓回来。本脚本就是干这个。

用法（在你自己电脑的 backend 运行环境里执行）：
  cd agent_a_rebuild_v2
  python tools/build_summary_corpus.py                 # 全量抓取（自动增量续跑）
  python tools/build_summary_corpus.py --dry-run       # 只统计分布，不抓网络
  python tools/build_summary_corpus.py --limit 20      # 只抓前 20 条做调试
  python tools/build_summary_corpus.py --workers 4     # 提高并发（默认 3）

特性：
  - 抓取复用 backend/crawler.py 的 fetch_article（头条官方API/SSR、各媒体专属选择器、
    搜狗快照兜底、可选 Playwright 渲染），与生成系统用的是同一套抓取能力。
  - 增量续跑：已抓过的 url 自动跳过；中断后重跑不重复抓。
  - 每 50 条原子落盘一次（先写 .tmp 再 os.replace），中断不丢已抓数据。
  - 死链 / 解析失败记为 skipped，附原因，但不影响整体。
"""
import argparse
import datetime
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

# 把项目根（agent_a_rebuild_v2）加入导入路径，使 backend.* 可导入
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.config import EXAMPLES_CACHE, CACHE_DIR  # noqa: E402

# 从 summary 文本里提取第一个 http(s) 链接（原文链接嵌在 summary 末尾）
URL_RE = re.compile(r'https?://[^\s）)】\]\"\'<>]+')


def extract_url(summary: str):
    if not summary:
        return None
    m = URL_RE.search(summary)
    return m.group(0) if m else None


def load_cache_entries():
    d = json.load(open(EXAMPLES_CACHE, encoding="utf-8"))
    return d.get("entries", []) if isinstance(d, dict) else d


def build_manifest(entries):
    """把缓存条目整理成 (idx, title, source, article_type, summary, url) 清单。"""
    items = []
    for idx, e in enumerate(entries):
        s = e.get("summary", "") or ""
        items.append({
            "idx": idx,
            "title": e.get("title", ""),
            "source": e.get("source", ""),
            "article_type": e.get("article_type", ""),
            "summary": s,
            "url": extract_url(s),
        })
    return items


def dry_run(items):
    """只统计分布，不抓网络；同时写出不含正文的 manifest 供核对。"""
    hosts = Counter()
    types = Counter()
    no_url = 0
    for it in items:
        if it["url"]:
            hosts[urlparse(it["url"]).netloc] += 1
            types[it["article_type"]] += 1
        else:
            no_url += 1
    print(f"总条目: {len(items)}")
    print(f"有链接: {len(items) - no_url}   无链接: {no_url}")
    print(f"article_type 分布: {dict(types)}")
    print("链接域名 top12:")
    for h, c in hosts.most_common(12):
        print(f"  {h}: {c}")
    man_path = os.path.join(str(CACHE_DIR), "summary_corpus_manifest.json")
    json.dump({"total": len(items), "items": items},
              open(man_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"manifest（清单，不含正文）已写: {man_path}")


def fetch_one(item):
    """抓取单条原文；异常/失败都优雅返回，不抛出。"""
    try:
        from backend.crawler import fetch_article  # 延迟导入，dry-run 不需要
    except Exception as ex:
        return item, None, f"import_error:{ex}"
    url = item["url"]
    try:
        art = fetch_article(url, timeout=12)
    except Exception as ex:
        return item, None, f"exception:{ex}"
    if not art or not art.get("content"):
        return item, None, "fetch_returned_none"
    return item, {
        "fetched_title": art.get("title", ""),
        "fetched_source": art.get("source", ""),
        "publish_time": art.get("publish_time", ""),
        "content": art.get("content", ""),
    }, "ok"


def run_full(items, out_path, workers, limit):
    # —— 增量续跑：加载已有结果，跳过已抓 url ——
    done = {}      # url -> record
    skipped = []
    if os.path.exists(out_path):
        try:
            old = json.load(open(out_path, encoding="utf-8"))
            for e in old.get("entries", []):
                if e.get("url"):
                    done[e["url"]] = e
            skipped = old.get("skipped_list", [])
            print(f"续跑：检测到已有 {len(done)} 条成功、{len(skipped)} 条失败，自动跳过")
        except Exception:
            print("已有输出文件读取失败，将重新全量抓取")

    todo = [it for it in items if it["url"] and it["url"] not in done]
    if limit:
        todo = todo[:limit]
    total = len(todo)
    print(f"待抓取: {total}   并发: {workers}")

    def flush():
        out = {
            "built_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "total": len(items),
            "fetched": len(done),
            "skipped": len(skipped),
            "entries": list(done.values()),
            "skipped_list": skipped,
        }
        tmp = out_path + ".tmp"
        json.dump(out, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, out_path)  # 原子替换，避免半截文件

    flush_every = 50
    done_count = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch_one, it) for it in todo]
        for fut in as_completed(futs):
            item, art, status = fut.result()
            done_count += 1
            if status == "ok" and art:
                done[item["url"]] = {
                    "idx": item["idx"],
                    "title": item["title"],
                    "source": item["source"],
                    "article_type": item["article_type"],
                    "url": item["url"],
                    "summary": item["summary"],
                    "fetched_title": art["fetched_title"],
                    "fetched_source": art["fetched_source"],
                    "publish_time": art["publish_time"],
                    "content": art["content"],
                }
            else:
                skipped.append({
                    "idx": item["idx"], "title": item["title"],
                    "source": item["source"], "url": item["url"], "reason": status,
                })
            if done_count % flush_every == 0 or done_count == total:
                flush()
                print(f"  进度 {done_count}/{total}  成功 {len(done)}  失败 {len(skipped)}")

    flush()
    print(f"\n完成：成功 {len(done)}  失败 {len(skipped)}")
    print(f"输出: {out_path}")
    rc = Counter(s["reason"] for s in skipped)
    if rc:
        print("失败原因分布:", dict(rc))


def main():
    ap = argparse.ArgumentParser(description="构建 (原文, 摘要) 成对语料")
    ap.add_argument("--cache", default=str(EXAMPLES_CACHE), help="examples_cache.json 路径")
    ap.add_argument("--out", default=os.path.join(str(CACHE_DIR), "summary_corpus.json"),
                    help="输出语料路径")
    ap.add_argument("--workers", type=int, default=3, help="并发抓取线程数")
    ap.add_argument("--limit", type=int, default=0, help="仅抓取前 N 条（调试）")
    ap.add_argument("--dry-run", action="store_true", help="只统计分布，不抓网络")
    args = ap.parse_args()

    entries = load_cache_entries()
    items = build_manifest(entries)
    if args.dry_run:
        dry_run(items)
    else:
        run_full(items, args.out, args.workers, args.limit)


if __name__ == "__main__":
    main()
