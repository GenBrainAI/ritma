"""Follow-ups from the security review of the sandbox."""
import json
import os
from pathlib import Path
import sys

import pytest

from ritma import bench, fs_sandbox
from test_bench import fake, tasks  # noqa: F401  (fake is a fixture)
from test_d7_fs_sandbox import OPEN, manifest

ROOT_LOCKER = """#!{python}
import json, os
open("mod.py", "w").write("def f():\\n    return 2\\n")
os.chmod(".", 0)
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "done"}}))
"""


def test_n1_an_unreadable_workspace_root_is_named_and_never_aborts_the_bench(tmp_path):
    # `chmod 000 .` on the agent's way out made copytree's top-level scandir raise a plain
    # OSError past _keep, so bench ended rc 2 and every later task was lost.
    claude = tmp_path / "claude"
    claude.write_text(ROOT_LOCKER.format(python=sys.executable))
    claude.chmod(0o755)
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1", "t2"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    rows = result["results"][0]["tasks"]
    assert [r["status"] for r in rows] == ["ran", "ran"]
    assert rows[0]["workspace_unkept"] == ["."]


# --- the login scrub: replay after it, proxy userinfo, bounded memory --------------------------

from test_d7_layer2 import LEAKY

TOKEN = "sk-ant-oat01-" + "d" * 40


def leaky_run(tmp_path, monkeypatch, script=LEAKY, **env):
    claude = tmp_path / "claude"
    claude.write_text(script.format(python=sys.executable))
    claude.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    logs = tmp_path / "logs"
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(logs))
    return result["results"][0]["tasks"][0], logs


REPLAYABLE = """#!{python}
import json, os, sys
argv = sys.argv[1:]
token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
tools = argv[argv.index("--tools") + 1].split(",")
print(json.dumps({{"type": "system", "subtype": "init", "tools": tools}}))
open("mod.py", "w").write("def f():\\n    return 2\\n")
print(json.dumps({{"parent_tool_use_id": None, "type": "assistant",
                  "message": {{"id": "m1", "content": [{{"type": "text", "text": "env " + token}}]}}}}))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "done"}}))
"""


def test_a_scrubbed_run_still_replays(tmp_path, monkeypatch):
    # replay.json was recorded from the stream before the scrub rewrote it, so a scrubbed run failed its own replay.
    from ritma import replay
    row, logs = leaky_run(tmp_path, monkeypatch, REPLAYABLE)
    assert "replay_error" not in row
    out = Path(row["log"]).parent
    assert b"[redacted CLAUDE_CODE_OAUTH_TOKEN]" in Path(row["log"]).read_bytes()      # the scrub changed the stream
    replay.replay(out)                                                                     # and replay.json follows it


PROXY = """#!{python}
import json, os
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": os.environ["HTTPS_PROXY"]}}]}}}}))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "done"}}))
"""


def test_a_proxy_password_is_scrubbed_like_a_login(tmp_path, monkeypatch):
    row, logs = leaky_run(tmp_path, monkeypatch, PROXY, HTTPS_PROXY="http://alice:pr0xy-s3cret-pw@proxy.example:3128")
    kept = [p for p in logs.rglob("*") if p.is_file()]
    assert not [p for p in kept if b"pr0xy-s3cret-pw" in p.read_bytes()]
    assert any(b"proxy.example" in p.read_bytes() for p in kept)        # known-negative: the proxy itself is kept


def test_the_scrub_reads_in_bounded_chunks_and_catches_a_value_across_a_boundary(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    big = out / "stream.jsonl"
    big.write_bytes(b"x" * 1000 + TOKEN.encode() + b"y" * 1000)
    bench._scrub(out, {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}, chunk=1010)     # the value straddles the first chunk's end
    data = big.read_bytes()
    assert TOKEN.encode() not in data and data.startswith(b"x" * 1000 + b"[redacted CLAUDE_CODE_OAUTH_TOKEN]")
    assert data.endswith(b"y" * 1000)


# --- the Seatbelt profile ------------------------------------------------

from test_d7_layer2 import REOPENED, profile

SAME_SANDBOX = ['(allow process-info* (target same-sandbox))', '(allow signal (target same-sandbox))']


def narrowing_last(text, rule):
    """The deny comes after every allow but the ones that reopen a narrow part of it (the resolver, same-sandbox)."""
    blanked = text
    for line in REOPENED:
        blanked = blanked.replace(line, " " * len(line))
    return rule in text and text.index(rule) > blanked.rfind("(allow ")


def test_the_run_sees_and_signals_its_own_processes_but_no_others(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    for deny, allow in [("(deny process-info*)", SAME_SANDBOX[0]),
                        ("(deny signal)", SAME_SANDBOX[1])]:
        assert narrowing_last(text, deny) and allow in text and text.index(allow) > text.index(deny)


def test_the_clipboard_is_unreadable(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    assert narrowing_last(text, '(deny mach-lookup (global-name "com.apple.pasteboard.1"))')


def test_the_controlling_tty_is_writable_but_no_other_terminal(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    assert '(literal "/dev/tty")' in text and '(regex #"^/dev/tty")' not in text


@pytest.mark.parametrize("name", [".codex", ".config/rclone", ".bash_history", ".zsh_history", ".python_history",
                                  ".node_repl_history", ".psql_history", ".mysql_history", ".lesshst"])
def test_more_owner_secrets_are_denied(tmp_path, name):
    ws, tmp, home, text = profile(tmp_path)
    assert narrowing_last(text, f'(deny file-read* file-write* (subpath "{(home / name).resolve()}"))')


# --- a layer-2 helper refusal is a refused row, never a charged FAIL ------------------------

def test_d4_a_helper_refusal_shows_refused_and_charges_nothing(tmp_path, fake, monkeypatch):
    # The real Landlock helper on a kernel without Landlock (ENOSYS) exits 126 and starts nothing.
    if not sys.platform.startswith("linux") or fs_sandbox._landlock_abi()[0] is not None:
        pytest.skip("needs a Linux kernel without Landlock, where the real helper refuses")
    claude, argv_dir = fake
    monkeypatch.setattr(fs_sandbox, "os_layer", lambda: ("landlock", ""))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fake-token-not-a-secret")
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"),
                         max_total_usd=5.0)
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "layer 2" in row["reason"] and list(argv_dir.iterdir()) == []
    assert result["model_calls"] == 0 and result["spent_usd"] == 0


def test_d4_a_missing_rules_file_exits_126_with_a_reason(tmp_path, capsys):
    from ritma import landlock_exec
    with pytest.raises(SystemExit) as raised:
        landlock_exec.main([str(tmp_path / "absent.json"), "--", "true"])
    assert raised.value.code == 126 and "rules" in capsys.readouterr().err


# --- Landlock ABI 5+ handles device ioctls, so the granted /dev/tty takes none ------------------

def test_n3_landlock_abi_5_handles_device_ioctls_and_devices_are_granted_none():
    from ritma import landlock_exec as ll
    assert ll.handled_access(5) & ll.IOCTL_DEV and not ll.handled_access(4) & ll.IOCTL_DEV
    assert not ll.grant(ll.handled_access(5), "device", is_dir=False) & ll.IOCTL_DEV
    # known-negative: below ABI 5 the right does not exist, so nothing asks the kernel for it
    assert ll.handled_access(3) & ll.TRUNCATE and not ll.handled_access(2) & ll.TRUNCATE
