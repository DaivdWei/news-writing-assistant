"""
生成冻结池最终清单（定稿地基）

规则（依据 docs/执行方案与护栏.md + 红队核查结论）：
1. 以 A 组为底——红队抽查判 A 更忠实（漏句/缺字/数字错配已在 A 组定点修补）。
2. B 组独有且回原文确属"独立事实"的，补入；仅粒度差异（同事实合/拆）不补，避免重复。
3. 锚不可用条目（freeze_excluded_ids.json）仍保留清单，但标注 excluded=True，评测时跳过。
4. 类型与原文片段为辅助标注，不进评测比对。

输出：data/cache/freeze_points_final.json
    {"items": [{"id":..,"title":..,"article_type":..,"excluded":bool,"points":[{n,type,statement,fragment}]}],
     "meta": {...}}

用法：python tools/build_freeze_final.py
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
from compare_freeze_points import parse_file, char_bigrams  # noqa: E402

PTS = BASE / "data" / "cache" / "freeze_points"
CORPUS = BASE / "data" / "corpus" / "corpus.json"
EXCLUDED = BASE / "data" / "cache" / "freeze_excluded_ids.json"
OUT = BASE / "data" / "cache" / "freeze_points_final.json"

SIM_THRESHOLD = 0.45  # 近似视为同一事实的阈值（仅用于去重判断）


def load_group(prefix):
    merged = {}
    for f in sorted(PTS.glob(f"{prefix}_*.md")):
        for aid, lines in parse_file(f).items():
            merged.setdefault(aid, []).extend(lines)
    return merged


def parse_detail(path: Path):
    """解析为 {id: [(type, statement, fragment)]}"""
    out, cur = {}, None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^###\s+id=(\d+)", line)
        if m:
            cur = int(m.group(1))
            out.setdefault(cur, [])
            continue
        m = re.match(r"^p\d+\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*(.*)$", line)
        if m and cur is not None:
            out[cur].append((m.group(1).strip(), m.group(2).strip(), m.group(3).strip()))
    return out


def sim(a, b):
    ga, gb = char_bigrams(a), char_bigrams(b)
    return len(ga & gb) / len(ga | gb) if (ga | gb) else 0.0


def main():
    detail_a = {}
    for f in sorted(PTS.glob("a_*.md")):
        for aid, triples in parse_detail(f).items():
            detail_a.setdefault(aid, []).extend(triples)
    detail_b = {}
    for f in sorted(PTS.glob("b_*.md")):
        for aid, triples in parse_detail(f).items():
            detail_b.setdefault(aid, []).extend(triples)

    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    cmap = {x["id"]: x for x in corpus.get("entries", [])}
    excluded_ids = {x["id"] for x in json.loads(EXCLUDED.read_text(encoding="utf-8"))["ids"]}

    # 语义过滤结果（judge_added Agent 逐条判定 + 主 Agent 裁决 1926 展望句保留）
    judge_path = BASE / "data" / "cache" / "_judge_added_result_final.json"
    dropped = set()
    if judge_path.exists():
        for x in json.loads(judge_path.read_text(encoding="utf-8"))["drop"]:
            dropped.add((x["id"], x["statement"]))

    items = []
    for aid in sorted(set(detail_a) | set(detail_b)):
        base = detail_a.get(aid, [])
        other = detail_b.get(aid, [])
        points = [{"type": t, "statement": s, "fragment": f}
                  for (t, s, f) in base if (aid, s) not in dropped]
        for i, p in enumerate(points):
            p["n"] = i + 1
        # B 独有且确属独立事实的补入（保守策略，2026-12-02 修订）
        # 教训：初版只查"片段在原文出现就补"，结果 1475 补进 18 条评论腔/鸡汤句
        # （"市场周期是残酷的""360行哪一行都能干出精彩人生"），是假阳性。
        # 改为三条同时满足才补：①与 A 全部条目近似度 < 阈值（真·独有）
        #                      ②片段 ≥10 字且在原文连续出现（防幻觉/防摘抄短词）
        #                      ③不是纯评价/口号式短句（长度≥12 且非以引号套语为主）
        added = 0
        for t, s, f in other:
            best = max([sim(s, p["statement"]) for p in points] or [0])
            if best >= SIM_THRESHOLD:
                continue
            content = cmap.get(aid, {}).get("content", "")
            frag = (f or "").strip(" 　")
            if len(frag) < 10 or frag[:10] not in content:
                continue
            if len(s) < 12:
                continue
            if (aid, s) in dropped:
                continue
            points.append({"n": len(points) + 1, "type": t, "statement": s,
                           "fragment": f, "added_from": "B"})
            added += 1
        items.append({
            "id": aid,
            "title": cmap.get(aid, {}).get("title", ""),
            "article_type": cmap.get(aid, {}).get("article_type", ""),
            "excluded": aid in excluded_ids,
            "points": points,
            "stats": {"a_points": len(base), "b_only_added": added, "final": len(points)},
        })

    OUT.write_text(json.dumps({"items": items, "meta": {
        "生成日期": "2026-12-02",
        "规则": "A组为底，B组独有且原文可验证的独立事实补入；粒度差异不补",
        "排除条目": sorted(excluded_ids),
        "总篇数": len(items),
        "评测口径": "只查漏不比条数；类型与片段不进比对（规范 L7/L63/L115）",
    }}, ensure_ascii=False, indent=1), encoding="utf-8")

    total = sum(len(i["points"]) for i in items)
    print(f"生成 {OUT}")
    print(f"篇数 {len(items)}，总条目 {total}，其中 B 补入 {sum(i['stats']['b_only_added'] for i in items)} 条")
    print(f"排除条目: {sorted(excluded_ids)}")


if __name__ == "__main__":
    main()
