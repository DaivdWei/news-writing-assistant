"""一键恢复：把 backend 代码回滚到指定备份（2026-12-05）。

用法：
    python tools/restore_backup.py              # 恢复到最近一次备份
    python tools/restore_backup.py 20261205_104121   # 恢复到指定备份
    python tools/restore_backup.py --list       # 列出所有备份

为什么需要它（用户 2026-12-05 要求「先备份，保证能恢复」）：
下一步要连删四处闸门、改提示词参数，都是动主流程的手术。
没有一条命令能退回原状，就不敢动。
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKUP_DIR = ROOT / 'data' / 'backup'
BACKEND = ROOT / 'backend'
FILES = ['generator.py', 'hard_rules.py', 'source_resolver.py', 'classifier.py']


def list_backups():
    if not BACKUP_DIR.exists():
        print('没有任何备份')
        return []
    items = sorted([d for d in BACKUP_DIR.iterdir() if d.is_dir()], reverse=True)
    if not items:
        print('没有任何备份')
        return []
    latest = (BACKUP_DIR / 'LATEST.txt').read_text(encoding='utf-8').strip() if (BACKUP_DIR / 'LATEST.txt').exists() else ''
    for d in items:
        mark = ' ← 最近' if d.name == latest else ''
        n = len(list(d.glob('*.py')))
        print(f'  {d.name}  ({n} 个 py 文件){mark}')
    return items


def restore(tag: str = ''):
    if not tag:
        f = BACKUP_DIR / 'LATEST.txt'
        if not f.exists():
            print('找不到 LATEST.txt，请用 --list 看有哪些备份')
            return False
        tag = f.read_text(encoding='utf-8').strip()

    src = BACKUP_DIR / tag
    if not src.exists():
        print(f'备份不存在: {src}')
        return False

    done = []
    for name in FILES:
        s = src / name
        if not s.exists():
            continue
        # 恢复前先把当前文件另存，防止"恢复了一个不该恢复的版本"
        cur = BACKEND / name
        if cur.exists():
            shutil.copy2(cur, src / f'{name}.before-restore')
        shutil.copy2(s, cur)
        done.append(name)

    print(f'✅ 已从 {tag} 恢复 {len(done)} 个文件：{", ".join(done)}')
    print('   （恢复前的版本已存为 *.before-restore，可再退回）')
    return True


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--list':
        list_backups()
    else:
        restore(sys.argv[1] if len(sys.argv) > 1 else '')
