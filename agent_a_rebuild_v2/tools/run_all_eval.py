"""一键跑完全套评测（欠费恢复后直接执行）。

用法：
    python tools/run_all_eval.py

依次做：
    1. 主集 120 条生成 → 四维评分
    2. 难例集 30 条生成 → 四维评分
    3. 输出合并报表

费用约 5 元（qwen4-max：10元/百万输入 + 30元/百万输出）。
耗时约 25 分钟。
"""
import subprocess
import sys
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def run(desc, args):
    print(f'\n{"="*60}\n{desc}\n{"="*60}')
    r = subprocess.run([PY] + args, cwd=BASE)
    if r.returncode != 0:
        print(f'!! 失败: {desc}')
        return False
    return True


def check_api():
    sys.path.insert(0, BASE)
    from backend.llm_client import build_client_from_config
    r = build_client_from_config().chat([{'role': 'user', 'content': 'ok'}])
    return r.ok, (r.error or '')[:200]


def main():
    ok, err = check_api()
    if not ok:
        print(f'⚠️  API 不可用，先解决再跑：\n   {err}')
        return 1
    print('✓ API 正常，开始跑评测')

    steps = [
        ('① 主集 120 条生成', ['tools/run_verify3.py', '--tag', 'v4main',
                              '--set', 'eval_v4/set_report.json']),
        ('② 主集四维评分', ['tools/judge_4d.py', '--gen', 'verify3_v4main.json',
                          '--set', 'eval_v4/set_report.json',
                          '--out', 'judge_v4main.json']),
        ('③ 难例集 30 条生成', ['tools/run_verify3.py', '--tag', 'v4hard',
                              '--set', 'eval_v4/set_hard.json']),
        ('④ 难例集四维评分', ['tools/judge_4d.py', '--gen', 'verify3_v4hard.json',
                            '--set', 'eval_v4/set_hard.json',
                            '--out', 'judge_v4hard.json']),
    ]
    for desc, args in steps:
        if not run(desc, args):
            return 1
    print('\n✓ 全部完成。结果：')
    print('  data/cache/judge_v4main.json  （主集四维分）')
    print('  data/cache/judge_v4hard.json  （难例集四维分）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
