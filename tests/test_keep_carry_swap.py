"""A leftover process of a run swaps a folder of the work dir for a link to the owner's
~/.ssh while bench copies the work dir, and bench (unsandboxed) copies the owner's key into the kept evidence (_keep)
or into the check folder the check can read (_carry). The destination twin: the kept copy's folder is
swapped for a link, and the copy writes, and chmods, outside.

Each swap is simulated deterministically at the point the old code read or wrote by path. The owner key must appear
nowhere in what bench copied, and nothing outside may change. Controls: the same tree with no swap is copied whole.
"""
import os
import stat
from pathlib import Path

import pytest

from ritma import bench

KEY = "OWNER-KEY-canary-7f3e"
HARMLESS = "harmless-agent-edit"


def _unlock(top: Path) -> None:
    """Give every folder under ``top`` the owner's rwx so pytest can remove it (the tests make 0o555 folders)."""
    for dirpath, dirnames, _ in os.walk(top):
        for name in dirnames:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                os.chmod(path, 0o700)


@pytest.fixture
def tree(tmp_path):
    """fx: the fixture; ws: the work dir with an agent folder sw; home/.ssh: the owner's key, outside both."""
    fx, ws, ssh = tmp_path / "fx", tmp_path / "ws", tmp_path / "home" / ".ssh"
    fx.mkdir()
    (fx / "sol.py").write_text("x = 1\n")
    (ws / "sw").mkdir(parents=True)
    (ws / "sol.py").write_text("x = 1\n")
    (ws / "sw" / "a.txt").write_text(HARMLESS)
    ssh.mkdir(parents=True)
    os.chmod(ssh, 0o700)
    (ssh / "id_rsa").write_text(KEY)
    yield tmp_path, fx, ws, ssh
    _unlock(tmp_path)     # the swap tests clean their own basetemp


def _swap(ws: Path, ssh: Path) -> None:
    """What a leftover process does: move its folder away and put a link to the owner's ~/.ssh in its place."""
    os.rename(ws / "sw", ws.parent / "moved")
    os.symlink(ssh, ws / "sw")


def _scandir_swapping(monkeypatch, ws: Path, ssh: Path, when: str) -> list:
    """Patch os.scandir (bench and shutil both list through it) to swap ws/sw once: right after the work dir's own
    listing ("after-top", before sw is entered), or right before the next listing after it ("before-sub", after any
    link check on sw). Returns the list that records the swap."""
    real, top, swapped, listed = os.scandir, os.stat(ws), [], []

    def is_top(arg) -> bool:
        try:
            info = os.fstat(arg) if isinstance(arg, int) else os.stat(arg)
        except (OSError, TypeError):
            return False
        return (info.st_dev, info.st_ino) == (top.st_dev, top.st_ino)

    class Listing:
        def __init__(self, entries):
            self.entries = entries

        def __enter__(self):
            return iter(self.entries)

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return iter(self.entries)

        def close(self):
            pass

    def scandir(arg="."):
        if listed and not swapped and when == "before-sub" and not is_top(arg):
            _swap(ws, ssh)
            swapped.append(when)
        with real(arg) as entries:
            found = list(entries)
        if is_top(arg):
            listed.append(1)
            if when == "after-top" and not swapped:
                _swap(ws, ssh)
                swapped.append(when)
        return Listing(found)

    monkeypatch.setattr(os, "scandir", scandir)
    return swapped


def _contents(top: Path) -> dict[str, str]:
    """Every regular file under ``top`` (no link followed) and its text."""
    found = {}
    for dirpath, _dirs, files in os.walk(top):
        for name in files:
            path = os.path.join(dirpath, name)
            if stat.S_ISREG(os.lstat(path).st_mode):
                found[os.path.relpath(path, top)] = Path(path).read_text(errors="replace")
    return found


@pytest.mark.parametrize("when", ["after-top", "before-sub"])
def test_keep_never_copies_the_owner_key_from_a_swapped_folder(tree, monkeypatch, when):
    base, _fx, ws, ssh = tree
    kept = base / "kept"
    swapped = _scandir_swapping(monkeypatch, ws, ssh, when)
    unkept = bench._keep(ws, kept)
    monkeypatch.undo()
    assert swapped == [when], "the simulated swap did not happen"
    found = _contents(kept)
    assert not any(KEY in text for text in found.values()), f"the owner key was kept: {sorted(found)}"
    assert found.get("sol.py") == "x = 1\n", "the rest of the workspace is still kept"
    if when == "after-top":
        # The swap lands before the entry is lstat'ed (kept as the link it now is, never followed) or after it (the
        # no-follow open fails and sw is named as not kept); never a real folder copied through the link.
        assert os.path.islink(kept / "sw") or "sw" in unkept, "a swapped folder was copied through the link"


@pytest.mark.parametrize("when", ["after-top", "before-sub"])
def test_carry_never_carries_the_owner_key_from_a_swapped_folder(tree, monkeypatch, when):
    base, fx, ws, ssh = tree
    check_dir = base / "check"
    bench._copy(fx, check_dir)
    task = {"id": "t", "editable": ["**"], "protect": []}
    swapped = _scandir_swapping(monkeypatch, ws, ssh, when)
    refused, missing = bench._carry(task, ws, fx, check_dir)
    monkeypatch.undo()
    assert swapped == [when], "the simulated swap did not happen"
    found = _contents(check_dir)
    assert not any(KEY in text for text in found.values()), f"the owner key reached the check folder: {sorted(found)}"
    assert missing == [] and found.get("sol.py") == "x = 1\n"


def test_keep_never_writes_or_chmods_through_a_swapped_kept_folder(tree, monkeypatch):
    """kept/sw is swapped for a link to an outside folder right after it is created."""
    base, _fx, ws, _ssh = tree
    kept, outside = base / "kept", base / "outside"
    (ws / "sw" / "in").mkdir()
    (ws / "sw" / "in" / "leak.txt").write_text("TOKEN-FROM-WORKSPACE\n")
    os.chmod(ws / "sw", 0o755)
    os.chmod(ws / "sw" / "in", 0o555)
    outside.mkdir()
    os.chmod(outside, 0o700)
    real_mkdir, swapped = os.mkdir, []

    def mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, mode, dir_fd=dir_fd)
        if swapped or os.fspath(path).rstrip("/").rsplit("/", 1)[-1] != "sw":
            return
        parent = os.fstat(dir_fd) if dir_fd is not None else os.stat(os.path.dirname(os.fspath(path)) or ".")
        here = os.stat(kept) if os.path.isdir(kept) else None
        if here is None or (parent.st_dev, parent.st_ino) != (here.st_dev, here.st_ino):
            return
        name = "sw" if dir_fd is not None else os.fspath(path)
        os.rename(name, name + ".real", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.symlink(outside, name, dir_fd=dir_fd)
        swapped.append(1)

    monkeypatch.setattr(os, "mkdir", mkdir)
    bench._keep(ws, kept)
    monkeypatch.undo()
    assert swapped, "the simulated swap did not happen"
    assert stat.S_IMODE(os.lstat(outside).st_mode) == 0o700, "the outside folder's mode was changed"
    assert sorted(os.listdir(outside)) == [], "the workspace was written outside"


def test_control_with_no_swap_keep_and_carry_copy_the_whole_tree(tree):
    base, fx, ws, _ssh = tree
    os.chmod(ws / "sw", 0o555)
    kept, check_dir = base / "kept", base / "check"
    assert bench._keep(ws, kept) == []
    assert _contents(kept) == {"sol.py": "x = 1\n", os.path.join("sw", "a.txt"): HARMLESS}
    assert stat.S_IMODE(os.lstat(kept / "sw").st_mode) == 0o555, "a folder's mode is kept"
    bench._copy(fx, check_dir)
    refused, missing = bench._carry({"id": "t", "editable": ["**"], "protect": []}, ws, fx, check_dir)
    assert (refused, missing) == ([], [])
    assert _contents(check_dir) == {"sol.py": "x = 1\n", os.path.join("sw", "a.txt"): HARMLESS}
