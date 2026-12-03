"""
走样检测器（评测用，不进生产代码）：对照原文，查摘要里三类"表述走样"。
判事实不判好坏——只查字符串/数字在不在原文，不做语义打分。

三类：
1. 补年份：摘要出现「20XX年M月D日」，原文没有这个完整日期串
2. 换动词+数字：摘要「动词+数字+量词名词」（如"新增25.6万个岗位"），原文无此组合
3. 主语张冠李戴：摘要「文章/报告/白皮书指出/认为/显示」，原文无该主语+表态

用法：python tools/check_walkaway.py --a verify3_base.json --b verify3_fix.json
"""
import argparse
import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"

DATE_RE = re.compile(r'(20\d\d)年(\d{1,2})月(\d{1,2})日')
# 动词+数字+量词+名词（抓"新增25.6万个就业岗位""归集了7200余家单位"这类）
VN_RE = re.compile(r'([\u4e00-\u9fa5]{2,4}?)([0-9]+(?:\.[0-9]+)?)(万|亿|余|多)?(?:个|家|名|人|项|条|所|份)')
# 主语+表态（文章/报告/白皮书/数据 指出/认为/显示/表明）
# 不含「称」——「据XX发表评论性文章称」是合法来源表述，编辑标准里大量使用（实测误伤 10/30）
SUBJ_RE = re.compile(r'(文章|报告|白皮书|数据|材料|该文|原文)(指出|认为|显示|表明|强调|表示)')


def check(summary, source):
    hits = []
    s, c = summary or '', source or ''
    # 1 补年份
    for m in DATE_RE.finditer(s):
        full = m.group(0)
        if full not in c:
            # 原文若有「M月D日」但年份是摘要补的 → 走样
            md = f"{int(m.group(2))}月{int(m.group(3))}日"
            if md in c:
                hits.append(f"补年份:{full}(原文仅{md})")
            else:
                hits.append(f"造日期:{full}")
    # 2 换动词+数字：摘要的"动词+数字"组合原文没有
    for m in VN_RE.finditer(s):
        verb, num, unit = m.group(1), m.group(2), m.group(3) or ''
        if num not in c:
            hits.append(f"造数字:{verb}{num}{unit}")
            continue
        # 数字在，但动词+数字这个组合不在 → 疑似换动词
        combo = verb + num
        if combo not in c:
            # 放宽：原文有任意"数字"紧邻同量词，动词不同也算走样；只报不判死
            hits.append(f"换动词:{verb}{num}{unit}")
    # 3 主语张冠李戴
    for m in SUBJ_RE.finditer(s):
        combo = m.group(1) + m.group(2)
        if combo not in c:
            hits.append(f"主语走样:{combo}")
    return list(dict.fromkeys(hits))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--b", required=True)
    args = ap.parse_args()
    A = {x["id"]: x for x in json.loads((CACHE / args.a).read_text(encoding="utf-8"))}
    B = {x["id"]: x for x in json.loads((CACHE / args.b).read_text(encoding="utf-8"))}
    ta = tb = 0
    for iid in sorted(set(A) & set(B)):
        a, b = A[iid], B[iid]
        ha = check(a.get("gen", ""), a.get("content", ""))
        hb = check(b.get("gen", ""), b.get("content", ""))
        ta += len(ha)
        tb += len(hb)
        if ha or hb:
            print(f"{iid}: A={ha} | B={hb}")
    print(f"\n合计：A组 {ta} 处 / B组 {tb} 处")


if __name__ == "__main__":
    main()
