"""
阶段4 对照实验：验证「先锁定新闻眼再写」能否改善摘要取舍。

设计（遵守护栏3/5）：
- 只在调参范围外做小样本对照，用冻结池的 5 篇（不用于改提示词的调参）。
- A 版 = 现有提示词；B 版 = 现有提示词 + 新闻眼前置段。
- 两版同样温度、同样输入，唯一差别是那一段。
- 输出落盘，人工读，不自动判定"哪版好"。

用法：python tools/exp_news_eye.py
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import dashscope  # noqa: E402
from backend.config import DASHSCOPE_API_KEY, QWEN_MODEL, QWEN_TEMPERATURE  # noqa: E402
from backend.generator import QwenClient  # noqa: E402
from backend.summary_spec_loader import load_summary_spec  # noqa: E402

dashscope.api_key = DASHSCOPE_API_KEY

# 选 5 篇：报道3 + 评述2，覆盖不同长度
TEST_IDS = [3060, 1185, 760, 3010, 3160]

NEWS_EYE_BLOCK = """
## 【动笔前第一步·必须先想清楚】

在写摘要之前，先用一句话锁定**这篇新闻的新闻眼**：读者最需要知道的那件事是什么？
然后按这个标准逐条筛选：**每条候选信息自问「它是否支撑这句话」**——
支撑的写进去；不支撑的（哪怕它是原文里的事实、哪怕它看起来挺具体）压成一句概括或直接不写。
个案只有在它本身就是新闻眼、或删掉就让判断悬空时才写。
锁定之后再动笔。

"""


def call(prompt, temperature=QWEN_TEMPERATURE):
    r = dashscope.Generation.call(
        model=QWEN_MODEL,
        messages=[{"role": "user", "content": prompt}],
        result_format="message",
        temperature=temperature,
        timeout=120,
    )
    if r.status_code != 200:
        return None, f"{r.status_code}:{getattr(r, 'message', '')}"
    return r.output.choices[0].message.content, ""


def main():
    corpus = json.loads((BASE / "data" / "corpus" / "corpus.json").read_text(encoding="utf-8"))
    cmap = {x["id"]: x for x in corpus["entries"]}
    spec = load_summary_spec()

    results = []
    for aid in TEST_IDS:
        x = cmap[aid]
        art_type = x.get("article_type", "报道类")
        # 用系统真实的提示词构建（material=原文，is_points=False）
        # 用真实来源（从 url 推断媒体名），不用"未知来源"——这是上次实验的致命缺陷
        raw_src = x.get("source", "") or ""
        real_src = raw_src
        try:
            from backend.source_resolver import normalize_source
            _n = normalize_source(raw_src, x.get("title", ""))
            if _n:
                real_src = _n
        except Exception:
            pass
        base_prompt = QwenClient._build_summary_prompt(
            x["content"], "", "", real_src, art_type,
            "", 500,
            article_title=x.get("title", ""), is_points=False,
            format_spec="", url=x.get("url", ""), summary_spec=spec,
            raw_content=x["content"],
        )
        p_a = base_prompt
        # B 版：把新闻眼段插到提示词最前面（在第一个 ## 之后）
        idx = base_prompt.find("\n##")
        p_b = (base_prompt[:idx] + "\n" + NEWS_EYE_BLOCK + base_prompt[idx:]
               if idx > 0 else NEWS_EYE_BLOCK + base_prompt)

        t_a, e_a = call(p_a)
        t_b, e_b = call(p_b)
        results.append({
            "real_source": real_src,
            "id": aid,
            "title": x.get("title", ""),
            "article_type": art_type,
            "editor_summary": x.get("summary", ""),
            "A_current": t_a, "A_err": e_a,
            "B_news_eye": t_b, "B_err": e_b,
        })
        print(f"{aid} 完成 A={len(t_a or '')}字 B={len(t_b or '')}字 {e_a}{e_b}")

    out = BASE / "data" / "cache" / "exp_news_eye_result.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n落盘 -> {out}")


if __name__ == "__main__":
    main()
