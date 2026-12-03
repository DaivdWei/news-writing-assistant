"""入料体检（backend/inflow_check.py）单元测试 —— 纯标准库、零依赖、零 LLM。

用法：
    python tests/test_inflow_check.py
    pytest tests/test_inflow_check.py -q

覆盖两类入料失败（2026-12-03）：
  ① shell_page    壳页/付费墙：id 113「微信扫一扫…使用完整服务」、264「阅读付费版面…激活阅读卡」；
                  同时锁住「长文末带付费墙页脚不算失败」（全库 5 条这类，正文 644~3160 字）。
  ② merge_partial 合并稿只抓到第一篇：v4-066/068/069，正文 content 里根本没有第二条
                  （v4-068 全文不含「太原」二字），而编辑金标两条都写了。
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.inflow_check import (check_inflow, check_inflow_incomplete,
                                  check_shell_page, split_subtitles)

CACHE = os.path.join(ROOT, 'data', 'cache', 'verify3_v4main.json')
CORPUS = os.path.join(ROOT, 'data', 'corpus', 'corpus.json')


def _load(ids):
    with open(CACHE, encoding='utf-8') as f:
        data = {x['id']: x for x in json.load(f)}
    return {i: data[i] for i in ids if i in data}


def _corpus(ids):
    if not os.path.exists(CORPUS):
        return {}
    with open(CORPUS, encoding='utf-8') as f:
        data = {x['id']: x for x in json.load(f)['entries']}
    return {i: data[i] for i in ids if i in data}


def test_hits_three_real_merged_cases():
    """三条真样本（合并标题、正文只有第一篇）必须命中，且报出缺失子条。"""
    cases = _load(['v4-066', 'v4-068', 'v4-069'])
    if not cases:
        return  # 缓存缺失时跳过（不把环境问题当断言失败）
    for cid, x in cases.items():
        hit, missing = check_inflow_incomplete(x['title'], x['content'])
        assert hit is True, f'{cid} 应命中：{x["title"][:40]}'
        assert missing and missing[0][0], f'{cid} 应报出缺失子条原文'
        assert missing[0][1], f'{cid} 应报出正文里找不到的定位词'


def test_no_false_positive_on_single_news():
    """单条新闻（标题无「；」）—— 一百个也不该命中。"""
    cases = _load(['v4-001', 'v4-021', 'v4-035', 'v4-052'])
    for cid, x in cases.items():
        hit, _ = check_inflow_incomplete(x['title'], x['content'])
        assert hit is False, f'{cid} 是单条新闻，不该命中：{x["title"][:40]}'


def test_no_false_positive_on_subtitle_pattern():
    """副题型：第二段是修辞性副题、无地名机构 → 不命中。

    实例来自语料 entry 19「海南：聚焦重点群体就业出台系列举措；搭建校企供需桥梁服务青年就业」，
    正文当然没有副题原话，但新闻是全的。第二道判据（定位词）专治这类。
    """
    title = '海南：聚焦重点群体就业出台系列举措；搭建校企供需桥梁服务青年就业'
    content = ('近日，海南省人社厅出台系列举措聚焦重点群体就业，开发公益性岗位、'
               '发放社保补贴，推动高校毕业生和就业困难人员就业。')
    hit, missing = check_inflow_incomplete(title, content)
    assert hit is False, f'副题不该命中，却报缺 {missing}'


def test_no_false_positive_when_second_item_present():
    """正文确实写到了第二子条 → 不命中。"""
    title = '甘肃：酒泉市资源对接服务季成效明显；兰州市创业导师基层行启动'
    content = ('酒泉市开展“源来好创业”资源对接服务季活动，为创业者搭建对接平台。'
               '此外，兰州市“百千万”创业引领工程“创业导师专家基层行”指导服务活动同步启动，'
               '创业导师走进园区为创业者答疑。')
    hit, _ = check_inflow_incomplete(title, content)
    assert hit is False


def test_no_false_positive_when_place_name_abbreviated():
    """正文用简称（兰州 / 门头沟）→ 视为已覆盖，不命中。

    实测语料里有 4 例误报全属此类：标题写「兰州市」，正文写「兰州」。
    """
    title = '甘肃：酒泉活动成效明显；兰州市创业导师基层行启动'
    content = '酒泉市开展资源对接服务季活动。兰州同步启动创业导师基层行，导师走进园区。'
    hit, _ = check_inflow_incomplete(title, content)
    assert hit is False


def test_empty_and_short_inputs_are_safe():
    """空输入/无正文不抛异常、不命中。"""
    assert check_inflow_incomplete('', '') == (False, [])
    assert check_inflow_incomplete('甲：乙；丙：丁', '') == (False, [])
    assert check_inflow_incomplete('只有一条标题', '正文') == (False, [])
    assert split_subtitles('A；B；C') == ['A', 'B', 'C']
    assert split_subtitles('') == []


# ============ 类型②：壳页 / 付费墙（2026-12-03）============

def test_shell_page_hits_wechat_and_paywall():
    """两个真样本必须命中：113（微信扫一扫，127 字）、264（付费版面，275 字）。"""
    wechat = ('微信扫一扫关注该公众号\n微信扫一扫可打开此内容，使用完整服务\n'
              '继续滑动看下一个') * 3
    paywall = ('阅读付费版面提示\n第1版：重要新闻\n第2版：要闻\n'
               '您可选择在线购买该数字报电子版，或者激活阅读卡\n') * 2
    assert check_shell_page(wechat)[0] is True
    assert check_shell_page(paywall)[0] is True
    assert check_inflow('某标题', wechat)['kind'] == 'shell_page'
    detail = check_inflow('某标题', paywall)['detail']
    assert '付费' in detail or '重抓' in detail


def test_shell_page_not_triggered_by_footer_in_long_article():
    """长文末带付费墙页脚 → 不算失败（全库 5 条这类，正文 644~3160 字都是完整文章）。"""
    body = '据某日报报道，该市推进就业服务，开发岗位、开展培训、落实补贴，' * 40   # >600 字
    long_with_footer = body + '\n阅读付费版面提示\n您可选择在线购买该数字报电子版，或者激活阅读卡'
    hit, _ = check_shell_page(long_with_footer)
    assert hit is False, '长文 + 页脚不该判成壳页'


def test_shell_page_not_triggered_by_normal_long_article():
    """正常长文（400+ 字、无标记）不误报。"""
    normal = ('近日，某市人社局举办高校毕业生专场招聘会，200 家企业提供岗位 8600 余个，'
              '现场达成就业意向 478 人。同期开展职业指导讲座 12 场，服务学生 3000 余人次。'
              '据介绍，当地还将推出系列举措，持续做好岗位归集与供需匹配。') * 3
    assert check_shell_page(normal)[0] is False
    assert check_inflow('某市：举办高校毕业生专场招聘会', normal)['ok'] is True


def test_check_inflow_reports_kind_for_merge_case():
    """统一入口：合并稿返回 kind='merge_partial' 且带缺失子条。"""
    cases = _load(['v4-068'])
    if not cases:
        return
    x = cases['v4-068']
    r = check_inflow(x['title'], x['content'])
    assert r['ok'] is False
    assert r['kind'] == 'merge_partial'
    assert r['missing'] and r['detail']


# ============ 入料不全 → 短路不调 LLM（2026-12-03）============

def _gen_one_with_fake_client(title: str, content: str):
    """用假 client 跑 _gen_one：假 client 一旦被调用就记数，用来证明"没调 LLM"。"""
    try:
        from backend import main as M
    except Exception:
        return None, None       # 缺 fastapi 等依赖时跳过（不当断言失败）

    calls = {'n': 0}

    class _FakeClient:
        template_mode = False

        def generate_summary(self, *a, **k):
            calls['n'] += 1
            return {'title': '【T】', 'summary': '正常摘要。', 'fact_warnings': [],
                    'fact_findings': [], 'gate_level': 'ok'}

    class _Art:
        def __init__(self):
            self.title, self.content = title, content
            self.source, self.url, self.article_type = '测试媒体', 'http://x/1', '报道类'

    return M._gen_one(_Art(), _FakeClient(), '高校毕业生就业', None, set()), calls


def test_inflow_bad_skips_without_llm():
    """壳页/合并稿 → 直接返回 skipped，且**一次 LLM 都没调**（这是省钱的核心）。"""
    shell = ('微信扫一扫关注该公众号\n微信扫一扫可打开此内容，使用完整服务\n') * 3
    r, calls = _gen_one_with_fake_client('某评述：让青年有工作', shell)
    if r is None:
        return
    assert r.get('skipped') is True, r
    assert r.get('skip_reason') == 'shell_page'
    assert r.get('degraded') is False, '跳过不是降级，degraded 必须为 False'
    assert r.get('summary') == ''
    assert calls['n'] == 0, f'入料不全时不该调 LLM，实际调了 {calls["n"]} 次'

    merge = ('山西：五方面发力推进残疾人高质量就业；太原多所高校开展就业指导系列讲座',
             '11月5日，山西省残联副理事长许国瑞介绍，“十五五”期间将从五方面推进残疾人高质量就业，新增3.5万名。')
    r2, calls2 = _gen_one_with_fake_client(*merge)
    assert r2.get('skipped') is True
    assert r2.get('skip_reason') == 'merge_partial'
    assert calls2['n'] == 0


def test_inflow_ok_still_generates():
    """正常长文不受影响：照常调一次 LLM 并返回摘要。"""
    normal = ('近日，杭州市人社局举办高校毕业生专场招聘会，200 家企业提供岗位 8600 余个，'
              '现场达成意向 478 人。同期开展职业指导讲座 12 场。') * 4
    r, calls = _gen_one_with_fake_client('浙江：杭州举办高校毕业生专场招聘会', normal)
    if r is None:
        return
    assert not r.get('skipped')
    assert calls['n'] == 1, f'正常条目应调用 1 次，实际 {calls["n"]}'
    assert r.get('summary')


def test_locator_strips_trailing_verb():
    """定位词要截到行政后缀为止，不能被后面的动词吞掉（2026-12-03 修）。

    实测 bug：「太原市开展公共就业服务进校园行动」被正则 `[2-6字](?:市|县|区)`
    贪婪切成「太原市开展公共就业」，再经噪声词表（含「开展」「服务」）整段丢弃
    → 定位词「太原市」丢失 → 这条合并稿永远判不出缺失（漏报）。
    修法：命中行政/机构后缀立即截断，再判噪声。
    """
    from backend.inflow_check import _locators, check_inflow_incomplete

    assert '太原市' in _locators('太原市开展公共就业服务进校园行动')
    assert '兰州市' in _locators('兰州市百千万创业引领工程启动')
    assert '门头沟人社局' in _locators('门头沟人社局联合四区举办专场招聘会')

    # 端到端：正文只讲大同，第二子条太原应判缺
    t = '山西：大同市举办高校毕业生专场招聘会；太原市开展公共就业服务进校园行动'
    c = '大同市人力资源和社会保障局10月举办高校毕业生专场招聘会，120家企业提供3000个岗位。'
    bad, miss = check_inflow_incomplete(t, c)
    assert bad and miss and '太原市' in miss[0][1], (bad, miss)

    # 两个子条正文都提到 → 不能误报
    t2 = '山西：大同市举办招聘会；太原市开展就业指导'
    c2 = '大同市举办招聘会，提供800个岗位；太原市开展就业指导系列讲座，覆盖3000名学生。'
    assert check_inflow_incomplete(t2, c2)[0] is False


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
    print(f'\n{"=" * 46}\n通过 {passed} / {passed + failed}')
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    sys.exit(_run_all())
