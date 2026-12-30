"""Every level ritma creates is 0700 and the library is 0600, whichever writer comes first.

with cwd == $HOME, improve.append_library (.ritma/improve-library.jsonl) and bench's relative
logs (.ritma/bench, also the proposer's rounds) created ~/.ritma 0755 before the run store did, and the library 0644.
A level or library that already exists keeps its mode: ritma never chmods what it did not create.
"""
import json
import os
import stat
import sys
from pathlib import Path

from ritma import bench, improve, proposer, runs
from test_bench import FAKE, manifest, tasks
from test_fix_spend_cap_followups import FAKE_PROPOSER, _Ledger


def mode(path) -> str:
    return oct(stat.S_IMODE(os.lstat(path).st_mode))


def chain(home: Path, leaf: Path) -> list[str]:
    """The mode of every level from home/.ritma down to leaf."""
    rel = Path(leaf).resolve().relative_to(home.resolve())
    return [mode(home.joinpath(*rel.parts[:i])) for i in range(1, len(rel.parts) + 1)]


def at_home(tmp_path, monkeypatch) -> Path:
    """cwd == $HOME, an ordinary 0755 home, umask 022 (the caller restores the umask)."""
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    return home


def test_the_library_creates_its_levels_0700_and_itself_0600(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    old = os.umask(0o022)
    try:
        improve.append_library(improve.LIBRARY, [{"kind": "run"}])
    finally:
        os.umask(old)
    assert chain(home, home / improve.LIBRARY)[:-1] == [oct(0o700)]
    assert mode(home / improve.LIBRARY) == oct(0o600)
    assert json.loads((home / improve.LIBRARY).read_text())["kind"] == "run"


def test_control_an_existing_library_and_its_folder_keep_their_modes(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    folder = home / ".ritma"
    folder.mkdir()
    folder.chmod(0o750)
    library = home / improve.LIBRARY
    library.write_text('{"kind": "old"}\n')
    library.chmod(0o640)
    old = os.umask(0o022)
    try:
        improve.append_library(improve.LIBRARY, [{"kind": "run"}])
    finally:
        os.umask(old)
    assert (mode(folder), mode(library)) == (oct(0o750), oct(0o640))
    assert [json.loads(line)["kind"] for line in library.read_text().splitlines()] == ["old", "run"]


def test_the_proposer_creates_its_round_levels_0700(tmp_path, monkeypatch):
    home = at_home(tmp_path, monkeypatch)
    model = tmp_path / "proposer-claude"
    model.write_text(FAKE_PROPOSER.format(python=sys.executable))
    model.chmod(0o755)
    monkeypatch.setenv("RITMA_PASS_ENV", "FAKE_*")
    monkeypatch.setenv("FAKE_PROPOSER_COST", "0.01")
    logs = Path(bench.LOGS) / "20261216T000000Z-0000"
    old = os.umask(0o022)
    try:
        proposer.Proposer(str(model), logs, bench.child_env(), _Ledger(1.0))("context", 1, 1)
    finally:
        os.umask(old)
    round_dir = home / logs / "proposer-round-1"
    assert (round_dir / "argv.json").is_file()
    assert chain(home, round_dir) == [oct(0o700)] * 4


def test_bench_creates_every_log_level_0700(tmp_path, monkeypatch):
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
    runs_out = [Path(d) for d, _, files in os.walk(home / ".ritma") if "argv.json" in files]
    assert runs_out, "bench left no run directory"
    for out in runs_out:
        assert set(chain(home, out)) == {oct(0o700)}, (out, chain(home, out))


def test_control_a_pre_existing_runs_dir_keeps_its_mode(tmp_path, monkeypatch):
    """review point 1: an existing runs/ (an earlier ritma made it 0755) is kept as it is; its new run is 0700."""
    home = at_home(tmp_path, monkeypatch)
    (home / ".ritma" / "runs").mkdir(parents=True)
    (home / ".ritma").chmod(0o700)
    (home / ".ritma" / "runs").chmod(0o755)
    old = os.umask(0o022)
    try:
        run_id = runs.refuse("~/.ritma", {"operation": "probe"}, field="probe", reason="probe")
    finally:
        os.umask(old)
    assert mode(home / ".ritma" / "runs") == oct(0o755)
    assert mode(home / ".ritma" / "runs" / run_id) == oct(0o700)
