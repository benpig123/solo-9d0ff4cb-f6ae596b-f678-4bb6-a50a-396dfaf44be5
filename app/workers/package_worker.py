"""打包阶段 worker：两个子模块均编译成功后，把产物打成可交付的 zip。

用法:
    python package_worker.py <workdir> <artifact_path> <package_format:source|bytecode>

打包布局（zip 内路径，均为顶层包名 a、b）：
    source   -> a/__init__.py + a/__init__.pyc + b/...
    bytecode -> a/__init__.pyc + b/__init__.pyc（仅字节码，离线机可直接导入）

打包前再次校验两个模块的 pyc 都存在，缺一即失败（正常流程下不会发生）。
"""

import os
import sys
import zipfile


def find_pyc(workdir: str, module: str) -> str:
    cache_dir = os.path.join(workdir, "src", module, "__pycache__")
    if not os.path.isdir(cache_dir):
        return ""
    found = sorted(f for f in os.listdir(cache_dir) if f.endswith(".pyc"))
    if not found:
        return ""
    return os.path.join(cache_dir, found[0])


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(
            "usage: package_worker.py <workdir> <artifact_path> <source|bytecode>",
            file=sys.stderr,
        )
        return 2
    workdir, artifact_path, package_format = argv[1], argv[2], argv[3]
    if package_format not in ("source", "bytecode"):
        print(f"[package] package_format 非法: {package_format}", file=sys.stderr)
        return 2
    src_dir = os.path.join(workdir, "src")

    pyc_files: list[tuple[str, str]] = []  # (文件绝对路径, zip 内路径)
    source_files: list[tuple[str, str]] = []
    for module in ("a", "b"):
        pyc = find_pyc(workdir, module)
        if not pyc:
            print(f"[package] 模块 {module} 没有 pyc 文件", file=sys.stderr)
            return 3
        # 统一命名为 __init__.pyc，zip 顶层为 a/、b/ 两个包。
        pyc_files.append((pyc, f"{module}/__init__.pyc"))
        source = os.path.join(src_dir, module, "__init__.py")
        if os.path.isfile(source):
            source_files.append((source, f"{module}/__init__.py"))

    os.makedirs(os.path.dirname(artifact_path), exist_ok=True)
    with zipfile.ZipFile(artifact_path, "w", zipfile.ZIP_DEFLATED) as zf:
        if package_format == "source":
            for full, name in source_files:
                zf.write(full, name)
        for full, name in pyc_files:
            zf.write(full, name)

    with zipfile.ZipFile(artifact_path) as zf:
        bad = zf.testzip()
        if bad is not None:
            print(f"[package] zip 校验失败: {bad}", file=sys.stderr)
            return 4
        names = zf.namelist()

    expected_pyc = {"a/__init__.pyc", "b/__init__.pyc"}
    if not expected_pyc.issubset(names):
        print(f"[package] 产物缺少 pyc: {names}", file=sys.stderr)
        return 5
    if package_format == "bytecode" and any(n.endswith(".py") for n in names):
        print("[package] 仅字节码产物中混入了源码", file=sys.stderr)
        return 5

    print(f"[package] 产物已生成（{package_format}）: {artifact_path}")
    for name in names:
        print(f"  - {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
