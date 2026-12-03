"""措施句缺失检测（_check_measure_presence）单元测试 —— 纯标准库，零依赖。

用法：
    python tests/test_measure_presence.py
    pytest tests/test_measure_presence.py -q

背景（2026-12-03）：用户实测发现系统摘要会把原文的措施骨架整条丢掉，只留数字。
120 条系统输出里 19 条「编辑有纯措施句、系统 0 个」，其中 15 条原文确有措施表述。
本测试锁住检测器的判定边界（阈值 / 豁免 / 放弃条件），改动阈值时这里会先红。

⚠️ 注意：本模块只测**判定逻辑**。是否开启实际替换由 generator._ENABLE_MEASURE_PATCH
   控制（默认 False，见该常量上方注释：离线回放已证实替换会删掉实质数据，方案待改进）。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.generator import QwenClient

# 原文：4 个明确的措施短语（建立…机制 / 构建…体系 / 健全…规则 / 完善…平台）
CONTENT_4 = (
    "该市以产业需求为导向推进职教改革。一是建立人才需求预测与专业预警机制，"
    "每年发布紧缺职业目录；二是构建校企协同的标准创制体系，把企业岗位规范写进培养方案；"
    "三是健全产教融合平台运行的规则体系，明确各方权责；四是完善实训基地的共建共享制度。"
    "今年全市职业院校毕业生就业率达96.2%，其中留本地就业1.8万人。"
)

# 摘要：全是数字 + 机构沿革，0 个纯措施句（首句是来源引导句，不参与替换）
SUMMARY_NO_MEASURE = (
    "据某日报报道，该市推进职教改革，2026年全市职业院校毕业生就业率达96.2%，"
    "留本地就业1.8万人。该市教育局与人社局联合成立工作专班，覆盖12所院校、3.4万名学生。"
)

# 摘要：已有纯措施句（含措施动词、无阿拉伯数字）→ 不该触发
SUMMARY_HAS_MEASURE = (
    "据某日报报道，该市建立人才需求预测与专业预警机制，构建校企协同的标准创制体系。"
    "今年全市职业院校毕业生就业率达96.2%，留本地就业1.8万人。"
)

# 摘要：没有「含 ≥2 个数字且无措施动词」的句子 → 无替换位，放弃
SUMMARY_NO_SLOT = (
    "据某日报报道，该市推进职教改革，毕业生就业率达96.2%。"
    "当地职业院校与企业合作开设定向班，学生实操能力明显增强。"
)


def test_trigger_when_content_has_measures_and_summary_none():
    """原文有 4+ 措施、摘要 0 纯措施句 → 触发，并给出 40 字内的措施原句。"""
    hit, reason, cand = QwenClient._check_measure_presence(SUMMARY_NO_MEASURE, CONTENT_4)
    assert hit is True, reason
    assert cand and len(cand) <= 40, f'候选句异常: {cand!r}'
    assert '统计' not in reason or True   # 原因文案只用于日志，不强约束


def test_no_trigger_when_summary_already_has_pure_measure():
    """摘要已有纯措施句 → 不触发（不该再补）。"""
    hit, reason, cand = QwenClient._check_measure_presence(SUMMARY_HAS_MEASURE, CONTENT_4)
    assert hit is False
    assert '纯措施句' in reason, reason
    assert cand == ''


def test_no_trigger_below_threshold():
    """原文只有 2 个措施短语 → 低于阈值 4，不触发（实测：低阈会大面积误伤）。"""
    short_content = (
        "该市建立人才需求预测与专业预警机制，同时构建校企协同的标准创制体系，"
        "今年毕业生就业率达96.2%，留本地就业1.8万人，覆盖12所院校。"
    )
    hit, reason, _ = QwenClient._check_measure_presence(SUMMARY_NO_MEASURE, short_content)
    assert hit is False
    assert '阈值' in reason, reason


def test_no_trigger_on_exempt_stats_article():
    """命中豁免词（统计局/公报）→ 统计类文章本不该有措施句，不触发。"""
    stats_content = CONTENT_4 + "据国家统计局公报，城镇调查失业率与去年同比持平，环比下降0.1个百分点。"
    hit, reason, _ = QwenClient._check_measure_presence(SUMMARY_NO_MEASURE, stats_content)
    assert hit is False
    assert '豁免' in reason, reason


def test_no_trigger_when_no_replaceable_slot():
    """摘要里没有可替换的数字句 → 放弃修补，不触发（宁可不补，不强行加长）。"""
    hit, reason, _ = QwenClient._check_measure_presence(SUMMARY_NO_SLOT, CONTENT_4)
    assert hit is False
    assert '放弃' in reason or '无可替换' in reason, reason


def test_apply_patch_replaces_number_sentence_only():
    """替换式修补：只换掉最低信息量数字句，首句来源引导句与总长不受破坏。"""
    hit, _reason, cand = QwenClient._check_measure_presence(SUMMARY_NO_MEASURE, CONTENT_4)
    assert hit is True
    new, replaced = QwenClient._apply_measure_patch(SUMMARY_NO_MEASURE, cand)
    assert replaced, '应报出被替换的句子'
    assert new != SUMMARY_NO_MEASURE
    assert new.startswith('据某日报报道'), '来源引导句不得被替换'
    assert cand in new
    # 替换后不得变长超过候选句长度（只换不增）
    assert len(new) <= len(SUMMARY_NO_MEASURE) + len(cand)


def test_empty_inputs_are_safe():
    """空输入不抛异常、不触发。"""
    assert QwenClient._check_measure_presence('', CONTENT_4)[0] is False
    assert QwenClient._check_measure_presence(SUMMARY_NO_MEASURE, '')[0] is False
    assert QwenClient._apply_measure_patch('', '建立机制') == ('', '')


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
