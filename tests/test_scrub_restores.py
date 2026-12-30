"""Review points on the scrub and its modes:
3. _keep's copy into out/ raised RecursionError on a 1,200-level workspace (an agent builds one with Write alone),
   which escaped run_task and aborted the whole bench. Now the copy names the workspace as not kept, and
   the scrub walks files with the same explicit walk as _open_folders, never rglob, so a deep tree is scrubbed.
2. A folder in out/ left without the owner's rwx (the agent made it read-only; its mode is copied and restored) makes
   rm -rf fail: it is named in the row (out_locked).
1. _chmod_folder's docstring gives the real reason a plain chmod is safe.
"""
import os
from pathlib import Path
import sys

import pytest

from ritma import bench
from test_sandbox_followups import TOKEN, leaky_run

DEPTH = 1200

DEEP = """#!{python}
import json, os
token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
path = "."
for _ in range(%d):
    path = os.path.join(path, "d")
    os.mkdir(path)
open(os.path.join(path, "leak.txt"), "w").write("token " + token)
open("mod.py", "w").write("def f():\\n    return 2\\n")
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "done"}}))
""" % DEPTH

READ_ONLY = """#!{python}
import json, os
os.makedirs("ro")
open("ro/notes.txt", "w").write("x")
os.chmod("ro", 0o555)
open("mod.py", "w").write("def f():\\n    return 2\\n")
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "done"}}))
"""


def files_under(top):
    """Every file under top, by an explicit walk (rglob and os.walk recurse)."""
    found, pending = [], [str(top)]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        found.append(entry.path)
        except OSError:
            continue
    return found


def unlock(top):
    pending = [str(top)]
    while pending:
        folder = pending.pop()
        os.chmod(folder, 0o755)
        with os.scandir(folder) as entries:
            pending.extend(e.path for e in entries if e.is_dir(follow_symlinks=False))


def clean(top):
    """pytest's own cleanup (shutil.rmtree) recurses: remove a 1,200-level tree with find, which does not."""
    import subprocess
    subprocess.run(["find", str(top), "-depth", "-delete"], check=False)


def test_a_deep_workspace_does_not_abort_the_bench_and_keeps_no_token(tmp_path, monkeypatch, request):
    request.addfinalizer(lambda: clean(tmp_path))
    try:
        row, logs = leaky_run(tmp_path, monkeypatch, DEEP)
        aborted = None
    except RecursionError as error:
        row, logs, aborted = None, tmp_path / "logs", error
    assert aborted is None
    assert not [f for f in files_under(logs) if TOKEN.encode() in Path(f).read_bytes()]


@pytest.mark.skipif(sys.platform == 'darwin', reason='the test makes a path longer than macOS allows (1,024 bytes)')
def test_the_scrub_walks_a_deep_tree_without_recursion(tmp_path, request):
    request.addfinalizer(lambda: clean(tmp_path))
    out = tmp_path / "out"
    out.mkdir()
    deep = out
    for _ in range(DEPTH):
        deep = deep / "d"
        os.mkdir(deep)
    (deep / "leak.txt").write_text("token " + TOKEN)
    bench._scrub(out, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN})
    assert TOKEN not in (deep / "leak.txt").read_text()


def test_a_read_only_folder_in_out_is_named_in_the_row(tmp_path, monkeypatch):
    row, logs = leaky_run(tmp_path, monkeypatch, READ_ONLY)
    try:
        locked = row.get("out_locked")
    finally:
        unlock(logs)
    assert locked == ["workspace/ro"]


def test_known_negative_a_normal_tree_is_kept_and_names_nothing(tmp_path, monkeypatch):
    from test_d7_layer2 import LEAKY
    row, logs = leaky_run(tmp_path, monkeypatch, LEAKY)
    assert "out_locked" not in row
    assert "workspace_unkept" not in row


def test_a_folder_whose_mode_cannot_be_restored_is_named(tmp_path, monkeypatch):
    # a restore that fails must not silently leave the folder owner-rwx.
    def restore_fails(real):
        def chmod(*args):
            if args[-1] & 0o700 != 0o700:      # the restore of a read-only folder's original mode (mode is last)
                return False
            return real(*args)
        return chmod
    for name in ("_chmod_folder", "_chmod_at"):    # the path form for out/ itself, the fd form below it
        if hasattr(bench, name):
            monkeypatch.setattr(bench, name, restore_fails(getattr(bench, name)))
    row, logs = leaky_run(tmp_path, monkeypatch, READ_ONLY)
    try:
        unrestored = row.get("out_unrestored")
    finally:
        unlock(logs)
    assert unrestored == ["workspace/ro"]


def test_known_negative_a_restored_folder_is_not_named_unrestored(tmp_path, monkeypatch):
    row, logs = leaky_run(tmp_path, monkeypatch, READ_ONLY)
    try:
        unrestored = row.get("out_unrestored")
    finally:
        unlock(logs)
    assert unrestored is None
