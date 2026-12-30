"""a leftover process of the run kept writing into the run tree while bench removed it; rmtree raised
"Directory not empty", the bench aborted with rc 2, and ritma-bench-* stayed in TMPDIR holding the agent's files
(and possibly the token), unscrubbed. Criterion: on every exit path, no ritma-* temp dir of bench is left.

The leftover writer is simulated deterministically: for a short while, every removal of a folder inside one of bench's
temp dirs is preceded by a new file in it, as a writer racing the removal would leave. Known-negative: TemporaryDirectory's
own rmtree raises and leaves the dir.
"""
import os
import sys
import tempfile
import time

import pytest

from ritma import bench
from test_bench import fake, manifest, tasks  # noqa: F401  (fake is a fixture)

PREFIXES = ("ritma-bench-", "ritma-pristine-", "ritma-layer2-", "ritma-check-", "ritma-kn-")
pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="the rmdir hook names a dir fd via /proc")


def _where(path, dir_fd) -> str:
    base = os.readlink(f"/proc/self/fd/{dir_fd}") if dir_fd is not None else ""
    return os.path.join(base, os.fsdecode(path))


def _racing_writer(monkeypatch, seconds=0.3, tree="ritma-bench-") -> list:
    """Patch os.rmdir: until ``seconds`` after the first hit, a folder inside the run tree (``tree``) gets a new file
    just before it is removed (what a leftover writer does). Only the run tree, so the window opens when the run tree
    is removed, not at an earlier temp dir (the known-negative's). Returns the list of injected paths."""
    real, injected, start = os.rmdir, [], []

    def rmdir(path, *, dir_fd=None):
        where = _where(path, dir_fd)
        if tree in where:
            now = time.monotonic()
            start or start.append(now)
            if now - start[0] < seconds:
                try:
                    fd = os.open(os.path.join(os.fsdecode(path), "late.txt"), os.O_WRONLY | os.O_CREAT, 0o600,
                                 dir_fd=dir_fd)
                    os.close(fd)
                    injected.append(where)
                except OSError:
                    pass
        return real(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "rmdir", rmdir)
    return injected


def _left(tmp_root) -> list[str]:
    return sorted(n for n in os.listdir(tmp_root) if n.startswith(PREFIXES))


@pytest.fixture
def tmp_root(tmp_path, monkeypatch):
    root = tmp_path / "T"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def test_a_writer_racing_the_removal_neither_aborts_the_bench_nor_leaves_a_temp_dir(tmp_path, tmp_root, fake,
                                                                                    monkeypatch):
    claude, _argv = fake
    task_file = tasks(tmp_path, "t1")
    injected = _racing_writer(monkeypatch)
    result = bench.bench([manifest()], task_file, claude=str(claude), logs=str(tmp_path / "logs"))
    monkeypatch.undo()
    assert any("ritma-bench-" in where for where in injected), "the simulated writer never raced the run tree"
    assert result["results"][0]["tasks"][0]["status"] == "ran"
    assert _left(tmp_root) == [], "a bench temp dir was left in TMPDIR"


def test_an_error_inside_the_run_still_leaves_no_temp_dir(tmp_path, tmp_root, fake, monkeypatch):
    """rc != 0: the run raises after the agent ran (here from the check), with the writer still racing."""
    claude, _argv = fake
    task_file = tasks(tmp_path, "t1")

    real_check, calls = bench.run_check, []

    def broken(*a, **k):        # the first call is bench's known-negative check, before any run: let it through
        calls.append(1)
        if len(calls) == 1:
            return real_check(*a, **k)
        raise OSError(5, "simulated failure after the run")

    injected = _racing_writer(monkeypatch)
    monkeypatch.setattr(bench, "run_check", broken)
    with pytest.raises(OSError, match="simulated failure"):
        bench.bench([manifest()], task_file, claude=str(claude), logs=str(tmp_path / "logs"))
    monkeypatch.undo()
    assert len(calls) == 2, "the failure was not raised inside the run"
    assert any("ritma-bench-" in where for where in injected), "the simulated writer never raced the run tree"
    assert _left(tmp_root) == [], "a bench temp dir was left in TMPDIR after an error"


def test_control_with_no_writer_bench_leaves_no_temp_dir(tmp_path, tmp_root, fake):
    claude, _argv = fake
    bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    assert _left(tmp_root) == []


def test_kn_a_writer_that_never_stops_is_named_and_does_not_hang(tmp_path, monkeypatch, capsys):
    """A writer that outlives the deadline: _discard gives up after DISCARD_SECONDS and names the dir, never raises."""
    top = tmp_path / "ritma-bench-forever"
    (top / "in").mkdir(parents=True)
    monkeypatch.setattr(bench, "DISCARD_SECONDS", 0.2)
    _racing_writer(monkeypatch, seconds=60)
    started = time.monotonic()
    bench._discard(top)
    monkeypatch.undo()
    assert time.monotonic() - started < 5
    assert str(top) in capsys.readouterr().err
    for dirpath, _d, files in os.walk(top, topdown=False):
        for name in files:
            os.unlink(os.path.join(dirpath, name))
        os.rmdir(dirpath)
