"""规则回归测试 —— 纯标准库，零依赖。

用法（两种都支持）：
    python tests/test_rules.py       # 不装 pytest 也能跑
    pytest tests/ -q                 # 装了 pytest 时

为什么要有它：
    本项目的规则都调过阈值（字数分布、标题忠实度、来源归一、范例闸门），
    改一处就可能大面积误杀，而单靠"跑 20 条评测读指标"验证成本高（2 分钟 + 花钱 + n 小噪声大）。
    这些纯函数是零依赖的，秒级可验，是后续任何改动的兜底。

断言分两类：
    ① 定点断言 —— 具体输入对应具体输出，锁住已修好的 bug 不再回归；
    ② 统计断言 —— 拿真实语料跑批量，锁住"误杀率不能超过某条线"。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.generator import QwenClient, _title_quality, _pick_category
from backend.fewshot import _is_clean_example
from backend.source_resolver import normalize_source, is_url_like


# ============ ① 定点断言 ============

def test_title_faithful_blocks_fabrication():
    """编造的机构 + 数字必须拦住。"""
    content = '据光明网报道，某职业技术学院优化了专业设置，服务地方产业发展。'
    fake = '某某市人力资源和社会保障局推出百亿补贴计划'
    assert QwenClient._title_faithful(fake, content) is False


def test_title_faithful_handles_empty_content():
    """无正文时不做判定（返回 True），避免抓取失败导致标题被无谓回退。"""
    assert QwenClient._title_faithful('任意标题', '') is True


def test_title_quality_flags_hollow():
    """空壳标题判 suspect。"""
    level, reason = _title_quality('大学生就业工作')
    assert level == 'suspect'
    assert '空壳' in reason


def test_title_quality_flags_too_short():
    """极短且无主体/数字/引号的标题判 suspect。"""
    level, _ = _title_quality('就业')
    assert level == 'suspect'


def test_title_quality_passes_literary_title():
    """评述类常见文学化观点标题要放过（不能用「无机构无数字」判不合格，误杀率 13%）。"""
    level, _ = _title_quality('秋招没有心仪Offer，先就业还是先择业？')
    assert level == 'ok'


def test_pick_category_newspaper_uses_kanwen():
    """报纸类评述用「刊文」。"""
    assert _pick_category('经济日报', '某个评论标题', raw_source='经济日报') == '刊文'
    assert _pick_category('浙江日报', '某个评论标题', raw_source='浙江日报') == '刊文'


def test_pick_category_web_uses_pingshu():
    """网络媒体/社媒类评述用「评述」。"""
    assert _pick_category('宁波晚报', '某个评论标题', raw_source='头条号"宁波晚报"') == '评述'
    assert _pick_category('光明网', '某个评论标题', raw_source='头条号"光明网"') == '评述'


def test_normalize_source_domain():
    """裸域名归一为媒体名（今天修过的 bug：网址被当媒体名写进正文）。"""
    assert normalize_source('zjrb.zjol.com.cn', '', '') == '浙江日报'
    assert normalize_source('xh.xhby.net', '', '') == '新华日报'
    assert normalize_source('www.peopleapp.com', '', '') == '人民日报'


def test_normalize_source_keeps_platform_prefix():
    """头条号/公众号表述原样保留（平台前缀是有意义的，不能抹掉）。"""
    assert normalize_source('头条号"宁波晚报"', '', '') == '头条号"宁波晚报"'


def test_normalize_source_falls_back_to_content():
    """域名表查不到时，从原文开头抽报纸名。"""
    content = '浙江日报\n      数字报纸\n\n在以互联网平台经济为代表的新业态迅猛发展的背景下……'
    assert normalize_source('unknown-paper.example.cn', '', content) == '浙江日报'


def test_is_url_like():
    """网址形态判定不能把正常媒体名误判成网址。"""
    assert is_url_like('zjrb.zjol.com.cn') is True
    assert is_url_like('https://example.com/a') is True
    assert is_url_like('头条号"宁波晚报"') is False
    assert is_url_like('浙江日报') is False


def test_clean_example_rejects_repost_mark():
    """带转发标记的摘要不能当范例（多来源拼接）。"""
    s = ('（转发2/42条）据头条号“浙江日报”发表评论性文章称，'
         '破除就业歧视需完善法规，加强协作，发挥政策示范作用，推动形成公平就业环境。')
    assert _is_clean_example(s) is False


def test_clean_example_accepts_normal():
    """格式规范的摘要可以当范例。"""
    s = ('据头条号“南方都市报”发表评论性文章称，经济学家黄益平围绕人工智能技术对'
         '经济发展与收入分配的影响进行专题分享。他表示，AI将重塑收入分配格局，'
         '需提前布局配套政策对冲风险。')
    assert _is_clean_example(s) is True


def test_clean_example_rejects_multi_source():
    """跨来源拼接（出现两次来源表述）判不合。"""
    s = ('据光明网报道，某学院优化专业设置服务地方产业，取得明显成效，学生就业率提升。'
         '据中国教育报报道，该院还推进双师建设，让师生解决真实产业问题。')
    assert _is_clean_example(s) is False


def test_length_plan_brackets():
    """字数计划必须给出 P25 < P50 < P75，且 lo < P25 / hi >= P75。

    2026-12-03 变更：hi 从「P75 × 1.15」收窄为「P75」本身。
    原因：×1.15 让报道类 hi 到 251、评述类到 279，而编辑 P75 只有 207/244，
    结果 120 篇里仅 12 篇触发偏长纠错、108 篇"合规"放行——
    三轮提示词改动全部无效的真因就是闸门没开。
    """
    for n, typ in ((300, '报道类'), (1200, '报道类'), (3000, '评述类')):
        p = QwenClient._length_plan('原' * n, typ)
        assert p['p25'] < p['p50'] < p['p75'], f'{n}/{typ} 分位数顺序错'
        assert p['lo'] < p['p25'], f'{n}/{typ} lo 应小于 P25'
        # hi 不得低于 P75（否则合格篇会被误判偏长），也不得高于 P75 太多（否则闸门形同虚设）
        assert p['p75'] <= p['hi'] <= p['p75'] * 1.15, f'{n}/{typ} hi 应在 P75 ~ P75×1.15 之间'


def test_length_plan_comment_is_flat():
    """评述类字数几乎不随原文增长（版面约束），长文与短文的目标应接近。"""
    short = QwenClient._length_plan('原' * 500, '评述类')
    long = QwenClient._length_plan('原' * 5000, '评述类')
    assert abs(long['p50'] - short['p50']) <= 60, '评述类目标字数不应随原文大幅增长'


def test_length_overflow_prompt_has_floor():
    """偏长纠错提示词必须**同时**给上限与下界（2026-12-03 新增）。

    背景：旧提示词只说"约 {cap} 字""删到够为止"，没有停手点；实测 v4-001
    目标 243 字、被删到 178 字（多删 65 字），完整度掉在这里。
    现在：删到 cap 以内就停，且不得低于 P25（下界由调用方传入）。
    """
    s = '原' * 300                      # 300 字，远超 cap=200
    # ⚠️ 本项目这一族校验方法（_check_length_gap / _check_length_overflow …）都是
    # 普通实例方法、首参却叫 cls（历史命名），没有 @classmethod。生产一律经 self. 调用，
    # 所以这里传一个占位对象顶替首参，方法体本身不用它。
    F = lambda *a: QwenClient._check_length_overflow(object(), *a)
    bad, reason = F(s, 200, 140)
    assert bad is True
    assert '200 字以内就停' in reason, '缺上限停手点'
    assert '远低于 140 字' in reason, '缺下界'
    assert '140~200 字' in reason, '缺区间表述'
    assert '完整的一句事实' in reason, '缺"不得为凑字数删完整事实句"约束'
    assert '①' in reason and '⑤' in reason, '五级删除顺序必须保留'
    # 2026-12-03 加：必须把"超出多少字"算成具体数字写进提示（300-200=100），
    # 只写区间/停手线时模型仍会整段重写（实测 -62 / -121）
    assert '本条只超出 100 字' in reason, '缺具体超量提示'
    assert '删 1~2 句就够' in reason, '缺"删1~2句即够"的锚点'
    # 不传下界（或下界不成立）→ 退化为旧行为：只给上限，且不得抛错
    bad2, r2 = F(s, 200)
    assert bad2 is True and '远低于' not in r2 and '约 200 字' in r2
    bad3, r3 = F(s, 200, 260)   # 下界 > 上限＝不成立
    assert bad3 is True and '远低于' not in r3
    # 未超线 → 不触发
    assert F('原' * 150, 200, 140) == (False, '')


# ============ ② 统计断言（拿真实语料批量跑，防大面积误杀）============

def _load_corpus(limit=None):
    """读语料库；limit=None 取全量（全量更能代表真实分布，子集差异很大）。"""
    import json
    from backend.config import CORPUS_FILE
    if not CORPUS_FILE.exists():
        return []
    entries = json.loads(CORPUS_FILE.read_text(encoding='utf-8')).get('entries', [])
    rows = [e for e in entries if e.get('has_content') and e.get('title')]
    return rows[:limit] if limit else rows


def test_title_faithful_misjudge_rate_under_20pct():
    """真实标题被判「不忠实」的比例必须 < 20%。

    历史：原实现（前10字整体包含）误判 69.6%，等于一直在把合格改写回退成原标题。
    改成 4-gram 覆盖率 0.25 后全量实测 14.1%。这条断言防止改回旧逻辑或改坏阈值。

    ⚠️ 余下这 ~14% 大多是**人类编辑的合并/改写标题**
    （如把两条合并成「山西：太原市10月将举办60场专场招聘会；就业政策清单——…」），
    内容忠实但用词差异大——属合法情况，不是误杀。
    若要进一步降，方向是改判据为「专名必须出现」而不是整体 n-gram 覆盖率。
    """
    rows = _load_corpus()
    if not rows:
        return  # 语料缺失时跳过（不误报失败）
    bad = sum(1 for e in rows if not QwenClient._title_faithful(e['title'], e['content']))
    rate = bad / len(rows)
    assert rate < 0.20, f'标题忠实度误判率 {rate*100:.1f}% 超过 20%（样本 {len(rows)}）'


def test_normalize_source_coverage_over_95pct():
    """语料里网址形态来源的归一成功率必须 > 95%。"""
    rows = _load_corpus()
    if not rows:
        return
    urlish = [e for e in rows if is_url_like((e.get('source') or '').strip())]
    if len(urlish) < 20:
        return
    ok = sum(1 for e in urlish
             if normalize_source(e['source'], e.get('url', ''), e.get('content', '')))
    rate = ok / len(urlish)
    assert rate > 0.95, f'信源归一成功率 {rate*100:.1f}% 低于 95%（样本 {len(urlish)}）'


# ============ 运行器（不装 pytest 也能跑）============

# ============ 行为覆盖（2026-12-01 补，红队评审指出：这两组成员此前零覆盖）============
# 为什么补：批量删代码时误删了 `_check_topic_consistency` 和 `_VIEWPOINT_VERB_RE`，
# 而 18 条测试全绿——因为它们测的都是标题/信源/字数，没碰这两个。
# 教训：测试必须覆盖"改代码时会被连带删掉的成员"，不能只覆盖业务主路径。

def test_topic_consistency_detects_zero_hit():
    """主旨一致性闸门**已停用**（2026-12-05），永远返回 False。

    原测试断言"0 锚点命中 → 判漂移"，但实测这个判据是错的：
    锚点 62% 是纯数字，编辑标准摘要 11% 被判"串用他文主旨"，
    v3-13 标题本身写着"产教融合共同体"却报"原文未涉及产教融合"。
    现在这条测试守的是**停用状态**——防止有人"顺手恢复"它。
    """
    from backend.generator import QwenClient as Q
    bad, why = Q._check_topic_consistency('据某报报道，某地举办篮球赛。', ['职业教育', '产教融合'])
    assert bad is False, '主旨闸门应已停用，却仍在报漂移'
    assert why == '', '停用后不应返回任何理由'


def test_topic_consistency_allows_partial():
    """主旨一致性：部分命中 → 不判（部分覆盖是主观判断，按元规则只能提示）。"""
    from backend.generator import QwenClient as Q
    bad, _ = Q._check_topic_consistency('某地推进职业教育改革，建设高水平院校。',
                                        ['职业教育', '产教融合'])
    assert bad is False, '部分命中被误判为漂移'


def test_topic_consistency_flags_cross_topic():
    """主旨一致性闸门**已停用**：即使正文写满"职业教育"也不该报串文。

    原来的误判正是这样产生的——v4h-16 标题就是「建好更要用好国家产教融合创新平台」，
    闸门却报"原文未涉及产教融合"。这条测试守"停用状态"。
    """
    from backend.generator import QwenClient as Q
    bad, _ = Q._check_topic_consistency('某地建设技能型大学，推动职业教育发展。', [])
    assert bad is False, '主旨闸门应已停用，却仍判串文'


def test_viewpoint_verb_negative_lookahead():
    """观点词表的负向预查：应届/应用/需求/重要 不能误命中。"""
    from backend.generator import QwenClient as Q
    正文 = '应届毕业生在应用型岗位上有较大需求，这一点很重要。'
    assert not Q._VIEWPOINT_VERB_RE.search(正文), '负向预查失效（应届/应用/需求/重要 被误命中）'


def test_viewpoint_verb_detects_claim():
    """观点词表：真论断要命中。"""
    from backend.generator import QwenClient as Q
    assert Q._VIEWPOINT_VERB_RE.search('这折射出就业市场的结构性矛盾')
    assert Q._VIEWPOINT_VERB_RE.search('必须完善配套政策')


def test_comment_viewpoint_zero_claim_is_bad():
    """观点缺失闸门**已停用**（2026-12-05），永远返回 False。

    原测试断言"零论断 → 硬判 bad"，但实测这个判据不成立：
    19 条命中只有 1 条是真的，论断换个说法（「更是」「透支」「不是…而是」）
    就落在动词表外；连编辑标准摘要都有 3 条被判"无观点"。

    现在守的是**停用状态**。真正管这件事的是审稿的第四问（反向核对）：
    「原文作者的核心论断在这条摘要里出现了吗」——那个测试在 test_review.py。
    """
    from backend.generator import QwenClient as Q
    s = '据某报报道，某地举办招聘会。现场提供岗位3000个。参会学生超万人。'
    assert Q._check_comment_viewpoint(s, 't', '评述类')[0] is False, \
        '观点闸门应已停用，却仍判缺失'


def test_comment_viewpoint_tail_only_is_hint_not_gate():
    """尾巴-only → 只提示不硬判（结构好坏属主观，按元规则降为提示）。"""
    from backend.generator import QwenClient as Q
    s = ('据某报报道，某地举办招聘会，提供岗位3000个。参会学生超万人。'
         '现场设立政策咨询台。这折射出就业结构性矛盾。')
    assert Q._check_comment_viewpoint(s, 't', '评述类')[0] is False, '尾巴-only 仍被硬判'
    assert Q._viewpoint_hint(s, '评述类'), '尾巴-only 没出提示'


def test_split_sentences_handles_semicolon():
    """分句：分号与句末标点都要切。"""
    from backend.generator import QwenClient as Q
    assert Q._split_summary_sentences('据某报称，甲。乙；丙。') == ['据某报称，甲', '乙', '丙']


def test_collapse_repeated_title():
    """重复堆叠的栏目前缀要折叠，但正常单段前缀不能动（2026-12-03）。

    实测案例：抓取时把多级栏目标题拼在一起——
    「西安网评述：西安网网评：西安网网评：西安网评：引才承诺不是橡皮泥…」
    前 4 段都是「媒体名+评」，只有最后一段是真标题。

    ⚠️ 但「四川在线评述：全力以赴打好…」「人民日报评论：…」是正常的报刊刊文格式，
    不能删（见 _pick_category 的报刊口径）。所以判据必须是「≥2 段连续前缀」。
    """
    from backend.generator import _collapse_repeated_title as F

    # 应折叠：≥2 段连续前缀堆叠
    got = F('西安网评述：西安网网评：西安网网评：西安网评：引才承诺不是橡皮泥，程序疏漏岂能让毕业生买单？')
    assert got == '引才承诺不是橡皮泥，程序疏漏岂能让毕业生买单？', got

    # 不折叠：单段前缀是正常格式
    for t in [
        '四川在线评述：全力以赴打好青年就业服务攻坚战',
        '人民日报评论：人工智能与就业的关系',
        '中国青年报：大学生副业潮：尝试赚钱更是认识自己',
        '重庆：首批开发4533个养老协管员公益岗',
    ]:
        assert F(t) == t, f'不该改动: {t}'

    # 不折叠：没有冒号
    assert F('引才承诺不是橡皮泥') == '引才承诺不是橡皮泥'


def test_media_source_path_priority():
    """报纸电子版要按**路径**识别，不能只按域名（2026-12-03）。

    实测背景：workercn.cn 既发中工网原创，也托管《工人日报》电子版。
    原来域名表把 workercn.cn 整个映射成「工人日报」，导致中工网原创稿被错标；
    而 /papers/grrb/ 下的真·工人日报，在别处又被模糊匹配兜成「新华网」。
    编辑标准摘要写「据工人日报刊文称」，系统却写「据中工网发表评论性文章称」
    —— 媒体名错、体裁也错（v4-038/076/080/081 四条全中）。

    内蒙古日报同理：szb.northnews.cn/nmgrb/ 因域名未配置，
    模糊匹配命中 "news" 被误标成新华网（v4-026）。
    """
    from backend.source_resolver import detect_media_source as F
    cases = [
        # 工人日报电子版（grrb = 工人日报）
        ('https://www.workercn.cn/papers/grrb/2026/10/26/6/news-6.html', '工人日报'),
        ('https://www.workercn.cn/papers/grrb/2026/10/12/3/news-4.html', '工人日报'),
        # 中工网自己的原创稿，不能标成工人日报
        ('https://www.workercn.cn/some/original/article.html', '中工网'),
        ('https://www.workercn.cn/', '中工网'),
        # 内蒙古日报数字报
        ('https://szb.northnews.cn/nmgrb/html/2025-12/16/x.html', '内蒙古日报'),
        # 中国日报网：原来未配置 → 返回裸域名 → 回退 meta author 拿到记者名「蔡东海」
        ('https://cn.chinadaily.com.cn/a/202502/19/x.html', '中国日报网'),
        # 省级厅局门户：不能因为含 gov.cn 就被模糊匹配成「中国政府网」
        # （实测 v4-070：edu.sc.gov.cn 四川省教育厅 → 误标中国政府网）
    ]
    for url, want in cases:
        got = F(url)
        assert got == want, f'{url} → {got}，应为 {want}'


def _run_all():
    fns = [(n, f) for n, f in sorted(globals().items())
           if n.startswith('test_') and callable(f)]
    passed = failed = 0
    for name, fn in fns:
        try:
            fn()
            print(f'  ✅ {name}')
            passed += 1
        except AssertionError as e:
            print(f'  ❌ {name}: {e}')
            failed += 1
        except Exception as e:  # noqa: BLE001
            print(f'  💥 {name}: {type(e).__name__}: {e}')
            failed += 1
    print(f'\n{'=' * 46}\n通过 {passed} / {passed + failed}')
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    sys.exit(_run_all())
