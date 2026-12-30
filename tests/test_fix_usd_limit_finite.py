"""Every USD limit on the command line must be finite and above 0.

Before the fix `--max-total-usd` (ritma bench, ritma improve --probe bench) was parsed with type=float, so "nan" and
"inf" were accepted: Probe's guard (`not _number(x) or x <= 0`) passes both, and neither cap (`spent + worst > cap`,
`spent > cap`) ever trips on them, so the run was unbounded. Fix: the flag's own type refuses a non-finite or
non-positive value, exit 2 naming the flag, before any task file is read or any model call (SPEND=0: a fake CLI).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_bench import MANIFEST, fake, tasks  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parents[1]
BAD = ["nan", "NaN", "inf", "-inf", "Infinity"]


def ritma(tmp_path, claude, command, value):
    (tmp_path / "m.yaml").write_text(MANIFEST.format(name="m", tools="[{id: read_file}, {id: edit_file}]", seconds=60))
    if command == "bench":
        argv = ["bench", str(tmp_path / "m.yaml")]
    else:
        props = tmp_path / "proposals"
        props.mkdir(exist_ok=True)
        (props / "p.yaml").write_text("tools: [{id: read_file}]\n")
        argv = ["improve", str(tmp_path / "m.yaml"), "--proposals", str(props), "--probe", "bench",
                "--library", str(tmp_path / "lib.jsonl")]
    return subprocess.run([sys.executable, "-m", "ritma", *argv, "--tasks", tasks(tmp_path, "a"), "--claude",
                           str(claude), "--logs", str(tmp_path / "logs"), "-o", str(tmp_path / "out.json"),
                           f"--max-total-usd={value}"], capture_output=True, text=True, cwd=ROOT, env=os.environ)


@pytest.mark.parametrize("command", ["bench", "improve"])
@pytest.mark.parametrize("value", BAD)
def test_a_non_finite_usd_limit_is_refused_naming_the_flag_and_nothing_runs(tmp_path, fake, command, value):
    claude, argv_dir = fake
    proc = ritma(tmp_path, claude, command, value)
    assert proc.returncode == 2 and "--max-total-usd" in proc.stderr, (proc.returncode, proc.stderr[-400:])
    assert list(argv_dir.iterdir()) == []   # no model call
    assert not (tmp_path / "logs").exists() and not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("command", ["bench", "improve"])
@pytest.mark.parametrize("value", ["-1", "0"])
def test_known_negative_a_non_positive_usd_limit_is_refused_and_nothing_runs(tmp_path, fake, command, value):
    claude, argv_dir = fake
    proc = ritma(tmp_path, claude, command, value)
    assert proc.returncode != 0 and "--max-total-usd" in proc.stderr, (proc.returncode, proc.stderr[-400:])
    assert list(argv_dir.iterdir()) == []


@pytest.mark.parametrize("command", ["bench", "improve"])
def test_control_a_finite_positive_limit_still_runs(tmp_path, fake, command):
    claude, argv_dir = fake
    proc = ritma(tmp_path, claude, command, "5")
    assert proc.returncode == 0, proc.stderr[-400:]
    assert list(argv_dir.iterdir()) != []   # the fake CLI was called
