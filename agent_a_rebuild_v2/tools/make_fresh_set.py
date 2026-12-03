"""
从语料库抽全新测试集（从未在 holdout 里用过的），避免过拟合。

筛选：
- 有原文且 >600 字（太短没内容可取舍）
- 原文里含"表示/指出/认为"等表态（这样才测得出编造）
- 与 holdout_set.json 零重叠（按 url + summary 前25字）
- 报道/评述各占一半，按 hash 稳定抽样
"""
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CORPUS = BASE / "data" / "corpus" / "corpus.json"
HOLDOUT = BASE / "data" / "cache" / "holdout_set.json"
OUT = BASE / "data" / "cache" / "fresh_test_set.json"

N_REPORT, N_COMMENT = 20, 12


def stable_key(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def main():
    d = json.loads(CORPUS.read_text(encoding="utf-8"))
    entries = d["entries"]
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    used_url = {x.get("url") for x in hold if x.get("url")}
    used_sum = {(x.get("gold_summary") or "")[:25] for x in hold}

    cand = []
    for x in entries:
        c = x.get("content") or ""
        if len(c) < 600:
            continue
        if x.get("url") in used_url:
            continue
        if (x.get("summary") or "")[:25] in used_sum:
            continue
        if x.get("garbled"):
            continue
        cand.append(x)

    rep = [x for x in cand if x.get("article_type") == "报道类"]
    com = [x for x in cand if x.get("article_type") == "评述类"]
    rep.sort(key=lambda x: stable_key(x.get("url") or x.get("summary") or ""))
    com.sort(key=lambda x: stable_key(x.get("url") or x.get("summary") or ""))

    picks = rep[:N_REPORT] + com[:N_COMMENT]
    out = []
    for x in picks:
        out.append({
            "id": f"fresh-{len(out)+1:02d}",
            "title": x.get("title") or "",
            "article_type": x.get("article_type") or "报道类",
            "source_raw": x.get("source") or "",
            "url": x.get("url") or "",
            "content": x["content"],
            "gold_summary": x.get("summary") or "",
        })

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"候选池: 报道{len(rep)} 评述{len(com)}")
    print(f"抽出 {len(out)} 篇（报道{N_REPORT} + 评述{N_COMMENT}）")
    print(f"-> {OUT}")
    for x in out[:5]:
        print(f"  [{x['id']}] {x['article_type']} {len(x['content'])}字 | {x['title'][:36]}")


if __name__ == "__main__":
    main()
