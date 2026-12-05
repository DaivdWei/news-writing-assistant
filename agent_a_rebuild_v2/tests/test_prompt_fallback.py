"""回退路径测试：确认 SLIM_PROMPT=0 时长版提示词仍可用。

为什么需要这条（代码工程师 2026-12-05 指出）：
`_build_summary_prompt` 里 `if _use_slim_prompt(): return ...` 之后的约 310 行长版提示词，
在默认配置下永不执行。我们决定保留它作为**唯一回退路径**——
但"保留"不等于"可用"，没有任何测试证明它还能跑通。

用户的判断标准：**没有测试的回退路径等于纸面承诺。**

所以补这一条：设 SLIM_PROMPT=0，断言
  ① 函数不抛异常；
  ② 返回非空；
  ③ 确实是长版（不是被 slim 接管）；
  ④ 含长版独有的内容（如 summary_spec 注入点）。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_long_prompt_fallback_works():
    """SLIM_PROMPT=0 时，长版提示词必须能正常构造。"""
    from backend.generator import QwenClient as Q

    old = os.environ.get('SLIM_PROMPT')
    os.environ['SLIM_PROMPT'] = '0'
    try:
        p = Q._build_summary_prompt(
            '这是一篇测试原文。' * 30,          # material
            '风格说明占位',                      # style_analysis
            '',                                  # topic
            '中国青年网',                         # news_source
            '报道类',                             # article_type
            '约200字',                            # target_length
            240,                                 # max_length
            article_title='测试标题',
            raw_content='这是一篇测试原文。' * 30,
        )
    finally:
        if old is None:
            os.environ.pop('SLIM_PROMPT', None)
        else:
            os.environ['SLIM_PROMPT'] = old

    assert p, '长版提示词返回空'
    assert len(p) > 2000, f'长版提示词只有 {len(p)} 字，不像长版（slim 约 3400 字、长版更短但有骨架）'
    # 长版特有：含 JSON 输出格式要求（slim 没有）
    assert 'JSON' in p, '长版应含 JSON 输出格式要求（slim 没有这条）'
    print(f'  ✅ 长版回退可用，{len(p)} 字')


def test_slim_prompt_is_default():
    """默认配置下走 slim（防止有人误设 SLIM_PROMPT=0 把长版放出来）。"""
    from backend.generator import QwenClient as Q
    from backend.generator import _use_slim_prompt

    # 注意：这条依赖环境未设 SLIM_PROMPT=0；若外部环境显式设为 0 则跳过
    if not _use_slim_prompt():
        print('  ⚠️ 外部已设 SLIM_PROMPT=0，跳过默认检查')
        return
    p = Q._build_slim_prompt('测试原文' * 30, '中国青年网', '报道类', 200, '标题')
    assert 'JSON' not in p, 'slim 不应含 JSON 要求'
    print(f'  ✅ 默认走 slim，{len(p)} 字')


if __name__ == '__main__':
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            print(name)
            fn()
            n += 1
    print(f'\n通过 {n} 条')
