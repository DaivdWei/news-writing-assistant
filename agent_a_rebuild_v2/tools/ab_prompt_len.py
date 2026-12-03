"""
A/B 实验：完整提示词（11493字） vs 精简提示词（~2000字）

核心假设：1.1万字规则把模型压垮，它只能抓最显眼的东西（人名/数字），
反而漏掉专家表态和机制。精简指令能让它抓重点。

用法：python tools/ab_prompt_len.py
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import dashscope  # noqa: E402
from backend.config import DASHSCOPE_API_KEY, QWEN_MODEL, QWEN_TEMPERATURE  # noqa: E402
from backend.generator import QwenClient  # noqa: E402
from backend.summary_spec_loader import load_summary_spec  # noqa: E402

dashscope.api_key = DASHSCOPE_API_KEY

HOLDOUT = BASE / "data" / "cache" / "holdout_set.json"
BASE_RESULT = BASE / "data" / "cache" / "holdout_full_result.json"
JUDGE = BASE / "data" / "cache" / "quality_judge.json"
OUT = BASE / "data" / "cache" / "ab_prompt_len.json"

# 精简提示词：只保留最核心的几条
SLIM = """请把下面这篇新闻压缩成一条约 {target} 字的简报摘要。

写作要求：
1. 开头写「据XX报道」，XX 是原文标注的媒体（如"头条号「XX」""XX日报"）
2. 说清三件事：**这件事是什么**（谁、何时、在哪、做了什么）、**关键做法或机制是什么**（具体怎么做，用原文的叫法）、**谁表了什么态**（专家/负责人/机构的核心判断，要写明是谁说的、说了什么）
3. 专家表态和机制做法是摘要的价值所在，**不能只写"专家建议…""取得了成效"这类空话**
4. 一段式，不换行，不要小标题
5. 只写原文有的事实，不编造

原文：
{content}"""


def gen_slim(it, target):
    prompt = SLIM.format(target=target, content=it["content"][:3000])
    try:
        r = dashscope.Generation.call(
            model=QWEN_MODEL, messages=[{"role": "user", "content": prompt}],
            result_format="message", temperature=QWEN_TEMPERATURE, timeout=150)
        if r.status_code != 200:
            return {"id": it["id"], "slim": "", "error": f"status={r.status_code}"}
        return {"id": it["id"], "slim": r.output.choices[0].message.content.strip(),
                "prompt_len": len(prompt)}
    except Exception as e:
        return {"id": it["id"], "slim": "", "error": f"{type(e).__name__}"}


JUDGE_PROMPT = """你是新闻简报审校专家。下面有：原文、编辑的标准简报、AI 生成的摘要。

【原文】
{content}

【编辑的标准简报】
{gold}

【AI 生成的摘要】
{gen}

判断：编辑简报里出现的"专家/负责人/机构表态"（谁认为、谁表示、谁建议了什么），AI 摘要有没有写出**核心意思**？
- 意思对就行，用词不同不算丢
- 只写"专家建议…"不说具体建议什么 = 丢失

只答 JSON：
{{"missing": [{{"who": "谁", "what": "核心意思"}}], "vague": ["空话原文"], "ok": true/false}}"""


def judge(it, gen):
    p = JUDGE_PROMPT.format(content=it["content"][:2500], gold=it["gold_summary"], gen=gen)
    try:
        r = dashscope.Generation.call(
            model=QWEN_MODEL, messages=[{"role": "user", "content": p}],
            result_format="message", temperature=QWEN_TEMPERATURE, timeout=120)
        txt = r.output.choices[0].message.content
        m = re.search(r"\{.*\}", txt, re.S)
        if not m:
            return {"error": "no json"}
        d = json.loads(m.group(0))
        return {"missing": d.get("missing", []), "vague": d.get("vague", [])}
    except Exception as e:
        return {"error": type(e).__name__}


def main():
    hold = {x["id"]: x for x in json.loads(HOLDOUT.read_text(encoding="utf-8"))}
    base = {x["id"]: x for x in json.loads(BASE_RESULT.read_text(encoding="utf-8"))}
    judged = {x["id"]: x for x in json.loads(JUDGE.read_text(encoding="utf-8"))}

    # 只挑"当前漏了专家表态"的篇目来测——这些才是要救的
    targets = [i for i, v in judged.items() if v.get("missing_views")]
    print(f"当前漏表态的篇目: {len(targets)} 篇，全部用来测\n")

    out = []
    def work(aid):
        it = hold[aid]
        target = max(150, min(320, len(it["gold_summary"])))
        s = gen_slim(it, target)
        if s.get("error"):
            return {"id": aid, "error": s["error"]}
        j = judge(it, s["slim"])
        return {"id": aid, "article_type": it["article_type"],
                "gold": it["gold_summary"],
                "baseline": base[aid]["gen"],
                "base_missing": judged[aid].get("missing_views", []),
                "slim": s["slim"],
                "slim_prompt_len": s.get("prompt_len", 0),
                "slim_missing": j.get("missing", []),
                "slim_vague": j.get("vague", [])}

    with ThreadPoolExecutor(max_workers=4) as ex:
        for i, r in enumerate(ex.map(work, targets), 1):
            out.append(r)
            if r.get("error"):
                print(f"[{i}/{len(targets)}] {r['id']} ⚠️{r['error']}")
            else:
                b, s = len(r["base_missing"]), len(r["slim_missing"])
                mark = "✅改善" if s < b else ("=持平" if s == b else "❌变差")
                print(f"[{i}/{len(targets)}] {r['id']:9} 基线漏{b} → 精简漏{s} {mark}")

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    ok = [x for x in out if not x.get("error")]
    better = sum(1 for x in ok if len(x["slim_missing"]) < len(x["base_missing"]))
    worse = sum(1 for x in ok if len(x["slim_missing"]) > len(x["base_missing"]))
    same = len(ok) - better - worse
    print(f"\n=== 汇总（{len(ok)} 篇有效）===")
    print(f"精简版更好: {better} 篇")
    print(f"持平: {same} 篇")
    print(f"变差: {worse} 篇")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
