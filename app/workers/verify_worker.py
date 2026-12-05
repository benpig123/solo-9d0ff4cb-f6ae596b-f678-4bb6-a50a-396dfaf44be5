"""验包 worker：启动独立 Python 进程，只从待交付 ZIP 导入两个子模块并核对样例。

用法:
    python verify_worker.py <artifact_zip> <package_format:source|bytecode> <a=1,b=2>

- 进程以 `python -I` 方式启动（隔离模式），sys.path 只保留待交付 ZIP 与 Python
  标准库路径，绝不回落到构建工作区里的源码。
- 依次导入 a、b 两个顶层包（zip 内布局 a/__init__.pyc、b/__init__.pyc），核对：
    * 模块的 __file__ 确实位于 ZIP 内；
    * VALUE 常量等于期望值（与 prepare_worker 生成的样例一致）；
    * add(x, y) 的返回值符合预期。
- bytecode 交付格式下额外断言：ZIP 内含且仅含 pyc 类文件，不含任何 .py 源码。
- 任一断言失败以非零退出码结束，构建即视为验包失败。
"""

import os
import sys
import zipfile

from typing import Optional


def _fail(message: str) -> int:
    print(f"[verify] FAIL: {message}", file=sys.stderr, flush=True)
    return 1


def _check_zip_layout(artifact: str, package_format: str) -> Optional[str]:
    """校验交付包结构，成功返回 None，失败返回错误描述；错误由调用方统一输出。"""
    try:
        with zipfile.ZipFile(artifact) as zf:
            bad = zf.testzip()
            if bad is not None:
                return f"zip 内容损坏: {bad}"
            names = zf.namelist()
    except (OSError, zipfile.BadZipFile) as exc:
        return f"无法读取交付包: {exc}"

    for module in ("a", "b"):
        expected = f"{module}/__init__.pyc"
        if expected not in names:
            return f"交付包缺少 {expected}，现有: {names}"
    py_sources = [n for n in names if n.endswith(".py")]
    if package_format == "bytecode" and py_sources:
        return f"仅字节码交付包中混入源码: {py_sources}"
    print(f"[verify] 交付包内容（{package_format}）:")
    for name in names:
        print(f"  - {name}")
    return None


def _set_isolated_path(artifact: str) -> None:
    """sys.path 只保留交付 ZIP 与标准库路径。"""
    stdlib_paths = [
        p for p in sys.path
        if p in (os.path.dirname(os.__file__), os.path.dirname(zipfile.__file__))
    ]
    sys.path[:] = [artifact] + stdlib_paths


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(
            "usage: verify_worker.py <artifact_zip> <source|bytecode> <a=1,b=2>",
            file=sys.stderr,
        )
        return 2
    artifact, package_format, expected_spec = argv[1], argv[2], argv[3]
    if package_format not in ("source", "bytecode"):
        return _fail(f"package_format 非法: {package_format}")
    if not os.path.isfile(artifact):
        return _fail(f"交付包不存在: {artifact}")

    expected: dict[str, int] = {}
    for part in expected_spec.split(","):
        if not part:
            continue
        module, _, value = part.partition("=")
        try:
            expected[module] = int(value)
        except ValueError:
            return _fail(f"期望值非法: {part}")

    layout_error = _check_zip_layout(artifact, package_format)
    if layout_error:
        return _fail(layout_error)

    _set_isolated_path(artifact)
    print(f"[verify] 独立进程 sys.path = {sys.path}", flush=True)

    ok = True
    for module_name in ("a", "b"):
        try:
            module = __import__(module_name)
        except Exception as exc:  # 导入期任何异常都算验包失败
            print(f"[verify] 导入 {module_name} 失败: {type(exc).__name__}: {exc}",
                  file=sys.stderr, flush=True)
            ok = False
            continue

        module_file = getattr(module, "__file__", "")
        if not str(module_file).startswith(artifact):
            print(f"[verify] 模块 {module_name} 不是从交付包加载的: {module_file}",
                  file=sys.stderr, flush=True)
            ok = False
        value = getattr(module, "VALUE", object())
        if value != expected.get(module_name):
            print(f"[verify] 模块 {module_name} VALUE={value!r}，期望 {expected.get(module_name)!r}",
                  file=sys.stderr, flush=True)
            ok = False
        add = getattr(module, "add", None)
        if not callable(add):
            print(f"[verify] 模块 {module_name} 缺少可调用的 add", file=sys.stderr, flush=True)
            ok = False
        else:
            try:
                result = add(2, 3)
            except Exception as exc:
                print(f"[verify] 模块 {module_name} add(2,3) 抛错: {exc}",
                      file=sys.stderr, flush=True)
                ok = False
            else:
                if result != 5:
                    print(f"[verify] 模块 {module_name} add(2,3)={result!r}，期望 5",
                          file=sys.stderr, flush=True)
                    ok = False
                print(f"[verify] 模块 {module_name}: file={module_file} VALUE={value!r} "
                      f"add(2,3)={result!r}", flush=True)

    if not ok:
        return 1
    print("[verify] 两个子模块均可从交付包导入，常量与函数返回值核对通过。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
