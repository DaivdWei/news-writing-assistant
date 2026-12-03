"""
路径B 三臂对照实验：拆清"换范本池"和"删反向指令"各自的功劳。

按蓝队建议做归因拆分：
- B1 = 只换范本池（用长句/密度池的范例，提示词用修改后版本=已删反向指令？）
  ⚠️ 注意：反向指令已删且无法在运行时回滚，所以采用如下拆分：
  - A0 = 现状（已删反向指令 + 原 few-shot 池）  ← 作为新基线
  - B1 = 已删反向指令 + 长句池范例
  若要严格拆归因需回滚代码，此处采用更实用的做法：
  - A0 用当前代码（反向指令已删）
  - B1 同一代码，仅把 few-shot 范例换成密度池样本
  两者差异 = 范本池的净贡献。

输出落盘，人工盲评，不用相似度当结论。
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import dashscope  # noqa: E402
from backend.config import DASHSCOPE_API_KEY, QWEN_MODEL, QWEN_TEMPERATURE  # noqa: E402
from backend.generator import QwenClient  # noqa: E402
from backend.summary_spec_loader import load_summary_spec  # noqa: E402
from backend.fewshot import _tokenize, get_index, format_fewshot_block  # noqa: E402
from collections import Counter, defaultdict  # noqa: E402

dashscope.api_key = DASHSCOPE_API_KEY

# 12 篇（调参池 + 关键病案），含 1185 这个主锚点
IDS = [1185, 3060, 3010, 3160, 760, 231, 321, 784, 1999, 1437, 1884, 3010]


def load_dense_pool():
    """构建密度池：2-3句、句均>=60、130-260字、原文>=400字、非目录型"""
    corpus = json.loads((BASE / "data" / "corpus" / "corpus.json").read_text(encoding="utf-8"))
    entries = [x for x in corpus["entries"] if x.get("summary") and x.get("content")]
    pool = []
    for x in entries:
        s, c = x["summary"], x["content"]
        ss = [z for z in re.split(r"(?<=[。！？])", s) if z.strip()]
        if not (2 <= len(ss) <= 3):
            continue
        avg = len(s) / len(ss)
        if avg < 60 or not (130 <= len(s) <= 260):
            continue
        # content 闸门（蓝队/红队共识）
        if len(c) < 400:
            continue
        head = c[:800]
        if head.count("版") > 8 or "尊敬的读者" in head or "阅读付费" in head:
            continue
        # 多来源拼接排除
        if len(re.findall(r"据[^，。]{2,20}(?:报道|称|刊文)", s)) >= 2:
            continue
        pool.append({"title": x.get("title", ""), "summary": s, "source": x.get("source", ""),
                     "article_type": x.get("article_type", ""), "content_excerpt": c[:220]})
    return pool


def retrieve_from_pool(content, pool, article_type, top_k=3):
    """在给定池内做 TF-IDF 近似检索（复用 fewshot 的 tokenize/索引思路，简化版）"""
    qt = Counter(_tokenize(content[:1500]))
    if not qt:
        return []
    scored = []
    for doc in pool:
        dt = Counter(_tokenize((doc["title"] or "") + " " + (doc["content_excerpt"] or "")))
        if not dt:
            continue
        # 简易余弦+jaccard
        inter = sum(min(qt[t], dt[t]) for t in qt if t in dt)
        if inter == 0:
            continue
        # 同类型加权
        bonus = 1.5 if doc["article_type"] == article_type else 1.0
        scored.append((inter * bonus, doc))
    scored.sort(key=lambda x: -x[0])
    return [d for _, d in scored[:top_k]]


def call(prompt):
    r = dashscope.Generation.call(
        model=QWEN_MODEL,
        messages=[{"role": "user", "content": prompt}],
        result_format="message", temperature=QWEN_TEMPERATURE, timeout=120)
    if r.status_code != 200:
        return None, f"{r.status_code}:{getattr(r,'message','')}"
    return r.output.choices[0].message.content, ""


def main():
    corpus = json.loads((BASE / "data" / "corpus" / "corpus.json").read_text(encoding="utf-8"))
    cmap = {x["id"]: x for x in corpus["entries"]}
    spec = load_summary_spec()
    pool = load_dense_pool()
    print(f"密度池: {len(pool)} 条（报道 {sum(1 for p in pool if p['article_type']=='报道类')} / 评述 {sum(1 for p in pool if p['article_type']=='评述类')}）")

    results = []
    for aid in IDS:
        x = cmap[aid]
        art = x.get("article_type", "报道类")
        raw_src = x.get("source", "") or ""
        real_src = raw_src
        try:
            from backend.source_resolver import normalize_source
            _n = normalize_source(raw_src, x.get("title", ""))
            if _n:
                real_src = _n
        except Exception:
            pass

        # A0：当前代码（反向指令已删）+ 系统默认 few-shot
        p_a = QwenClient._build_summary_prompt(
            x["content"], "", "", real_src, art, "", 500,
            article_title=x.get("title", ""), is_points=False,
            format_spec="", url=x.get("url", ""), summary_spec=spec,
            raw_content=x["content"],
            exclude_urls={x.get("url", "")}, exclude_titles={x.get("title", "")},
        )
        # B1：同代码，但把 few-shot 块替换为密度池范例
        p_b = QwenClient._build_summary_prompt(
            x["content"], "", "", real_src, art, "", 500,
            article_title=x.get("title", ""), is_points=False,
            format_spec="", url=x.get("url", ""), summary_spec=spec,
            raw_content=x["content"],
            exclude_urls={x.get("url", "")}, exclude_titles={x.get("title", "")},
        )
        # 替换 few-shot 块
        marker = "\n## 四、真实简报范例"
        if marker in p_b:
            start = p_b.find(marker)
            # 找下一个 ## 节
            nxt = p_b.find("\n## ", start + 5)
            end = nxt if nxt > 0 else len(p_b)
            picked = retrieve_from_pool(x["content"], pool, art, 3)
            newblock = (marker + "\n" +
                        format_fewshot_block(picked) +
                        "\n【地位说明】上面的类型要求与规则是**主干**；这些范例是**参照**，"
                        "重点看它们**怎么用长句把多个事实装在一起**。\n")
            p_b = p_b[:start] + newblock + p_b[end:]

        t_a, e_a = call(p_a)
        t_b, e_b = call(p_b)
        results.append({"id": aid, "title": x.get("title", ""), "article_type": art,
                        "editor_summary": x.get("summary", ""),
                        "A0_current": t_a, "A0_err": e_a,
                        "B1_densepool": t_b, "B1_err": e_b})
        print(f"  {aid} A0={len(t_a or '')}字 B1={len(t_b or '')}字 {e_a}{e_b}")

    out = BASE / "data" / "cache" / "exp_densepool.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n落盘 -> {out}")


if __name__ == "__main__":
    main()
