# -*- coding: utf-8 -*-
"""句子级「事实句 / 判断句」规则判别器（2026-12-03 建）。

用途：量化验证「评述类摘要事实多、判断少」这一现象。
不用 LLM、不装第三方包，纯正则 + 位置统计。

## 判据（设计说明）

一句话被判定为「判断句」，只要命中下面任一类（先命中先算）：

A. 规范/应然：应当|应该|必须|亟须|亟待|亟需|须(?!求)|不能|不可|不应|不宜|不得|不该
   —— 给出「应该怎样」的规范性主张。
B. 对比转折：才是|并非|而非|不是…而是…|与其…不如…|不必|未必|远非
   —— 「不是 A 而是 B」是编辑最常用的表态句式。
C. 因果断言：意味着|说明(?!书)|表明(?!身份)|折射|凸显|暴露|揭示|警示|本质|实质|
   关键在于|核心在于|问题在于|根源|由此可见|归根结底|说到底|换言之
   —— 从事实推出解释的句子。
D. 评价/态度词：真正|恰恰|无非|不过是|值得|令人|考验|标尺|底线|红线|初衷|本意|
   诚意|敬畏|误区|悖论|荒诞|治本|治标|买单|恶果|反噬|更走心|才是根本
E. 祈使/劝告：别(?:再|把|让)|莫(?:把|让)|切忌|务必|不妨

否则记为「事实句」。

已知偏差（写进文档，不掩盖）：
1. 引述他人判断（「陈相认为…应当…」）按规则算判断句——内容上确实是判断，
   但摘要作者只做了搬运。本脚本额外统计「引述型判断」占比以便区分。
2. 政策条文里的「应当」（「《办法》规定企业应当…」）会被误判为判断句。
3. 无任何标记的隐性观点（「这样的招聘会已办五年，走新更走心」）会漏判为事实句。
"""
import json
import os
import re
import statistics as st

BASE = os.path.join(os.path.dirname(__file__), '..', 'data')

JUDGE_PAT = re.compile(
    r'(?:'
    r'应当|应该|必须|亟须|亟待|亟需|须(?!求)|不能|不可|不应|不宜|不得|不该'
    r'|才是|并非|而非|未必|远非|不是[^。！？；]{0,20}?而是|与其[^。！？]{0,30}?不如'
    r'|意味着|说明(?!书)|表明(?!身份)|折射|凸显|暴露出?|揭示|警示|本质上?|实质'
    r'|关键在于|核心在于|问题在于|根源|由此可见|归根结底|归根到底|说到底|换言之|换句话说'
    r'|真正|恰恰|无非|不过是|值得|令人|考验|标尺|底线|红线|初衷|本意|诚意|敬畏'
    r'|误区|悖论|荒诞|治本|治标|买单|恶果|反噬|更走心|才是根本'
    r'|别(?:再|把|让)|莫(?:把|让)|切忌|务必|不妨'
    r')'
)
# v2：在 v1 基础上补「中文评论常用但 v1 漏掉」的构式（误差分析后加，见 docs）
JUDGE_PAT_V2 = re.compile(
    r'(?:'
    r'应当|应该|必须|亟须|亟待|亟需|不能|不可|不应|不宜|不得|不该'
    r'|才能|方能|方可|便可|唯有|只有[^。！？]{0,40}?才'
    r'|应(?=当|该|予|以|将|把|推动|加强|建立|完善|加快|尽快|避免|推动)'
    r'|(?<![供内])需(?!求|知)|需要|更要|还要|仍需'
    r'|(?<![重主需必只将想])要(?=把|落实|加大|推进|建立|完善|抓好|兜住|转变|提升|强化|坚持)'
    r'|才是|并非|而非|未必|远非|不是[^。！？；]{0,20}?而是|与其[^。！？]{0,30}?不如'
    r'|意味着|说明(?!书)|表明(?!身份)|折射|凸显|暴露出?|揭示|警示|本质上?|本质|实质'
    r'|标志着|体现出?|反映出?|释放出?|信号|正在于|在于|关键在于|核心在于|问题在于|根源'
    r'|由此可见|归根结底|归根到底|说到底|换言之|换句话说|也就是说|无非|不过是'
    r'|真正|恰恰|值得|令人|考验|标尺|底线|红线|初衷|本意|诚意|敬畏|当务之急'
    r'|误区|悖论|荒诞|治本|治标|买单|恶果|反噬|更走心|才是根本|关键支撑'
    r'|痛点|堵点|乱象|偏见|短板|瓶颈|错位|脱节|有违|背离|拷问|考题|障碍|蕴含'
    r'|何尝|为时过早|不符合|破解|更(?:隐秘|难|重要|需要|走心)'
    r'|别(?:再|把|让)|莫(?:把|让)|切忌|务必|不妨'
    r')'
)


def is_judge2(s):
    return bool(JUDGE_PAT_V2.search(s))


# 引述标记：出现在判断词之前 → 该判断是「搬运来的」
QUOTE_PAT = re.compile(r'(?:认为|表示|指出|提出|强调|坦言|直言|称|呼吁|建议|看来)')
NUM_PAT = re.compile(r'\d+(?:\.\d+)?|[一二三四五六七八九十百千万亿]{1,3}(?=[人万亿元个%％])')
ACTION_PAT = re.compile(
    r'(?:已|完成|组建|成立|发布|公布|签订|签订|收到|出具|通报|召开|印发|举行|开播|上架)'
)

SPLIT = re.compile(r'(?<=[。！？])')


def split_sentences(text):
    out = []
    for s in SPLIT.split((text or '').strip()):
        s = s.strip().strip('“”"')
        if s:
            out.append(s)
    return out


def is_judge(s):
    return bool(JUDGE_PAT.search(s))


def is_quoted_judge(s):
    m = JUDGE_PAT.search(s)
    if not m:
        return False
    return bool(QUOTE_PAT.search(s[:m.start() + 8]))


def is_numbered_fact(s):
    """带具体数字/机构动作、且无判断词 —— 最硬的「纯事实转述」"""
    return (not is_judge(s)) and bool(NUM_PAT.search(s) or ACTION_PAT.search(s))


def analyze(text):
    sents = split_sentences(text)
    n = len(sents)
    flags = [is_judge2(s) for s in sents]
    jn = sum(flags)
    pos = []
    if n >= 2:
        pos = [i / (n - 1) for i, f in enumerate(flags) if f]
    elif n == 1 and jn:
        pos = [0.0]
    return {
        'n': n,
        'judge': jn,
        'ratio': jn / n if n else 0.0,
        'flags': flags,
        'pos': pos,
        'mean_pos': st.mean(pos) if pos else None,
        'last_is_judge': bool(flags and flags[-1]),
        'first_is_judge': bool(flags and flags[0]),
        'tail_only': bool(jn and pos and min(pos) >= 0.5),
        'quoted_judge': sum(1 for s, f in zip(sents, flags) if f and is_quoted_judge(s)),
        'numbered_fact': sum(1 for s in sents if is_numbered_fact(s)),
        'chars': len(text or ''),
        'sents': sents,
    }


def pct(v, q):
    v = sorted(v)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


# ---------------- 手工标注验证集 ----------------
# 1=判断句 0=事实句。刻意塞进难点：引述型判断、含「应当」的政策转述、
# 「表示+纯数字」的引述事实、无标记隐性观点。
GOLD_CASES = [
    ('安顺市教育局已组建联合调查组，明确将依法依规妥善处置。', 0, '机构动作'),
    ('这批毕业生完成资格审查、面试、体检、政审、公示全流程。', 0, '流程事实'),
    ('从法理层面来看，招录单位应当承担缔约过失责任，赔偿信赖利益损失。', 1, '应然'),
    ('西安网特约评论员陈相认为，人才引进的诚意在于对承诺的践行。', 1, '引述型判断'),
    ('专家表示，2027年国考过审人数345万，较上年度减少26.8万。', 0, '引述但纯事实'),
    ('这一降一升，折射出考公市场正经历“去泡沫化”。', 1, '因果断言'),
    ('别再把学技术当成“没办法的选择”。', 1, '祈使劝告'),
    ('截至2025年，中国技能劳动者总量超过2.2亿人。', 0, '数字事实'),
    ('截至6月底，全市城镇新增就业4.46万人，失业人员再就业1.43万人。', 0, '数字事实'),
    ('学历是一块敲门砖，但技能才是端稳饭碗的底气。', 1, '对比转折'),
    ('面对挑战，应将就业优先战略融入“人工智能+”行动顶层设计。', 1, '应然'),
    ('招聘方给出多种解释，但始终未出具书面处理文书。', 0, '过程事实'),
    ('广州开往宁波的K210次列车把车厢布置成一个个招聘摊位。', 0, '场景事实'),
    ('这样的列车招聘会已办五年，“走新”更“走心”。', 1, '无标记隐性观点（难点）'),
    ('《通知》规定，用人单位应当为见习人员购买人身意外险。', 0, '政策条文（规则误判点）'),
]


def validate():
    ok = 0
    bad = []
    for s, y, tag in GOLD_CASES:
        p = 1 if is_judge(s) else 0
        if p == y:
            ok += 1
        else:
            bad.append((s, y, p, tag))
    return ok, len(GOLD_CASES), bad


def load_corpus():
    with open(os.path.join(BASE, 'corpus', 'corpus.json'), encoding='utf-8') as f:
        d = json.load(f)
    return [x for x in d['entries']
            if x.get('has_content') and not x.get('garbled')
            and (x.get('summary') or '').strip()]


def load_sys():
    p = os.path.join(BASE, 'cache', 'verify3_v4main.json')
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def report(name, rows, key):
    ratios = [r[key]['ratio'] for r in rows if r[key]['n']]
    if not ratios:
        print(f'{name}: 无数据')
        return
    print(f'\n### {name}  n={len(ratios)}')
    print('判断句占比: ' + '  '.join(
        f'P{int(q*100)}={pct(ratios,q)*100:.0f}%' for q in (0.1, 0.25, 0.5, 0.75, 0.9)))
    print(f'  均值 {st.mean(ratios)*100:.1f}%   零判断篇数 {sum(1 for r in ratios if r==0)}/{len(ratios)}')
    print(f'  句数中位 {st.median([r[key]["n"] for r in rows]):.0f}  '
          f'字数中位 {st.median([r[key]["chars"] for r in rows]):.0f}')
    allpos = [p for r in rows for p in r[key]['pos']]
    if allpos:
        print(f'  判断句相对位置(0=首句,1=末句) 均值 {st.mean(allpos):.2f}  '
              f'P50 {pct(allpos,0.5):.2f}  P90 {pct(allpos,0.9):.2f}')
    print(f'  末句为判断 {sum(r[key]["last_is_judge"] for r in rows)/len(rows)*100:.0f}%  '
          f'首句为判断 {sum(r[key]["first_is_judge"] for r in rows)/len(rows)*100:.0f}%  '
          f'判断全在后半 {sum(r[key]["tail_only"] for r in rows)/len(rows)*100:.0f}%')
    nown = sum(r[key]['n'] for r in rows) or 1
    print(f'  引述型判断占全部判断句 {sum(r[key]["quoted_judge"] for r in rows)/max(1,sum(r[key]["judge"] for r in rows))*100:.0f}%  '
          f'含数字/动作的纯事实句占全部句子 {sum(r[key]["numbered_fact"] for r in rows)/nown*100:.0f}%')


def main():
    ok, tot, bad = validate()
    print(f'== 标注验证：{ok}/{tot} = {ok/tot*100:.0f}% ==')
    for s, y, p, tag in bad:
        print(f'  误判 [{tag}] 标注{y} 规则{p}: {s}')

    corpus = load_corpus()
    rows = []
    for x in corpus:
        rows.append({'id': x['id'], 'type': x['article_type'],
                     'ed': analyze(x['summary'])})
    com = [r for r in rows if r['type'] == '评述类']
    rep = [r for r in rows if r['type'] == '报道类']
    report('编辑·评述类（语料）', com, 'ed')
    report('编辑·报道类（语料，对照）', rep, 'ed')

    sysrows = load_sys()
    pairs = []
    for x in sysrows:
        pairs.append({'id': x['id'], 'type': x['article_type'],
                      'gen': analyze(x.get('gen') or ''),
                      'gold': analyze(x.get('gold') or '')})
    sc = [r for r in pairs if r['type'] == '评述类']
    sr = [r for r in pairs if r['type'] == '报道类']
    report('系统·评述类（verify3_v4main gen）', sc, 'gen')
    report('同批 gold·评述类（编辑基准）', sc, 'gold')
    report('系统·报道类（对照）', sr, 'gen')

    print('\n### 配对差（同 50 条评述类，gen - gold）')
    diffs = [r['gen']['ratio'] - r['gold']['ratio'] for r in sc]
    print(f'  均值 {st.mean(diffs)*100:+.1f}pp  P50 {pct(diffs,0.5)*100:+.1f}pp  '
          f'gen 更低 {sum(1 for d in diffs if d<0)}/{len(diffs)}  '
          f'gen 更高 {sum(1 for d in diffs if d>0)}/{len(diffs)}')
    dp = [r['gen']['mean_pos'] - r['gold']['mean_pos'] for r in sc
          if r['gen']['mean_pos'] is not None and r['gold']['mean_pos'] is not None]
    print(f'  判断句位置差（+ = 系统更靠后）均值 {st.mean(dp):+.2f}  '
          f'系统更靠后 {sum(1 for d in dp if d>0)}/{len(dp)}')
    print(f'  字数 gen 中位 {st.median([r["gen"]["chars"] for r in sc]):.0f} vs '
          f'gold {st.median([r["gold"]["chars"] for r in sc]):.0f}')

    print('\n### 极端样本（评述类 gen 判断占比最低的 5 条）')
    for r in sorted(sc, key=lambda r: r['gen']['ratio'])[:5]:
        print(f'  {r["id"]} gen判断 {r["gen"]["judge"]}/{r["gen"]["n"]} '
              f'gold判断 {r["gold"]["judge"]}/{r["gold"]["n"]}')


if __name__ == '__main__':
    main()
