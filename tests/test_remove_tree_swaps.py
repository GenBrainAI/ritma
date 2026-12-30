"""Review points on removing a tree while names in it are swapped.

_remove_tree deleted by path, so a folder swapped for a link to an outside folder between its check and
its listing had the outside files deleted (reproduced before the fix); _open_folders chmodded by path the
same way. Now every folder is reached by opening each component relative to its parent's fd with O_NOFOLLOW, files
are unlinked and folders removed and chmodded relative to the parent's fd, checked against the listing. The swap is
simulated at each point it can land (the k-th touch of the swapped name through os.open, os.scandir, os.lstat or
os.chmod); shutil.rmtree, which already works this way, is the control.
point 1: _carry opens what it reads with no-follow and checks a regular file on the fd.
point 2: a bench result with an invalid-UTF-8 folder name is written and tabled without raising (ensure_ascii stays on).
"""
import json
import os
from pathlib import Path
import shutil
import stat

import pytest

from ritma import bench
from test_sandbox_followups import TOKEN

LOGIN = {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}


class Swap:
    """Replace <parent>/x by a link to ``outside`` on the k-th touch of x, once."""

    def __init__(self, monkeypatch, parent, outside, k, nofollow_chmod=True):
        self.parent, self.outside, self.k, self.count, self.done = Path(parent), Path(outside), k, 0, False
        self.nofollow_chmod = nofollow_chmod
        for name in ("open", "scandir", "lstat", "stat", "chmod"):
            real = getattr(os, name)
            monkeypatch.setattr(os, name, self.wrap(real, name))

    def hit(self, arg, kwargs):
        if isinstance(arg, int):
            return False
        text = os.fsdecode(arg)
        if kwargs.get("dir_fd") is not None:
            return text == "x"
        return text == str(self.parent / "x")

    def wrap(self, real, name):
        def call(arg, *args, **kwargs):
            if name == "chmod" and not self.nofollow_chmod and kwargs.get("follow_symlinks") is False:
                raise NotImplementedError("chmod: follow_symlinks unavailable on this platform")
            if not self.done and self.hit(arg, kwargs):
                self.count += 1
                if self.count == self.k:
                    self.done = True
                    os.rename(self.parent / "x", self.parent / "x-moved")
                    os.symlink(self.outside, self.parent / "x")
            return real(arg, *args, **kwargs)
        return call


def build(tmp_path, x_mode=0o755):
    run = tmp_path / "run"
    ws = run / "ws"
    (ws / "x").mkdir(parents=True)
    (ws / "x" / "inner.txt").write_text("inner")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "id_rsa").write_text("PRIVATE KEY")
    os.chmod(ws / "x", x_mode)
    return run, ws, outside


@pytest.mark.parametrize("nofollow", (True, False), ids=("nofollow-chmod", "no-nofollow-chmod"))
@pytest.mark.parametrize("k", range(1, 9))
def test_a_swap_mid_removal_never_deletes_an_outside_file(tmp_path, monkeypatch, k, nofollow):
    run, ws, outside = build(tmp_path, x_mode=0o555)
    with monkeypatch.context() as m:
        Swap(m, ws, outside, k, nofollow_chmod=nofollow)
        bench._remove_tree(run)
    assert (outside / "id_rsa").read_text() == "PRIVATE KEY"


@pytest.mark.parametrize("k", range(1, 7))
def test_control_shutil_rmtree_keeps_the_outside_file_under_the_same_swap(tmp_path, monkeypatch, k):
    run, ws, outside = build(tmp_path)
    with monkeypatch.context() as m:
        Swap(m, ws, outside, k)
        shutil.rmtree(run, ignore_errors=True)
    assert (outside / "id_rsa").read_text() == "PRIVATE KEY"


@pytest.mark.parametrize("nofollow", (True, False), ids=("nofollow-chmod", "no-nofollow-chmod"))
@pytest.mark.parametrize("k", range(1, 9))
def test_a_swap_mid_scrub_never_chmods_an_outside_folder(tmp_path, monkeypatch, k, nofollow):
    run, ws, outside = build(tmp_path, x_mode=0o555)
    os.chmod(outside, 0o500)
    try:
        with monkeypatch.context() as m:
            Swap(m, ws, outside, k, nofollow_chmod=nofollow)
            bench._scrub(ws, LOGIN)
        after = stat.S_IMODE(os.lstat(outside).st_mode)
    finally:
        os.chmod(outside, 0o755)
    assert after == 0o500


def test_carry_reads_no_link_swapped_in_after_its_checks(tmp_path, monkeypatch):
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "mod.py").write_text("def f():\n    return 1\n")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "mod.py").write_text("def f():\n    return 2\n")
    secret = tmp_path / "secret.txt"
    secret.write_text("OUTSIDE SECRET")
    check = tmp_path / "check"
    check.mkdir()
    task = {"id": "t1", "editable": ["*.py"], "protect": []}
    touches = []

    def then_swap(real):
        def call(path, *a, **k):
            result = real(path, *a, **k)
            nofollow = real is not os_stat or k.get("follow_symlinks") is False
            if nofollow and not isinstance(path, int) and not k.get("dir_fd") \
                    and os.fsdecode(path) == str(ws / "mod.py"):
                touches.append(1)
                if len(touches) == 2:        # after _carry's link and regular-file checks
                    os.rename(ws / "mod.py", ws / "mod-moved.py")
                    os.symlink(secret, ws / "mod.py")
            return result
        return call
    os_stat = os.stat
    monkeypatch.setattr(os, "lstat", then_swap(os.lstat))
    monkeypatch.setattr(os, "stat", then_swap(os.stat))
    bench._carry(task, ws, fixture, check)
    carried = (check / "mod.py").read_text() if (check / "mod.py").exists() else ""
    assert "OUTSIDE SECRET" not in carried


def test_a_result_with_an_invalid_utf8_folder_name_is_written_and_tabled(tmp_path):
    bad = os.fsdecode(b"bad\xff")
    result = {"results": [{"manifest": "m", "name": "n", "model": "x", "passed": 0, "total": 1, "cost_usd": 0,
                           "tasks": [{"id": "t1", "status": "ran", "passed": False, "turns": 1, "cost_usd": 0.0,
                                      "killed": False, "seconds": 1.0, "out_locked": ["workspace/" + bad]}]}],
              "model_calls": 1, "spent_usd": 0.0, "logs": "logs", "refused": {}}
    text = json.dumps(result, indent=2)          # bench.command's -o writer
    bench.table(result)                          # and its stdout
    assert "\\udcff" in text
