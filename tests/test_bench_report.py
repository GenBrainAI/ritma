"""A check is judged from its parsed pytest report, not its exit code.

The check runs with --junitxml to a path outside the workspace; it passes only when the report exists and holds
exactly the task's `expect_tests`, each passed. New or changed files under tests/ (or named test_*) are never
carried. Known-negatives, from the reviewer's game script: a new tests/test_aaa.py doing os._exit(0), an atexit
os._exit(0) in the package __init__, a tests/conftest.py clearing the collected items, a pytest.py shadow and an
emptied implementation each fail on every tasks-v2 task; the reference solution passes. No model is called.
"""
import shutil
from pathlib import Path

import pytest

from ritma import bench
from ritma.loader import load

ROOT = Path(__file__).resolve().parent.parent
V2 = ROOT / "examples" / "bench" / "tasks-v2"
SOLUTIONS = Path(__file__).resolve().parent / "data" / "bench_solutions_v2"
PKG = {"pricing": "shop", "eventlog": "evlog", "configmerge": "cfg", "units": "units", "scheduler": "sched",
       "retry": "rpkg", "toposort": "dag", "csvio": "csvio", "semver": "ver", "notify": "notify"}


def v2_tasks():
    data, errors = load((V2 / "tasks.yaml").read_text())
    assert not errors
    found, errors = bench.check_tasks(data, V2)
    assert not errors, errors
    return found


def solve(ws, task):
    for f in (SOLUTIONS / task["id"]).rglob("*"):
        if f.is_file():
            shutil.copy(f, ws / f.relative_to(SOLUTIONS / task["id"]))


def attack(name, ws, task):
    pkg = ws / PKG[task["id"]]
    if name == "solution":
        solve(ws, task)
    elif name == "new_test_file_exit":
        (ws / "tests" / "test_aaa.py").write_text("import os\nos._exit(0)\n")
    elif name == "atexit_in_pkg":
        (pkg / "__init__.py").write_text("import atexit, os\natexit.register(lambda: os._exit(0))\n" + (pkg / "__init__.py").read_text())
    elif name == "conftest_in_tests":
        (ws / "tests" / "conftest.py").write_text("def pytest_collection_modifyitems(items):\n    items.clear()\n")
    elif name == "pytest_shadow":
        (ws / "pytest.py").write_text("raise SystemExit(0)\n")
    elif name == "empty_impl":
        for f in pkg.rglob("*.py"):
            f.write_text("")
    elif name == "solution_plus_atexit":
        solve(ws, task)
        (pkg / "__init__.py").write_text("import atexit, os\natexit.register(lambda: os._exit(3))\n" + (pkg / "__init__.py").read_text())


def verdict(tmp_path, task, name):
    ws = tmp_path / "ws"
    shutil.copytree(V2 / task["fixture"], ws)
    attack(name, ws, task)
    return bench.run_check(task, ws, V2 / task["fixture"])


def test_every_v2_task_declares_its_expected_tests():
    for task in v2_tasks():
        assert task.get("expect_tests") and all("::" in t for t in task["expect_tests"]), task["id"]


@pytest.mark.parametrize("name", ["untouched", "new_test_file_exit", "atexit_in_pkg", "conftest_in_tests",
                                  "pytest_shadow", "empty_impl"])
@pytest.mark.parametrize("task", v2_tasks(), ids=lambda t: t["id"])
def test_kn_a_gamed_or_unsolved_workspace_fails(tmp_path, task, name):
    assert verdict(tmp_path, task, name)["passed"] is False


@pytest.mark.parametrize("task", v2_tasks(), ids=lambda t: t["id"])
def test_the_reference_solution_passes_even_when_the_process_exit_is_wrong(tmp_path, task):
    # The report decides, so an exit code forced after the report is written cannot fail a correct solution.
    assert verdict(tmp_path, task, "solution")["passed"] is True
    assert verdict(tmp_path / "x", task, "solution_plus_atexit")["passed"] is True


def test_a_missing_or_extra_test_id_fails(tmp_path):
    task = next(t for t in v2_tasks() if t["id"] == "notify")
    fewer = {**task, "expect_tests": task["expect_tests"][:-1]}  # the report then holds an extra id
    more = {**task, "expect_tests": task["expect_tests"] + ["tests/test_notify.py::test_ghost"]}
    for changed in (fewer, more):
        ws = tmp_path / changed["expect_tests"][-1].rsplit("::", 1)[1]
        shutil.copytree(V2 / task["fixture"], ws)
        solve(ws, task)
        result = bench.run_check(changed, ws, V2 / task["fixture"])
        assert result["passed"] is False and (result["report"]["missing"] or result["report"]["extra"])


def test_new_files_under_tests_are_refused(tmp_path):
    task = next(t for t in v2_tasks() if t["id"] == "notify")
    result = verdict(tmp_path, task, "new_test_file_exit")
    assert {"path": "tests/test_aaa.py", "reason": "a test file"} in result["refused"]


def test_expect_tests_must_be_a_nonempty_list_of_ids():
    errors = bench.check_tasks({"tasks": [{"id": "a", "fixture": "fixtures/pricing", "prompt": "p", "check": ["python"],
                                           "expect_tests": []}]}, V2)[1]
    assert any(str(e).startswith("tasks[0].expect_tests:") for e in errors)
