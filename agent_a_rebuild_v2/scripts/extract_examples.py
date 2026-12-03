"""
范文提取脚本（独立运行）
批量提取老站 examples/ 下 41 份 docx 的舆情条目并按双分类写入缓存。
也可由后端 /api/examples/load 自动调用。运行：python scripts/extract_examples.py
"""
import sys
from pathlib import Path

# 允许脚本直接运行（把项目根目录加入路径，以 backend.xxx 方式导入）
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.example_loader import extract_examples, build_style_profiles  # noqa: E402


def main():
    print("[1/2] 正在提取范文条目 ...")
    stat = extract_examples()
    print(f"     共提取 {stat['total']} 条（报道类 {stat['report']} / 评述类 {stat['comment']}），"
          f"来自 {stat['files']} 份文档")

    print("[2/2] 正在构建双分类风格档案 ...")
    prof = build_style_profiles(force=True)
    print(f"     报道类样本 {prof['report_count']} 条，评述类样本 {prof['comment_count']} 条")
    print(f"     通义千问可用：{prof['qwen_available']}（不可用则使用本地风格统计）")
    print("完成。")


if __name__ == "__main__":
    main()
