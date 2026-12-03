"""
可靠的成对比较判据（2026-12-02，按调研方案落地的轻量版）

为什么换掉旧判据：
- 旧："让模型说缺了什么" = 开放召回，模型要自己发明"应该有什么"，
  于是把没读懂的、原文没有的也补成"缺失"。实测 12 篇里 8 篇假阳性。
- 新："先定必留清单，再判覆盖到哪一档" = 给定候选的判别，
  答案空间封闭（写到/只写空话/没写/原文没有），模型编不出来。

核心设计：
1. 从原文抽 8-12 条必留要点（强制覆盖：谁表态 / 什么机制 / 关键数字），缓存复用
2. 判 A/B 各自覆盖到哪一档（封闭三选）
3. 判有无原文不支持的话
4. 给 A/B/TIE
5. 换序再判一次，只认两次一致的胜负（不一致记 tie）

用法：python tools/judge_pairwise.py --a 旧.json --b 新.json
"""
import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import dashscope  # noqa: E402
from backend.config import DASHSCOPE_API_KEY, QWEN_MODEL  # noqa: E402

dashscope.api_key = DASHSCOPE_API_KEY
CACHE_DIR = BASE / "data" / "cache"

# ── 第一步：从原文抽必留要点（每条文章只做一次，缓存复用）──
EXTRACT_PROMPT = """下面是新闻原文。请抽出 **8-12 条"这条简报必须保留的要点"**。

**必须覆盖这三类**（每类至少 2 条）：
- **谁表了什么态**：专家/负责人/机构的明确判断（写明是谁、说了什么）
- **什么机制/做法**：具体怎么做的，用原文里的叫法（如"双聘共享""1131机制""训赛一体"）
- **关键事实/数字**：能支撑结论的那几个，不是全部数字

只抽这三类里**真正决定这篇新闻价值**的，不要求全。
不要抽：出席名单、程序性流程、背景铺陈、地点门牌号。

严格只返回 JSON 数组：
["要点1", "要点2", ...]

原文：
{content}"""

# ── 第二步：判覆盖（换序调用两次）──
JUDGE_PROMPT = """你是新闻简报审校。下面有：原文要点清单、两份摘要（A 和 B）。

【必留要点】
{points}

【摘要 A】
{a}

【摘要 B】
{b}

请判断：

1. 每条必留要点，A 和 B 各自写到什么程度？
   - "full" = 写出了核心内容
   - "vague" = 提到了但只有空话（如"专家建议…"却不说建议什么、"取得了成效"）
   - "none" = 完全没提
   - "skipped" = 只覆盖要点清单里没列入的枝节

2. A 或 B 有没有原文不支持的内容（编造、歪曲）？

3. **综合来看，哪一份更像一份合格的新闻简报摘要？**

   ⚠️ **铁律：写得多不等于写得好。**
   - 如果一份摘要写得更长、信息更多，但**没有比另一份多写出任何必留要点**，那么长的这份**不加分**，判 TIE 或判短的那份赢。
   - 判断标准只看：**必留要点覆盖了多少**（full 的数量），以及**有没有空话/编造**。
   - 决不能用"信息更丰富""更详细""内容更充实"作为判胜理由。

严格只返回 JSON：
{{"cover": {{"A": ["full","vague","none",...], "B": ["full","vague","none",...]}},
  "fabrication": {{"A": [], "B": []}},
  "winner": "A" | "B" | "TIE"}}"""


def _call(prompt, timeout=120):
    r = dashscope.Generation.call(
        model=QWEN_MODEL, messages=[{"role": "user", "content": prompt}],
        result_format="message", temperature=0.01, timeout=timeout)
    if r.status_code != 200:
        return None
    return r.output.choices[0].message.content


def _parse_json(txt, kind="obj"):
    if not txt:
        return None
    pat = r"\[.*\]" if kind == "arr" else r"\{.*\}"
    m = re.search(pat, txt, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def get_points(aid, content):
    """抽必留要点，缓存复用（同一篇文章只抽一次）"""
    cache = CACHE_DIR / "judge_points.json"
    data = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    if aid in data:
        return data[aid]
    pts = _parse_json(_call(EXTRACT_PROMPT.format(content=content[:3000])), "arr") or []
    data[aid] = pts
    cache.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return pts


def judge_one(aid, content, ta, tb):
    """换序判两次，只认一致胜负"""
    pts = get_points(aid, content)
    if not pts:
        return {"id": aid, "error": "no points"}
    plist = "\n".join(f"{i+1}. {p}" for i, p in enumerate(pts))

    j1 = _parse_json(_call(JUDGE_PROMPT.format(points=plist, a=ta, b=tb)))
    j2 = _parse_json(_call(JUDGE_PROMPT.format(points=plist, a=tb, b=ta)))  # 换序

    if not j1 or not j2:
        return {"id": aid, "error": "judge failed", "points": pts}

    # 第二次是换序的，要把 A/B 换回来
    w1 = j1.get("winner", "TIE")
    w2_raw = j2.get("winner", "TIE")
    w2 = {"A": "B", "B": "A", "TIE": "TIE"}.get(w2_raw, "TIE")

    final = w1 if w1 == w2 else "TIE"

    def cov(j, who):
        c = (j.get("cover") or {}).get(who) or []
        return {"full": c.count("full"), "vague": c.count("vague"), "none": c.count("none")}

    return {
        "id": aid, "final": final,
        "order1": {"winner": w1, "A": cov(j1, "A"), "B": cov(j1, "B")},
        "order2": {"winner": w2_raw},
        "points": len(pts),
        "fabrication": {"A": (j1.get("fabrication") or {}).get("A", []),
                        "B": (j1.get("fabrication") or {}).get("B", [])},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True, help="基线结果 json（如 holdout_old_result.json）")
    ap.add_argument("--b", required=True, help="新结果 json")
    ap.add_argument("--out", default="pairwise_result.json")
    ap.add_argument("--set", default="holdout_set.json",
                    help="原文样本集文件名（默认 holdout_set.json；verify3 用 verify3_set.json）")
    args = ap.parse_args()

    hold = {x["id"]: x for x in json.loads(
        (CACHE_DIR / args.set).read_text(encoding="utf-8"))}
    A = {x["id"]: x["gen"] for x in json.loads(Path(args.a).read_text(encoding="utf-8"))}
    B = {x["id"]: x["gen"] for x in json.loads(Path(args.b).read_text(encoding="utf-8"))}
    ids = [i for i in A if i in B and i in hold]
    print(f"配对比较 {len(ids)} 篇（每篇判 2 次，含换序）\n")

    out = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(judge_one, i, hold[i]["content"], A[i], B[i]) for i in ids]
        for n, f in enumerate(futs, 1):
            r = f.result()
            out.append(r)
            if r.get("error"):
                print(f"[{n}/{len(ids)}] {r['id']} ⚠️{r['error']}")
            else:
                m = {"A": "旧版胜", "B": "新版胜", "TIE": "打平"}[r["final"]]
                print(f"[{n}/{len(ids)}] {r['id']:9} {m}  "
                      f"(序1判{r['order1']['winner']} 序2判{ {'A':'B','B':'A','TIE':'TIE'}[r['order2']['winner']] })")

    (CACHE_DIR / args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    ok = [x for x in out if not x.get("error")]
    winB = sum(1 for x in ok if x["final"] == "B")
    winA = sum(1 for x in ok if x["final"] == "A")
    tie = sum(1 for x in ok if x["final"] == "TIE")
    print(f"\n=== 结论（{len(ok)} 篇有效）===")
    print(f"新版更好: {winB}")
    print(f"旧版更好: {winA}")
    print(f"打平/两次不一致: {tie}")


if __name__ == "__main__":
    main()
