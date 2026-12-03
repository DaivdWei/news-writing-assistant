"""
抽第三批全新验证集：排除 holdout(60) + fresh(32)，与两批都零重叠。
 screened: 有原文>600字、未乱码、报道/评述各半。
"""
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CORPUS = BASE / "data" / "corpus" / "corpus.json"
CACHE = BASE / "data" / "cache"
OUT = CACHE / "verify3_set.json"

N_REPORT, N_COMMENT = 18, 12


def hkey(s):
    return hashlib.md5((s or "").encode("utf-8")).hexdigest()


def main():
    d = json.loads(CORPUS.read_text(encoding="utf-8"))
    used = set()
    for fn in ("holdout_set.json", "fresh_test_set.json"):
        for x in json.loads((CACHE / fn).read_text(encoding="utf-8")):
            if x.get("url"):
                used.add(hkey(x["url"]))
            if x.get("gold_summary"):
                used.add(hkey(x["gold_summary"][:30]))
            if x.get("summary"):
                used.add(hkey(x["summary"][:30]))

    cand = []
    for x in d["entries"]:
        c = x.get("content") or ""
        s = x.get("summary") or ""
        if len(c) < 600 or x.get("garbled"):
            continue
        if hkey(x.get("url")) in used or hkey(s[:30]) in used:
            continue
        cand.append(x)

    rep = sorted([x for x in cand if x.get("article_type") == "报道类"],
                 key=lambda x: hkey(x.get("url") or x.get("title")))
    com = sorted([x for x in cand if x.get("article_type") == "评述类"],
                 key=lambda x: hkey(x.get("url") or x.get("title")))
    picks = rep[:N_REPORT] + com[:N_COMMENT]
    out = []
    for x in picks:
        out.append({
            "id": f"v3-{len(out)+1:02d}",
            "title": x.get("title") or "",
            "article_type": x.get("article_type") or "报道类",
            "source_raw": x.get("source") or "",
            "url": x.get("url") or "",
            "content": x["content"],
            "gold_summary": x.get("summary") or "",
        })
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"候选池 报道{len(rep)} 评述{len(com)}；抽出 {len(out)} 篇")
    for x in out[:6]:
        print(f"  [{x['id']}] {x['article_type']} {len(x['content'])}字 | {x['title'][:40]}")


if __name__ == "__main__":
    main()
