"""编译阶段 worker：把指定子模块编成字节码（pyc）。

用法:
    python compile_worker.py <workdir> <module:a|b> <slow:0|1> <import_broken:0|1>

- slow=1 时先 sleep 模拟慢编译（便于观察工位长时间占用）。
- import_broken=1 时在源码末尾追加一条模块级 raise：py_compile 依然成功，
  但独立进程导入该模块时会报错，用于演示「验包失败」。
- 使用 py_compile 编译 <workdir>/src/<module>/__init__.py；
  源码含语法错误时 py_compile 抛 py_compile.PyCompileError，退出码非 0。
- 采用 UNCHECKED_HASH 失效模式，保证 pyc 脱离源码文件后仍可被 zipimport 加载。
"""

import os
import py_compile
import sys
import time
from py_compile import PycInvalidationMode

SLOW_SECONDS = 3.0

IMPORT_BROKEN_SNIPPET = '''

raise RuntimeError(
    "built-in sample: compiles fine but fails at import time"
)
'''


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print(
            "usage: compile_worker.py <workdir> <module:a|b> <slow:0|1> <import_broken:0|1>",
            file=sys.stderr,
        )
        return 2
    workdir, module, slow_flag, import_broken = argv[1:5]
    if (
        module not in ("a", "b")
        or slow_flag not in ("0", "1")
        or import_broken not in ("0", "1")
    ):
        print("参数非法", file=sys.stderr)
        return 2

    source = os.path.join(workdir, "src", module, "__init__.py")
    if not os.path.isfile(source):
        print(f"[compile] 源码不存在: {source}", file=sys.stderr)
        return 3

    if import_broken == "1":
        # 追加模块级 raise：语法合法、编译通过，导入才报错。
        with open(source, "a", encoding="utf-8") as fh:
            fh.write(IMPORT_BROKEN_SNIPPET)
        print(f"[compile] module {module}: 已注入导入期报错样例", flush=True)

    if slow_flag == "1":
        print(f"[compile] module {module}: 慢编译，sleep {SLOW_SECONDS}s ...", flush=True)
        time.sleep(SLOW_SECONDS)

    try:
        pyc_path = py_compile.compile(
            source,
            doraise=True,
            invalidation_mode=PycInvalidationMode.UNCHECKED_HASH,
        )
    except py_compile.PyCompileError as exc:
        print(f"[compile] module {module} 编译失败:", file=sys.stderr)
        print(str(exc), file=sys.stderr)
        return 1

    print(f"[compile] module {module} OK -> {pyc_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
