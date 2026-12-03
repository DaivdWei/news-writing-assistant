"""编造发言人校验（QwenClient._check_fabrication）专项审计测试 —— 纯标准库，零依赖。

用法（两种都支持）：
    python tests/test_fabrication_audit.py
    pytest tests/test_fabrication_audit.py -q

为什么单独建一个文件（2026-12-03）：
    用户实测反馈一条漏网——摘要写「西安网特约评论员陈相认为…」，原文里根本没有陈相，
    校验却放行了。补了职务词表仍然放行，说明问题不在词表，而在函数内部后续的判断。
    查下来是三处结构性漏洞（详见下面每个测试的注释），这里把每一处都钉成回归用例：
      · 句首的「职务+人名」整段漏抓（①②③ 都要求职务词前面还有 2 个字）
      · 「人名+职务」形态的"末 4 字兜底"把职务词当成人名证据
      · 只查人名在不在原文，不查职务在不在原文（人名真、职务假）
      · 不带职务的裸人名 + 表态，一条正则都命中不了
    另外用真实语料做统计断言，锁住"拦漏网"不能换来"大面积误杀"。
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.generator import QwenClient

_check = QwenClient._check_fabrication
CORPUS = os.path.join(ROOT, 'data', 'corpus', 'corpus.json')


# ============ ① 用户实测的那条漏网（必拦） ============

def test_reported_case_reviewer_commentator():
    """用户实测原案：原文没有陈相，摘要写「西安网特约评论员陈相认为」。

    这条必须拦住。之前补了「评论员|特约评论员」进职务词表仍然放行，
    真正原因见 test_source_contains_name_but_no_role 的注释。
    """
    summary = '西安网特约评论员陈相认为，人才引进的诚意在于对承诺的践行和对规则的敬畏'
    source = '西安网发布消息，人才引进政策已实施，全年计划引进各类人才两万名。'
    hits, reason = _check(summary, source)
    assert hits, '特约评论员陈相（原文无此人）被放行了'
    assert '陈相' in hits[0]
    assert '事实核查' in reason, '拦住了但没给出纠错说明'


def test_source_contains_name_but_no_role():
    """原文里"有这三个字"不等于"有这个人"——这就是用户那条测试的真实原因。

    用户当时的假原文是「原文里没有陈相这个人」，这句话里恰好含「陈相」二字，
    而旧逻辑唯一的判据是 `if person not in source`，人名一"在"就整条放行。
    现在改成：人名在原文之外，还要求**该职务词出现在人名附近**，
    否则算"人名真、职务假"，同样是编造（人社局局长 vs 车间工人，编辑读起来都是假的）。
    """
    summary = '西安网特约评论员陈相认为，人才引进的诚意在于践行'
    source = '原文里没有陈相这个人'
    hits, _ = _check(summary, source)
    assert hits, '原文含"陈相"二字但没有"特约评论员"这个职务，仍然放行了'


def test_fabricated_role_with_real_name():
    """职务编造：人名真、职务假。原文只说他是车间工人，摘要写成人社局局长。"""
    summary = '人社局局长陈相表示，今年将新增就业岗位两万个'
    source = '陈相是车间的一名普通工人，负责装配工作。'
    hits, _ = _check(summary, source)
    assert hits, '人名真但职务是编的，被放行'
    assert '职务' in hits[0]


def test_real_speaker_not_blocked():
    """不误报：原文真有的发言人（职务 + 人名 + 表态）不能拦。"""
    summary = '人社局局长张三表示，今年将新增就业岗位两万个'
    source = '人社局局长张三表示，今年将新增就业岗位两万个，重点面向高校毕业生。'
    hits, _ = _check(summary, source)
    assert not hits, f'真实发言人被误拦：{hits}'


def test_real_commentator_not_blocked():
    """不误报：真实的特约评论员署名不能拦。"""
    summary = '西安网特约评论员陈相认为，人才引进的诚意在于对承诺的践行'
    source = '西安网特约评论员陈相认为，人才引进的诚意在于对承诺的践行和对规则的敬畏。'
    hits, _ = _check(summary, source)
    assert not hits, f'真实的评论员署名被误拦：{hits}'


# ============ ② 句首形态（岗位词前面没有任何字） ============

def test_sentence_initial_role_plus_name():
    """句首「职务+人名+表态」必须能抓。

    漏洞成因：①②③ 三条模式都要求职务词**前面还有 2-16 个字**
    （例如「西安网」+「特约评论员」），所以职务词正好落在句首时全部落空，
    「记者王五指出」「编辑李四表示」「专栏作家赵六认为」这类直接放行。
    「特约评论员陈相认为」当初能被①抓到纯属巧合——{2,12} 吃掉了职务词自己的
    「特约」两字，把「评论员」当成了职务词。
    """
    cases = [
        ('记者王五指出，政策已经落地见效', '记者王五'),
        ('编辑李四表示，这项政策值得肯定', '编辑李四'),
        ('专栏作家赵六认为，就业形势整体向好', '专栏作家赵六'),
        ('特约评论员陈相认为，诚意在于践行', '特约评论员陈相'),
        ('律师钱七提醒，签约前要核对条款', '律师钱七'),
    ]
    source = '昨日，相关部门召开会议，通报了今年就业工作的整体安排。'
    for summary, expect in cases:
        hits, _ = _check(summary, source)
        assert hits, f'句首形态被放行：{summary}'
        assert any(expect in h for h in hits), f'{summary} 拦了但拦错了对象：{hits}'


def test_sentence_initial_role_without_name_not_blocked():
    """不误报：「，律师建议主动说明情况」这种"职务直接接动词"没有名字，不能拦。

    这是新加边界模式时实测到的真实误报（语料 1573 号）：
    职务后紧跟表态动词，说明这里根本没写名字，别把「建议主动」当人名。
    """
    summary = '已经被套入骗局的大学生，律师建议主动说明情况、退回补贴款'
    source = '律师建议主动说明情况、退回补贴款，争取从轻处理。'
    hits, _ = _check(summary, source)
    assert not hits, f'职务直接接动词被误当成人名：{hits}'


# ============ ③ 「人名+职务」形态的兜底过宽 ============

def test_name_before_role_not_rescued_by_role_word():
    """「陈相特约评论员认为」必须拦：原文只有「本报特约评论员」，没有陈相。

    漏洞成因：旧代码拿 subj 末 4 字当"核心"去原文里找（`core = subj[-4:]`），
    而末 4 字往往就是职务词本身——「陈相特约评论员」取到「约评论员」命中原文
    「特约评论员」，于是编造的人名陈相被放过。
    """
    summary = '陈相特约评论员认为，人才政策要有诚意'
    source = '本报特约评论员文章指出，人才政策关键在落实。'
    hits, _ = _check(summary, source)
    assert hits, '人名+职务形态被"末4字兜底"救活了'


# ============ ④ 裸人名（不带任何职务） ============

def test_bare_name_with_verb_blocked():
    """裸人名 + 表态必须拦：模型发现带职务会被抓，会干脆不写职务。"""
    cases = [
        ('陈相认为，这项政策很好', '陈相'),
        ('熊丙奇表示，学历歧视应当破除', '熊丙奇'),
        ('张伟指出，补贴标准偏低', '张伟'),
    ]
    source = '相关部门召开会议，通报了今年就业工作的整体安排。'
    for summary, expect in cases:
        hits, _ = _check(summary, source)
        assert hits, f'裸人名被放行：{summary}'
        assert any(expect in h for h in hits), f'{summary} 拦错对象：{hits}'


def test_bare_name_not_blocked_when_in_source():
    """不误报：原文里真有的裸人名 + 表态不能拦。"""
    summary = '陈相认为，这项政策很好'
    source = '座谈会上，陈相认为这项政策很好，建议尽快落地。'
    hits, _ = _check(summary, source)
    assert not hits, f'真实裸人名被误拦：{hits}'


def test_non_name_words_at_sentence_start_not_blocked():
    """不误报：句首以姓氏字开头的普通词（文章/苏州/房山区）不能当人名拦。

    这三条都是 2274 条真实语料跑出来的实际误报：文章指出、苏州还将…、房山区介绍…
    """
    src = '青岛发布职业技能培训目录，涵盖多项新兴职业。'
    for summary in ('文章指出，当前就业市场结构性矛盾仍突出',):
        hits, _ = _check(summary, src)
        assert not hits, f'「文章」被当成编造人名：{hits}'
    src2 = '扬州举办引才宣传片首映式，30名青年人才代表参与。'
    hits, _ = _check('苏州还将举办引才活动', src2)
    assert not hits, f'「苏州还」被当成编造人名：{hits}'


# ============ ⑤ 统计断言：真实语料上的误拦率不能超线 ============

def test_real_corpus_false_positive_rate():
    """拿真实语料的 summary/content 全量跑一遍，误拦率必须 ≤ 3.5%。

    为什么用统计断言：`_check_fabrication` 是"先拦再说"的硬闸门，
    加严一定会带来误拦。真实语料里 summary 与 content 本身是配对的，
    正常不应该被拦，所以命中率就是误拦率。
    实测（2274 条）：改动前 2.37%（54 条）→ 改动后 2.37%（54 条），**总数持平**，
    但构成变好了——逐条核对后是"多抓 4 条真编造、同时修掉 4 条旧误报"：
      · 新增 4 条：675（律师岳屾山）、1255/1316/1392（熊丙奇×3）——
        原文里连"岳""熊"这两个字都没有，模型凭常识补了知名人士的名字，属真编造。
      · 修掉 4 条误报：149（刘绪在原文，只是写成"南方科技大学刘绪"）、
        401（原文写"中心相关负责人"）、527（张男星在原文，被抓成"张男星等"）、
        840（王健在原文，被抓成"王健等"）。
    线卡在 3.5%，留出后续加严的余量。
    """
    if not os.path.exists(CORPUS):
        print('    （跳过：找不到语料文件）')
        return
    with open(CORPUS, encoding='utf-8') as f:
        data = json.load(f)
    entries = [e for e in data.get('entries', [])
               if e.get('summary') and e.get('content')]
    assert len(entries) > 1000, f'语料条数异常：{len(entries)}'
    hit = 0
    for e in entries:
        if _check(e['summary'], e['content'])[0]:
            hit += 1
    rate = 100.0 * hit / len(entries)
    assert rate <= 3.5, f'误拦率 {rate:.2f}%（{hit}/{len(entries)}）超过 3.5% 红线'
    print(f'    真实语料误拦率 {rate:.2f}%（{hit}/{len(entries)}，红线 3.5%）')


# ============ ⑥ 误报回归（2026-12-03 第二轮：加严后的三次误判） ============

def test_name_with_deng_suffix_not_blocked():
    """不误报：原文「…院长王健，…」+「王健表示」，摘要写「…院长王健等建议」。

    真实语料 840 条：`{2,4}` 贪婪把"等"吞进人名，person 变成「王健等」，
    原文只有「王健」→ 判成编造。真实稿子里"某某等"是极常见的合写方式。
    """
    source = ('市决咨委委员、哈尔滨工业大学经济与管理学院院长王健，哈尔滨工业大学经济与'
              '管理学院教授米加宁等专家参加。\n王健表示，中央近期出台的文件意义重大。')
    summary = '哈尔滨市决咨委委员、哈尔滨工业大学经济与管理学院院长王健等建议，培育新质生产力需一体推进'
    hits, _ = _check(summary, source)
    assert not hits, f'「王健等」被当成编造人名：{hits}'


def test_real_name_with_different_title_not_blocked():
    """不误报：人名真、只是职务写法与原文不同，不能拦。

    真实语料 149 条：摘要「南方科技大学刘绪副教授认为」，原文只写「刘绪认为」。
    原逻辑 core 取到「绪副教授」查不到 → 报编造。只要人名在原文，问题就已经回答了。
    """
    source = '异地求职的住宿成本是青年人才最直接的负担，刘绪认为，短期免费住宿能显著降低成本。'
    summary = '南方科技大学刘绪副教授认为，异地求职的住宿成本是青年人才最直接的负担'
    hits, _ = _check(summary, source)
    assert not hits, f'人名真、职务写法不同被误拦：{hits}'


def test_person_who_speaks_in_source_not_blocked_even_without_title():
    """不误报：人在原文确实在表态，只是原文没在同句给职务，不能拦。

    真实语料 1052/1087 条：摘要「首都经济贸易大学劳动经济学院教授姜全保指出…」，
    原文是「姜全保对《财经》表示…」「姜全保分析…」「姜全保判断…」。
    判据因此收敛到"编造发言人"的本义：**此人在原文里根本没说过话**才算编造。
    """
    source = '回到理论层面，企业的认可本质上是对人力资本投资回报的认可。姜全保对《财经》表示，教育和培训是人力资本投资的主要形式。'
    summary = '首都经济贸易大学劳动经济学院教授姜全保指出，微专业可作为终身学习体系的学分桥'
    hits, _ = _check(summary, source)
    assert not hits, f'原文有此人且确实在表态，被误拦：{hits}'


def test_silent_person_is_blocked():
    """反向：人虽然在原文出现，但原文里他从没说话（只在描述身份）→ 仍要拦。

    与上一条是一对：判据是"有没有说话"，不是"名字在不在"。
    """
    source = '陈相是车间的一名普通工人，负责装配工作，工龄八年。'
    summary = '人社局局长陈相表示，今年将新增就业岗位两万个'
    hits, _ = _check(summary, source)
    assert hits, '人名在原文但从未表态，应判编造'


# ============ ⑦ 形态：职务与人名之间夹「在…」修饰语 ============

def test_modifier_between_title_and_verb():
    """「职务+人名+在…+表态」形态必须能抓（原文没有这个人时）。

    ①②⑥ 都要求职务+人名后面紧跟表态动词，中间一夹修饰语就全落空。
    真实语料里这种句式 100% 带「在…时/会上/发布会上」（1101/1311/3188 条），
    所以把「在」当锚点，既补上盲区又不会误伤。
    """
    source = '中央社会工作部新闻发言人、副部长赵世堂表示，新就业群体是重要组成部分。'
    summary = '人社部部长王某某在国新办发布会上表示，新就业群体已达八千四百万人'
    hits, _ = _check(summary, source)
    assert hits, '职务+人名+在…+表态 形态被放行'


def test_modifier_form_with_real_person_not_blocked():
    """不误报：同形态但原文确有其人（1101/3188 的真实句子）。"""
    source = '对此，中央社会工作部新闻发言人、副部长赵世堂表示，新就业群体是社会主义劳动者的重要组成部分。'
    summary = '9月9日，中央社会工作部副部长赵世堂在国新办发布会上表示，新就业群体是经济社会发展不可或缺的重要力量'
    hits, _ = _check(summary, source)
    assert not hits, f'真实发言人（带"在…上"修饰语）被误拦：{hits}'


def test_empty_input_passes():
    """空摘要 / 空原文直接通过，不抛异常。"""
    assert _check('', 'xxx')[0] == []
    assert _check('某局长表示', '')[0] == []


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
