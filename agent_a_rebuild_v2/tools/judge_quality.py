"""
用千问做内容质量判据（不用人工、不用笨的片段匹配）。

判三件事：
1. 专家/负责人表态，有没有写出核心意思
2. 有没有空泛占位句（位置对但内容空）
3. 关键事实（人物/机构/数字）有没有错

用法：python tools/judge_quality.py
输出：data/cache/quality_judge.json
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

dashscope.api_key = DASHSCOPE_API_KEY

RESULT = BASE / "data" / "cache" / "holdout_full_result.json"
HOLDOUT = BASE / "data" / "cache" / "holdout_set.json"
OUT = BASE / "data" / "cache" / "quality_judge.json"

PROMPT = """你是新闻简报审校专家。下面有三份材料：原文、编辑写的标准简报、AI 生成的摘要。

【原文】
{content}

【编辑的标准简报】
{gold}

【AI 生成的摘要】
{gen}

请判断三件事，只答 JSON：

1. `missing_views`：编辑简报里出现的"专家/负责人/机构表态"（谁认为、谁表示、谁建议了什么），AI 摘要里有没有写出**核心意思**。
   - 意思对就行，用词不同不算丢失
   - 只写"专家建议…"却不说什么建议 = 丢失
   - 全部写出返回 []

2. `vague_sentences`：AI 摘要里有没有"占位空话"——位置像判断句，但没说出具体内容。
   例："并给出了具体建议"（不说是什么建议）、"致力于服务地方发展"、"唯有…才能…"
   没有返回 []

3. `fact_errors`：AI 摘要里有没有原文和简报都没有的事实错误（编造的人名/机构/数字）。
   没有返回 []

输出格式（严格 JSON，不要其他文字）：
{{"missing_views": [{{"who": "谁", "what": "编辑写的核心意思"}}], "vague_sentences": ["空话原文"], "fact_errors": ["错误内容"]}}"""


def judge_one(item, src):
    prompt = PROMPT.format(content=src[:3000], gold=item["gold"], gen=item["gen"])
    try:
        r = dashscope.Generation.call(
            model=QWEN_MODEL, messages=[{"role": "user", "content": prompt}],
            result_format="message", temperature=QWEN_TEMPERATURE, timeout=120)
        if r.status_code != 200:
            return {"id": item["id"], "error": f"status={r.status_code}"}
        txt = r.output.choices[0].message.content
        m = re.search(r"\{.*\}", txt, re.S)
        if not m:
            return {"id": item["id"], "error": "no json"}
        d = json.loads(m.group(0))
        return {"id": item["id"], "article_type": item["article_type"],
                "title": item["title"][:40],
                "missing_views": d.get("missing_views", []),
                "vague_sentences": d.get("vague_sentences", []),
                "fact_errors": d.get("fact_errors", [])}
    except Exception as e:
        return {"id": item["id"], "error": f"{type(e).__name__}: {str(e)[:60]}"}


def main():
    results = json.loads(RESULT.read_text(encoding="utf-8"))
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    src = {x["id"]: x.get("content", "") for x in hold}

    out = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(judge_one, it, src.get(it["id"], "")) for it in results]
        for i, f in enumerate(futs, 1):
            r = f.result()
            out.append(r)
            flag = ""
            if r.get("error"):
                flag = " ⚠️" + r["error"]
            elif r["missing_views"]:
                flag = f" 漏表态{len(r['missing_views'])}"
            elif r["vague_sentences"]:
                flag = f" 空话{len(r['vague_sentences'])}"
            print(f"[{i}/{len(futs)}] {r['id']}{flag}")

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    errs = [x["id"] for x in out if x.get("error")]
    print(f"\n失败: {errs if errs else '无'}")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
