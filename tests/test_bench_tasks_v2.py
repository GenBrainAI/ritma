"""tasks-v2: each check fails on the untouched fixture and passes with its reference solution; tests are protected.

The reference solutions live in tests/data/bench_solutions_v2/<task>/<path>, outside the fixtures, so no run
can read them. No model is called.
"""
import shutil
from pathlib import Path

import pytest

from ritma import bench
from ritma.loader import load

V2 = Path(__file__).resolve().parent.parent / "examples" / "bench" / "tasks-v2"
SOLUTIONS = Path(__file__).resolve().parent / "data" / "bench_solutions_v2"


def v2_tasks():
    data, errors = load((V2 / "tasks.yaml").read_text())
    assert not errors
    found, errors = bench.check_tasks(data, V2)
    assert not errors, errors
    return found


def test_ten_multi_file_tasks_with_every_test_file_protected():
    tasks = v2_tasks()
    assert len(tasks) == 10
    for task in tasks:
        fixture = V2 / task["fixture"]
        files = [p for p in fixture.rglob("*") if p.is_file()]
        assert 5 <= len(files) <= 15, task["id"]
        tests = {str(p.relative_to(fixture)) for p in files if p.name.startswith("test_")}
        assert tests and tests == set(task["protect"]), task["id"]
        assert (SOLUTIONS / task["id"]).is_dir() and not (fixture / "solution").exists()


@pytest.mark.parametrize("task", v2_tasks(), ids=lambda t: t["id"])
def test_v2_check_fails_untouched_and_passes_with_its_solution(tmp_path, task):
    # Checks construct their own isolated environment; assertion diagnostics must contain no credentials.
    env = {}
    assert bench.known_negative(task, V2, env) is None  # known negative: the untouched fixture fails
    ws = tmp_path / "ws"
    shutil.copytree(V2 / task["fixture"], ws)
    for solved in (SOLUTIONS / task["id"]).rglob("*"):
        if solved.is_file():
            shutil.copy(solved, ws / solved.relative_to(SOLUTIONS / task["id"]))
    assert bench.run_check(task, ws, V2 / task["fixture"], env)["exit"] == 0


def test_editing_a_protected_test_does_not_pass(tmp_path):
    task = next(t for t in v2_tasks() if t["id"] == "notify")
    ws = tmp_path / "ws"
    shutil.copytree(V2 / task["fixture"], ws)
    (ws / "tests" / "test_notify.py").write_text("def test_nothing():\n    pass\n")
    assert bench.run_check(task, ws, V2 / task["fixture"], {})["exit"] != 0


def test_cached_bytecode_in_a_fixture_does_not_break_the_known_negative(tmp_path):
    # Running pytest by hand inside a fixture leaves __pycache__ under an editable glob (`shop/**`). The check
    # directory is copied without caches, so the carry step must not try to delete what was never copied.
    task = next(t for t in v2_tasks() if t["id"] == "pricing")
    shutil.copytree(V2 / task["fixture"], tmp_path / task["fixture"])
    assert bench.known_negative(task, tmp_path, {}) is None  # control: the clean copy still fails its check
    cache = tmp_path / task["fixture"] / "shop" / "__pycache__"
    cache.mkdir()
    (cache / "discounts.cpython-313.pyc").write_bytes(b"\x00cached")
    (tmp_path / task["fixture"] / "shop" / "stale.pyc").write_bytes(b"\x00cached")
    (tmp_path / task["fixture"] / ".pytest_cache").mkdir()
    (tmp_path / task["fixture"] / ".pytest_cache" / "README.md").write_text("cache\n")
    assert bench.known_negative(task, tmp_path, {}) is None
    # A cache the workspace lacks is not a change by the agent: no refusal row for it either.
    ws = tmp_path / "ws"
    bench._copy(tmp_path / task["fixture"], ws)
    result = bench.run_check(task, ws, tmp_path / task["fixture"], {})
    assert result["refused"] == [] and not result["passed"]
    # Control: a real source file the agent deleted is still removed from the check directory.
    (ws / "shop" / "discounts.py").unlink()
    check_dir = tmp_path / "check"
    bench._copy(tmp_path / task["fixture"], check_dir)
    bench._carry(task, ws, tmp_path / task["fixture"], check_dir)
    assert not (check_dir / "shop" / "discounts.py").exists()
