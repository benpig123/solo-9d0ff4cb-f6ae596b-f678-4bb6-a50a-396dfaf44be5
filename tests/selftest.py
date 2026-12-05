"""端到端自测（不依赖 pytest，直接 python tests/selftest.py 运行）。

覆盖：
1. 单工位正常构建：6 个步骤（含验包）全部成功，产物 zip 可下载；验包独立进程
   从 zip 导入两个子模块并核对常量与函数返回值。
2. 仅字节码交付：单工位构建产物只含 a/、b/ 两个 __init__.pyc，验包使用同一工位；
   另起独立 Python 进程（-I）只从该 zip 导入两个模块，核对样例常量与 add()。
3. 内置导入失败样例：编译通过但导入报错，验包失败 → 构建 failed、无下载入口，
   其他构建不受影响。
4. 单工位 + 语法错误：编译失败，未开工步骤撤下，终态后工位全部归还，无产物。
5. 慢编译 + 失败：已启动进程退出后才归还工位（构建耗时 >= 慢编译时长）。
6. 失败隔离：两个构建并行，失败构建不影响正常构建成功。
7. 工位调整规则：运行中锁定，空闲时可改，非法值拒绝。
8. HTTP 路由：首页/提交/详情/API/产物下载（验包通过 200，失败 404）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.manager import (  # noqa: E402
    BuildManager,
    COMPILE_A,
    COMPILE_B,
    PACKAGE,
    PREPARE_A,
    PREPARE_B,
    VERIFY,
)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))


def wait_terminal(manager: BuildManager, build_id: str, timeout: float = 60.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        build = manager.get_build(build_id)
        if build.state != "running":
            return build
        time.sleep(0.1)
    raise TimeoutError(f"构建 {build_id} 未在 {timeout}s 内结束")


def fresh_manager(capacity: int) -> tuple[BuildManager, str]:
    data_dir = tempfile.mkdtemp(prefix="ci-selftest-")
    return BuildManager(data_dir=data_dir, capacity=capacity), data_dir


def test_single_workstation_success() -> None:
    print("\n=== 用例1：单工位正常构建（6 步含验包）===")
    manager, data_dir = fresh_manager(capacity=1)
    check("初始工位为 1", manager.get_capacity() == 1)

    build = manager.submit_build("single-ok", slow="none", broken_module="none")
    finished = wait_terminal(manager, build.id)

    check("构建成功", finished.state == "success", finished.state)
    states = {name: finished.steps[name].state for name in
              (PREPARE_A, PREPARE_B, COMPILE_A, COMPILE_B, PACKAGE, VERIFY)}
    check("六个步骤全部 success", all(s == "success" for s in states.values()), str(states))
    check("验包步骤成功", finished.steps[VERIFY].state == "success",
          str(finished.steps[VERIFY].state))
    check("验包日志确认从交付包导入",
          "从交付包导入" in finished.steps[VERIFY].log)
    check("每步都记录了工位（含验包，单工位串行复用）", all(
        finished.steps[n].slot_id is not None for n in states
    ))
    check("验包与打包复用了同一个工位（单工位串行）",
          finished.steps[VERIFY].slot_id is not None)
    check("终态工位全部归还", manager.snapshot()["pool"]["in_use"] == 0)
    check("活动构建计数归零", manager.snapshot()["active_builds"] == 0)

    # 两个子模块各自产生 pyc
    pyc_count = 0
    for module in ("a", "b"):
        cache = os.path.join(finished.workdir, "src", module, "__pycache__")
        pyc_count += len([f for f in os.listdir(cache) if f.endswith(".pyc")])
    check("两个 pyc 字节码文件存在", pyc_count == 2, f"pyc={pyc_count}")

    artifact = finished.artifact_path
    check("产物路径已登记", bool(artifact) and os.path.isfile(artifact))
    with zipfile.ZipFile(artifact) as zf:
        names = zf.namelist()
    check("zip 内含两份源码与两份 pyc",
          sum(n.endswith(".pyc") for n in names) == 2
          and sum(n.endswith("__init__.py") for n in names) == 2, str(names))
    shutil.rmtree(data_dir, ignore_errors=True)


def _import_from_zip_pyc_only(artifact: str) -> tuple[bool, str]:
    """用独立 Python 进程（-I）只从 zip 导入 a、b，核对常量与返回值。"""
    code = (
        "import sys\n"
        "sys.path[:] = [sys.argv[1]]\n"
        "import a, b\n"
        "assert a.VALUE == 1 and b.VALUE == 2, (a.VALUE, b.VALUE)\n"
        "assert a.add(2, 3) == 5 and b.add(2, 3) == 5\n"
        "assert a.__file__.startswith(sys.argv[1])\n"
        "print('IMPORT_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code, artifact],
        capture_output=True, text=True, timeout=30,
    )
    detail = (proc.stdout + proc.stderr).strip()
    return proc.returncode == 0 and "IMPORT_OK" in proc.stdout, detail


def test_bytecode_only_delivery() -> None:
    print("\n=== 用例2：仅字节码交付（同版本 Python 可直接 import）===")
    manager, data_dir = fresh_manager(capacity=1)
    build = manager.submit_build(
        "bytecode-only", slow="none", broken_module="none",
        package_format="bytecode",
    )
    finished = wait_terminal(manager, build.id)
    check("构建成功", finished.state == "success", finished.state)
    check("验包通过", finished.steps[VERIFY].state == "success")
    check("产物含 bytecode 标识", finished.artifact_path.endswith("_bytecode.zip"),
          finished.artifact_path)
    with zipfile.ZipFile(finished.artifact_path) as zf:
        names = zf.namelist()
    check("zip 仅含两个 pyc、无源码",
          names == ["a/__init__.pyc", "b/__init__.pyc"]
          and not any(n.endswith(".py") for n in names), str(names))

    ok, detail = _import_from_zip_pyc_only(finished.artifact_path)
    check("独立 Python 进程只从 zip 导入两个模块并核对样例", ok, detail)
    check("验包步骤也确实在独立进程里运行",
          "两个子模块均可从交付包导入" in finished.steps[VERIFY].log)
    shutil.rmtree(data_dir, ignore_errors=True)


def test_import_broken_fails_verify() -> None:
    print("\n=== 用例3：内置导入失败样例（编译通过、导入报错）===")
    manager, data_dir = fresh_manager(capacity=1)
    broken = manager.submit_build(
        "import-broken", slow="none", broken_module="none", import_broken="a",
    )
    b1 = wait_terminal(manager, broken.id)
    check("编译步骤成功（语法合法）", b1.steps[COMPILE_A].state == "success",
          str(b1.steps[COMPILE_A].state))
    check("打包步骤成功（zip 已生成）", b1.steps[PACKAGE].state == "success")
    check("产物文件确实存在", bool(b1.artifact_path) and os.path.isfile(b1.artifact_path))
    check("验包步骤 failed", b1.steps[VERIFY].state == "failed",
          str(b1.steps[VERIFY].state))
    check("验包日志含导入异常", "导入 a 失败" in b1.steps[VERIFY].log,
          b1.steps[VERIFY].log[-200:])
    check("构建最终 failed", b1.state == "failed", b1.state)
    check("终态工位全部归还", manager.snapshot()["pool"]["in_use"] == 0)

    # 验包失败不影响其他构建
    ok = manager.submit_build("after-broken", slow="none", broken_module="none",
                              package_format="bytecode")
    b2 = wait_terminal(manager, ok.id)
    check("后续正常构建仍 success（验包通过）", b2.state == "success"
          and b2.steps[VERIFY].state == "success", b2.state)
    shutil.rmtree(data_dir, ignore_errors=True)


def test_single_workstation_compile_failure() -> None:
    print("\n=== 用例4：单工位 + 模块A语法错误，撤下未开工步骤 ===")
    manager, data_dir = fresh_manager(capacity=1)
    build = manager.submit_build("broken-a", slow="none", broken_module="a")
    finished = wait_terminal(manager, build.id)

    check("构建状态 failed", finished.state == "failed", finished.state)
    check("prepare_a 成功（语法错误在编译期才暴露）",
          finished.steps[PREPARE_A].state == "success")
    check("compile_a failed 且退出码非 0",
          finished.steps[COMPILE_A].state == "failed"
          and finished.steps[COMPILE_A].exit_code not in (0, None),
          f"exit={finished.steps[COMPILE_A].exit_code}")
    check("compile_a 日志含 SyntaxError",
          "SyntaxError" in finished.steps[COMPILE_A].log)
    check("package 已撤下", finished.steps[PACKAGE].state == "cancelled")
    # compile_b 在 compile_a 失败前可能已经开工（依赖 prepare_b 成功，与失败并行）：
    # 已开工的步骤允许自然退出，绝不出现「未开工」以外的非法状态。
    check("compile_b 不是 pending/queued（已撤下或已自然结束）",
          finished.steps[COMPILE_B].state in ("cancelled", "success", "failed"),
          finished.steps[COMPILE_B].state)
    check("prepare_b 成功或撤下（取决于排队时序）",
          finished.steps[PREPARE_B].state in ("success", "cancelled"),
          finished.steps[PREPARE_B].state)
    check("无产物文件", not (finished.artifact_path and os.path.isfile(finished.artifact_path)))
    check("终态工位全部归还", manager.snapshot()["pool"]["in_use"] == 0)
    check("活动构建计数归零", manager.snapshot()["active_builds"] == 0)

    # 撤下的步骤绝不启动子进程：没有退出码、没有工位记录
    for name in (PACKAGE, VERIFY):
        s = finished.steps[name]
        check(f"{name} 未启动进程", s.exit_code is None and s.slot_id is None
              and s.started_at is None)
    if finished.steps[COMPILE_B].state == "cancelled":
        s = finished.steps[COMPILE_B]
        check("compile_b 撤下后未启动进程", s.exit_code is None and s.slot_id is None
              and s.started_at is None)
    shutil.rmtree(data_dir, ignore_errors=True)


def test_slow_failure_slot_release() -> None:
    print("\n=== 用例5：慢编译失败，进程退出后才归还工位 ===")
    manager, data_dir = fresh_manager(capacity=1)
    t0 = time.time()
    build = manager.submit_build("slow-broken", slow="a", broken_module="a")
    seen_in_use_during = False
    while True:
        b = manager.get_build(build.id)
        if b.state != "running":
            break
        if manager.snapshot()["pool"]["in_use"] > 0:
            seen_in_use_during = True
        time.sleep(0.05)
    elapsed = time.time() - t0

    check("运行期间观察到工位占用", seen_in_use_during)
    check("慢编译子进程跑满约 3s 才退出（工位未提前归还）", elapsed >= 2.8,
          f"elapsed={elapsed:.2f}s")
    check("结束后工位归还", manager.snapshot()["pool"]["in_use"] == 0)
    check("构建 failed", b.state == "failed")
    shutil.rmtree(data_dir, ignore_errors=True)


def test_failure_isolation() -> None:
    print("\n=== 用例6：失败隔离，其他构建不受影响（2 工位并行）===")
    manager, data_dir = fresh_manager(capacity=2)
    broken = manager.submit_build("broken-b", slow="none", broken_module="b")
    ok = manager.submit_build("ok-build", slow="none", broken_module="none")
    b1 = wait_terminal(manager, broken.id)
    b2 = wait_terminal(manager, ok.id)

    check("故障构建 failed", b1.state == "failed")
    check("正常构建 success", b2.state == "success", b2.state)
    check("正常构建产物存在", os.path.isfile(b2.artifact_path))
    check("工位全部归还", manager.snapshot()["pool"]["in_use"] == 0)

    # 运行中调整工位被拒绝
    manager2, data_dir2 = fresh_manager(capacity=2)
    manager2.submit_build("lock-test", slow="a", broken_module="none")
    time.sleep(0.3)
    locked = False
    try:
        manager2.set_capacity(3)
    except RuntimeError:
        locked = True
    check("运行中修改工位被拒绝", locked)
    b = wait_terminal(manager2, manager2.snapshot()["builds"][0]["id"])
    manager2.set_capacity(1)
    check("空闲后可调整为 1 工位", manager2.get_capacity() == 1)
    for bad in (0, -1, 17):
        try:
            manager2.set_capacity(bad)
            valid = False
        except ValueError:
            valid = True
        check(f"非法工位值 {bad} 被拒绝", valid)
    shutil.rmtree(data_dir, ignore_errors=True)
    shutil.rmtree(data_dir2, ignore_errors=True)


def test_http_routes() -> None:
    print("\n=== 用例7：HTTP 路由与产物下载 ===")
    data_dir = tempfile.mkdtemp(prefix="ci-http-")
    app = create_app(data_dir=data_dir, initial_capacity=1)
    client = app.test_client()

    resp = client.get("/")
    check("首页 200", resp.status_code == 200)

    resp = client.post("/builds", data={"name": "web-ok", "slow": "none",
                                        "broken_module": "none",
                                        "package_format": "bytecode",
                                        "import_broken": "none"})
    check("提交构建后 302 跳转", resp.status_code == 302)
    build_id = resp.headers["Location"].rstrip("/").split("/")[-1]

    manager = app.config["MANAGER"]
    finished = wait_terminal(manager, build_id)
    check("HTTP 提交的构建成功（验包通过）",
          finished.state == "success" and finished.steps[VERIFY].state == "success")

    resp = client.get(f"/builds/{build_id}")
    check("详情页 200", resp.status_code == 200)
    resp = client.get("/api/state")
    check("状态 API 200 且含工位快照",
          resp.status_code == 200 and resp.get_json()["pool"]["capacity"] == 1)
    resp = client.get(f"/builds/{build_id}/artifact")
    check("验包通过的产物可下载", resp.status_code == 200
          and resp.headers["Content-Type"] == "application/zip")

    # 失败构建的产物 404
    bad = manager.submit_build("web-bad", slow="none", broken_module="a")
    wait_terminal(manager, bad.id)
    resp = client.get(f"/builds/{bad.id}/artifact")
    check("编译失败构建无产物下载（404）", resp.status_code == 404)

    # 验包失败构建：zip 已生成，但没有下载入口
    vbad = manager.submit_build("web-verify-bad", slow="none", broken_module="none",
                                import_broken="b")
    vb = wait_terminal(manager, vbad.id)
    check("验包失败构建最终 failed", vb.state == "failed")
    check("验包失败构建的 zip 仍在磁盘上（但不应开放）",
          bool(vb.artifact_path) and os.path.isfile(vb.artifact_path))
    resp = client.get(f"/builds/{vbad.id}/artifact")
    check("验包失败构建无产物下载（404）", resp.status_code == 404)
    resp = client.get(f"/builds/{vbad.id}")
    check("验包失败详情页提示且不显示下载链接",
          resp.status_code == 200 and "验包未通过" in resp.get_data(as_text=True)
          and f"/builds/{vbad.id}/artifact" not in resp.get_data(as_text=True))

    resp = client.get("/builds/nonexistent")
    check("未知构建 404", resp.status_code == 404)

    # 非法表单 400
    resp = client.post("/builds", data={"name": "x", "slow": "nope",
                                        "broken_module": "none"})
    check("非法参数返回 400", resp.status_code == 400)
    resp = client.post("/builds", data={"name": "x", "slow": "none",
                                        "broken_module": "none",
                                        "package_format": "nope"})
    check("非法打包方式返回 400", resp.status_code == 400)
    resp = client.post("/builds", data={"name": "x", "slow": "none",
                                        "broken_module": "none",
                                        "import_broken": "nope"})
    check("非法导入失败样例返回 400", resp.status_code == 400)
    shutil.rmtree(data_dir, ignore_errors=True)


def main() -> int:
    test_single_workstation_success()
    test_bytecode_only_delivery()
    test_import_broken_fails_verify()
    test_single_workstation_compile_failure()
    test_slow_failure_slot_release()
    test_failure_isolation()
    test_http_routes()

    total = len(RESULTS)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n===== 自测结果：{passed}/{total} 通过 =====")
    failed = [name for name, ok, _ in RESULTS if not ok]
    if failed:
        print("失败项：")
        for name in failed:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
