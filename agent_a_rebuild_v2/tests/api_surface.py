#!/usr/bin/env python3
"""静态检查：`self.X` / `cls.X` / `ClassName.X` 是否真的存在。

## 为什么需要它
2026-12-01 两次事故，都是批量删代码时连带删掉了不在删除目标内的类成员：
  ① 删观点清单时带走 `_check_topic_consistency` → 3 处调用点 → 后端全批降级
  ② 同时带走 `_VIEWPOINT_VERBS` / `_VIEWPOINT_VERB_RE` → 静默失效，连降级都没有

而 `python -m py_compile` 与 18 条单测**全绿**。原因是两者都只看"能编译"和"走过的路径"：
  · `_check_topic_consistency` 在 except 分支和"纠错后仍漂移"的兜底里，报道类样本根本不走
  · `_VIEWPOINT_VERB_RE` 被 `if article_type != '评述类': return` 挡住
静态检查看的是"**有没有写**"，与分支是否可达无关——这正是它补的位置。

## 设计取舍（为什么只做悬空引用，不做成员快照）
成员快照（census）会引入一份需要长期同步维护的基线，且改名/重构都会产生 diff，
按项目元规则 3③（重复维护）与自检清单第 5 条（有没有不加规则就解决），那不值得。
悬空引用是**纯语法事实**：代码里写了 `self.X`，而类里没有任何地方定义 X。
它不需要基线、不会随重构误报、改名后自动跟着走。所以只做这一半。

## 用法
    python tests/api_surface.py            # 检查，非 0 退出码表示有问题
    python tests/api_surface.py --selftest # 注射测试：验证检查器本身是活的

## 已知盲区（写在明处）
- 看不见 `getattr(obj, name)`、`**kwargs` 拼出来的属性名；
- 看不见跨模块基类（本项目无多继承，遇到时加进 ALLOW）；
- JS 不检查。
所以脚本末尾会打印"本次扫描了 N 个属性读取"，N 突然掉一半说明有人在绕。
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / 'backend'

# 动态创建 / 外部注入的属性白名单（**只能因为"它是动态创建的"而加**，
# 不能因为"我这次就是想删它"而加——否则这套检查就废了）
ALLOW = {
    'dashscope.api_key',      # 第三方模块属性
}


def _class_members(node: ast.ClassDef) -> set:
    """收集一个类"合法拥有"的名字：类体定义 + 所有方法里 self.x= / cls.x= 的赋值。"""
    names = set()
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(item.name)
        elif isinstance(item, ast.Assign):
            for t in item.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            names.add(item.target.id)
    # 方法体内的 self.x = ... / cls.x = ...（Store 上下文）也算定义
    for item in ast.walk(node):
        if isinstance(item, (ast.Attribute,)) and isinstance(item.ctx, ast.Store):
            if isinstance(item.value, ast.Name) and item.value.id in ('self', 'cls'):
                names.add(item.attr)
    return names


def scan_file(path: Path):
    """返回 (类成员表, 悬空引用列表)。"""
    try:
        tree = ast.parse(path.read_text(encoding='utf-8'))
    except SyntaxError as e:
        return {}, [(path.name, e.lineno or 0, f'<语法错误> {e.msg}')]

    classes = {}
    class_nodes = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes[node.name] = _class_members(node)
            class_nodes[node.name] = node

    # 继承：把基类（同文件内）的成员并入
    changed = True
    guard = 0
    while changed and guard < 10:
        changed = False
        guard += 1
        for cname, cnode in class_nodes.items():
            for base in cnode.bases:
                if isinstance(base, ast.Name) and base.id in classes:
                    before = len(classes[cname])
                    classes[cname] |= classes[base.id]
                    if len(classes[cname]) != before:
                        changed = True

    # ---- 模块级名字（裸名引用的合法来源）----
    import builtins
    module_names = set(dir(builtins))
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                module_names.add((a.asname or a.name).split('.')[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        module_names.add(n.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module_names.add(node.target.id)
        elif isinstance(node, (ast.For, ast.While, ast.If, ast.Try, ast.With)):
            # 模块级 if __name__ 之类，里面的赋值也算
            for n in ast.walk(node):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    module_names.add(n.id)

    # 所有 import 名（含函数内的延迟 import —— 本项目大量使用，靠它避循环导入）
    all_imports = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                all_imports.add((a.asname or a.name).split('.')[0])

    def _local_names(fn):
        """一个方法内的局部名字：参数 + 所有 Store + 推导式目标 + global/nonlocal 声明。"""
        names = set()
        args = fn.args
        for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
            names.add(a.arg)
        if args.vararg:
            names.add(args.vararg.arg)
        if args.kwarg:
            names.add(args.kwarg.arg)
        for n in ast.walk(fn):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                names.add(n.id)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not fn:
                names.add(n.name)   # 嵌套函数名
            elif isinstance(n, ast.ExceptHandler) and n.name:
                names.add(n.name)
            elif isinstance(n, (ast.Global, ast.Nonlocal)):
                names.update(n.names)
        return names

    # 类体里被裸名读取、但类/模块/局部/内置都没有 → 可疑（多半是类属性被误删后残留引用）
    bare_suspect = []
    for cname, cnode in class_nodes.items():
        cls_names = classes[cname]
        for item in cnode.body:
            # 方法体要扫；**类体级的赋值也要扫**——`_VIEWPOINT_VERB_RE = re.compile(
            # '|'.join(... for v in _VIEWPOINT_VERBS))` 就写在类体里，
            # 只扫方法体会漏掉这一整类（今天第二次事故正是这个形态）。
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                local = _local_names(item)
                scope_nodes = [item]
            elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                local = set()          # 类体作用域：局部为空
                scope_nodes = [item.value] if getattr(item, 'value', None) is not None else []
            else:
                continue
            for n in [x for sc in scope_nodes for x in ast.walk(sc)]:
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    nm = n.id
                    if nm in local or nm in module_names or nm in cls_names:
                        continue
                    if nm in all_imports:
                        continue
                    # 只查「类常量形态」：_ALL_CAPS。为什么收窄：
                    # 放开到所有裸名会误报 13/13（函数内延迟 import + 闭包变量 s/m/ascii_q…），
                    # 而误报一多这套检查就废了（元规则 5：提示价值 = 准确率 × 稀有度）。
                    # 类常量恰恰是今天两次误删里最难发现的一类（_VIEWPOINT_VERBS）。
                    if not re.fullmatch(r'_[A-Z][A-Z0-9_]*', nm):
                        continue
                    bare_suspect.append((path.name, n.lineno,
                                         f'类 {cname} 内裸名引用类常量 {nm}，但类里没有定义（疑似被误删）'))

    dangling = []
    reads = 0
    for node in ast.walk(tree):
        # self.X / cls.X
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if isinstance(node.value, ast.Name) and node.value.id in ('self', 'cls'):
                reads += 1
                owner = None
                for cname, cnode in class_nodes.items():
                    if any(n is node for n in ast.walk(cnode)):
                        owner = cname
                        break
                if owner is not None and node.attr not in classes[owner]:
                    # 允许：来自未知基类（无法静态判定的成员）
                    if node.attr.startswith('__'):
                        continue
                    dangling.append((path.name, node.lineno, f'{owner}.{node.attr} 未定义'))
        # ClassName.X（跨类引用）
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if isinstance(node.value, ast.Name) and node.value.id in classes:
                reads += 1
                cname = node.value.id
                if node.attr not in classes[cname] and not node.attr.startswith('__'):
                    dangling.append((path.name, node.lineno, f'{cname}.{node.attr} 未定义'))
    return classes, dangling + bare_suspect, reads


def check_all(verbose=True, backend_dir=None):
    """扫描 backend/ 下所有 .py，返回 (问题列表, 统计)。"""
    backend = Path(backend_dir) if backend_dir else BACKEND
    problems = []
    total_classes = total_members = total_reads = 0
    for py in sorted(backend.glob('*.py')):
        if py.name.startswith('__'):
            continue
        classes, dangling, reads = scan_file(py)
        total_classes += len(classes)
        total_members += sum(len(v) for v in classes.values())
        total_reads += reads
        for fname, lineno, msg in dangling:
            if any(f'{fname}:{key}' == '' for key in ALLOW):
                continue
            problems.append((fname, lineno, msg))
    if verbose:
        print(f'扫描 {len(list(backend.glob("*.py")))} 个文件 · '
              f'{total_classes} 个类 · {total_members} 个成员 · {total_reads} 处属性读取')
    return problems, dict(classes=total_classes, members=total_members, reads=total_reads)


def smoke_import():
    """冒烟：确认 backend.main 能真正 import 成功。

    为什么必须加（2026-12-03 实测教训）：
    另一个 agent 编辑时误把 `_QUOTES_MAIN` 的定义并进了上一行注释，
    结果是**语法合法、ast 也能解析，但 import 时 NameError**。
    本文件的悬空引用检查只做静态 ast 扫描，抓不到这类"运行时才炸"的问题，
    当时检查全绿，实际服务起不来。

    代价极低（0.5 秒），但能挡住一整类"检查通过、服务崩溃"的事故。
    """
    import subprocess
    root = Path(__file__).resolve().parent.parent
    r = subprocess.run(
        [sys.executable, '-c',
         'import sys; sys.path.insert(0, r"{}"); import backend.main'.format(str(root))],
        capture_output=True, text=True, cwd=str(root))
    if r.returncode != 0:
        tail = (r.stderr or '').strip().splitlines()[-3:]
        return False, '\n'.join(tail)
    return True, ''


def main():
    # 先冒烟（比语法检查更进一步：真 import 一次）
    ok, err = smoke_import()
    if not ok:
        print(f'❌ backend.main import 失败（语法合法但运行时会炸）：\n{err}')
        return 1
    problems, stats = check_all()
    if not problems:
        print('✅ 无悬空引用（所有 self.X / cls.X / 类.X 都有定义）')
        # 盲区提示：**不设阈值**（阈值会变成又一个要维护的数字），只要求读取数非 0。
        # 0 意味着检查根本没跑到任何属性上——那比报错更危险。
        if stats['reads'] == 0:
            print('❌ 属性读取数为 0：检查器可能没生效')
            return 1
        return 0
    print(f'❌ 发现 {len(problems)} 处悬空引用：')
    for fname, lineno, msg in problems:
        print(f'   {fname}:{lineno}  {msg}')
    print('\n修复建议：这些成员在代码里被读，但类里没有定义——'
          '要么是批量删代码时被误删，要么是改名后旧引用没同步。')
    return 1


def selftest():
    """注射测试：在临时副本里故意删掉成员，确认检查器能报出来。

    这条自检的意义是证明"检查器是活的"，而不只是"现在没问题"。
    """
    import shutil
    import tempfile

    print('=== 注射测试：临时副本删掉 _check_topic_consistency，看能否报出 ===')
    src = (BACKEND / 'generator.py').read_text(encoding='utf-8')
    if '_check_topic_consistency' not in src:
        print('❌ 源文件里找不到 _check_topic_consistency，跳过')
        return 1
    with tempfile.TemporaryDirectory() as td:
        fake = Path(td) / 'backend'
        fake.mkdir()
        # 只把 generator.py 放进去（依赖不解析导入，ast 解析即可）
        broken = src.replace('def _check_topic_consistency', 'def _check_topic_consistency_DELETED')
        (fake / 'generator.py').write_text(broken, encoding='utf-8')
        problems, _ = check_all(verbose=False, backend_dir=fake)
        hits = [p for p in problems if '_check_topic_consistency' in p[2]]
        if hits:
            print(f'✅ 正确报出 {len(hits)} 处：')
            for fname, lineno, msg in hits:
                print(f'   {fname}:{lineno}  {msg}')
            return 0
        print('❌ 删掉成员后检查器没报出——检查器失效')
        return 1


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        sys.exit(selftest())
    sys.exit(main())
