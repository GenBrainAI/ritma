"""The files ritma writes for its own records are created 0600 and never through a link.

point 3: argv.json, stream.jsonl, stderr.txt, check.txt, replay.json (bench) and argv.json, stream.jsonl, stderr.txt,
reply.yaml (proposer) were created 0644 under umask 022; inside a ~/.ritma an earlier ritma made 0755 (kept by
design) other local users could read them. point 1: append_library followed a symlink (or a dangling one) at the
library path. The kept workspace copy mirrors its source modes on purpose and is not checked here.
"""
import errno
import json
import os
import stat
import sys
from pathlib import Path

from ritma import bench, improve, proposer
from test_bench import FAKE, manifest, tasks
from test_fix_spend_cap_followups import FAKE_PROPOSER, _Ledger


def at_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    return home


def written(root: Path) -> dict[str, str]:
    """Every regular file under root but outside a kept workspace copy, with its mode."""
    found = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "workspace"]
        for name in files:
            path = Path(folder) / name
            if stat.S_ISREG(os.lstat(path).st_mode):
                found[str(path.relative_to(root))] = oct(stat.S_IMODE(os.lstat(path).st_mode))
    return found


def test_the_proposer_writes_its_round_files_0600(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    model = tmp_path / "proposer-claude"
    model.write_text(FAKE_PROPOSER.format(python=sys.executable))
    model.chmod(0o755)
    monkeypatch.setenv("RITMA_PASS_ENV", "FAKE_*")
    monkeypatch.setenv("FAKE_PROPOSER_COST", "0.01")
    old = os.umask(0o022)
    try:
        proposer.Proposer(str(model), Path(bench.LOGS) / "20261216T000000Z-0000", bench.child_env(),
                          _Ledger(1.0))("context", 1, 1)
    finally:
        os.umask(old)
    files = written(home / ".ritma")
    assert {Path(name).name for name in files} >= {"argv.json", "stream.jsonl", "stderr.txt"}
    assert set(files.values()) == {oct(0o600)}, files


def test_bench_writes_its_run_files_0600(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    claude = tmp_path / "claude"
    claude.write_text(FAKE.format(python=sys.executable))
    claude.chmod(0o755)
    monkeypatch.setenv("RITMA_PASS_ENV", "FAKE_*")
    monkeypatch.setenv("FAKE_FIX", json.dumps({"mod.py": "def f():\n    return 2\n"}))
    task_file = tasks(tmp_path, "t1")
    old = os.umask(0o022)
    try:
        bench.bench([manifest()], task_file, claude=str(claude), logs=bench.LOGS)
    finally:
        os.umask(old)
    files = written(home / ".ritma")
    assert {Path(name).name for name in files} >= {"argv.json", "stream.jsonl", "stderr.txt", "check.txt"}
    assert set(files.values()) == {oct(0o600)}, files


def test_the_library_is_not_written_through_a_symlink(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP\n")
    (home / ".ritma").mkdir(mode=0o700)
    (home / improve.LIBRARY).symlink_to(victim)
    try:
        improve.append_library(improve.LIBRARY, [{"kind": "run"}])
    except OSError as exc:
        assert exc.errno == errno.ELOOP, exc   # O_NOFOLLOW's own refusal, not some other OSError
    else:
        raise AssertionError("a symlinked library was written")
    assert victim.read_text() == "KEEP\n"


def test_a_dangling_library_symlink_creates_nothing(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    target = tmp_path / "nowhere.jsonl"
    (home / ".ritma").mkdir(mode=0o700)
    (home / improve.LIBRARY).symlink_to(target)
    try:
        improve.append_library(improve.LIBRARY, [{"kind": "run"}])
    except OSError as exc:
        assert exc.errno == errno.ELOOP, exc
    else:
        raise AssertionError("a dangling library symlink was followed")
    assert not target.exists()


def test_a_fifo_library_is_refused_without_blocking(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    (home / ".ritma").mkdir(mode=0o700)
    os.mkfifo(home / improve.LIBRARY)
    # A reader is held open so that a writer that does not check the file type is not blocked forever (the red tree).
    reader = os.open(home / improve.LIBRARY, os.O_RDONLY | os.O_NONBLOCK)
    try:
        improve.append_library(improve.LIBRARY, [{"kind": "run"}])
    except OSError as exc:
        assert exc.errno == errno.EINVAL, exc  # open_private's "not a regular file" (a reader is held, so no ENXIO)
    else:
        raise AssertionError("a fifo library was written")
    finally:
        os.close(reader)


def test_control_a_regular_library_still_appends(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    (home / ".ritma").mkdir(mode=0o700)
    (home / improve.LIBRARY).write_text('{"kind": "old"}\n')
    improve.append_library(improve.LIBRARY, [{"kind": "run"}])
    rows = [json.loads(line)["kind"] for line in (home / improve.LIBRARY).read_text().splitlines()]
    assert rows == ["old", "run"]
