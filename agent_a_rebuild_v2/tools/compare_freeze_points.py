"""
冻结池双组抽取清单一致性比对工具（只读，不改清单）

用途：A/B 两组独立抽取同一批 30 篇，本脚本量它们的分歧点——
分歧处正是规范没说清或抽取者判断差异的地方，供主 Agent 逐条裁决。

重要口径（遵守 docs/执行方案与护栏.md）：
- 数字只用来"定位可疑条目"，不把条数/倍数当质量结论。
- 类型标签和原文片段不参与比对（规范 L7/L63/L115），只比"事实陈述"列。
- 比对用句子级语义近似，不做机械字符串匹配；输出分歧清单交人工读原文裁决。

用法：
    python tools/compare_freeze_points.py
"""
import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PTS_DIR = BASE / "data" / "cache" / "freeze_points"
CORPUS = BASE / "data" / "corpus" / "corpus.json"


def parse_file(p: Path):
    """解析一个清单文件 -> {id: [事实陈述, ...]}"""
    out = {}
    cur = None
    for line in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^###\s+id=(\d+)", line)
        if m:
            cur = int(m.group(1))
            out.setdefault(cur, [])
            continue
        m = re.match(r"^p\d+\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*(.*)$", line)
        if m and cur is not None:
            statement = m.group(2).strip()
            if statement:
                out[cur].append(statement)
    return out


def norm(s: str) -> str:
    """归一化：去标点/空格，便于近似比对"""
    return re.sub(r"[\s，。、；：\"'『』「」（）()《》\[\]—\-]", "", s)


def char_bigrams(s: str):
    s = norm(s)
    return set(s[i:i+2] for i in range(len(s) - 1)) if len(s) > 1 else {s}


def coverage(a_line: str, b_lines):
    """A 的一条陈述在 B 里有无近似对应（字符 2-gram Jaccard）"""
    ga = char_bigrams(a_line)
    if not ga:
        return None, 0.0
    best, score = None, 0.0
    for bl in b_lines:
        gb = char_bigrams(bl)
        j = len(ga & gb) / len(ga | gb) if (ga | gb) else 0.0
        if j > score:
            best, score = bl, j
    return best, score


def main():
    files = sorted(PTS_DIR.glob("*.md")) if PTS_DIR.exists() else []
    if not files:
        print("没有找到清单文件：", PTS_DIR)
        return
    groups = {}
    for f in files:
        name = f.stem  # a_b1 / b_b2 / ...
        groups[name] = parse_file(f)
        print(f"读取 {name}: {len(groups[name])} 篇")

    # 按批合并：a_b1 + a_b2 + a_b3 -> A；b_* -> B
    merged = {"A": {}, "B": {}}
    for name, data in groups.items():
        g = name.split("_")[0].upper()
        merged.setdefault(g, {})
        for aid, lines in data.items():
            merged[g].setdefault(aid, []).extend(lines)

    ids = sorted(set(merged.get("A", {})) | set(merged.get("B", {})))
    print(f"\n合并后篇数: A={len(merged.get('A',{}))} B={len(merged.get('B',{}))} 并集={len(ids)}")

    divergent = []
    for aid in ids:
        a_lines = merged.get("A", {}).get(aid, [])
        b_lines = merged.get("B", {}).get(aid, [])
        # A 中有、B 中找不到近似对应的条目
        a_only = []
        for al in a_lines:
            _, sc = coverage(al, b_lines)
            if sc < 0.45:
                a_only.append(al)
        # B 中有、A 中找不到近似对应的条目
        b_only = []
        for bl in b_lines:
            _, sc = coverage(bl, a_lines)
            if sc < 0.45:
                b_only.append(bl)
        if a_only or b_only:
            divergent.append((aid, a_lines, b_lines, a_only, b_only))

    print(f"\n存在分歧的篇数: {len(divergent)} （以下只定位，需人工读原文裁决）")
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    cmap = {x["id"]: x for x in corpus.get("entries", [])}
    for aid, a_lines, b_lines, a_only, b_only in divergent:
        title = cmap.get(aid, {}).get("title", "")
        print(f"\n=== id={aid} {title} ===")
        print(f"  A {len(a_lines)}条 / B {len(b_lines)}条")
        for x in a_only[:8]:
            print(f"  [A独有] {x}")
        for x in b_only[:8]:
            print(f"  [B独有] {x}")


if __name__ == "__main__":
    main()
