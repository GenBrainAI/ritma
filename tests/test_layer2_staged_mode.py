"""review points on the layer-2 sandbox and the mode of a staged copy."""
import os
from pathlib import Path
import stat

from ritma import bench, fs_sandbox

TOKEN = "sk-ant-oat01-" + "e" * 40
LOGIN = {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}


def _holding(out):
    return [p for p in out.rglob("*") if p.is_file() and TOKEN.encode() in p.read_bytes()]


def test_a_read_only_dir_under_out_does_not_keep_a_token(tmp_path):
    out = tmp_path / "out"
    sub = out / "sub"
    sub.mkdir(parents=True)
    (sub / "stream.jsonl").write_text("token " + TOKEN)
    (out / "top.txt").write_text("token " + TOKEN)
    sub.chmod(0o555)
    try:
        bench._scrub(out, LOGIN)
        left = _holding(out)
    finally:
        sub.chmod(0o755)
    assert left == []
    assert (sub / "stream.jsonl").read_text() == "token [redacted CLAUDE_CODE_OAUTH_TOKEN]"   # scrubbed, not removed


def test_a_scrubbed_file_keeps_its_mode(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    private = out / "stderr.txt"
    private.write_text("token " + TOKEN)
    private.chmod(0o600)
    bench._scrub(out, LOGIN)
    assert TOKEN not in private.read_text()
    assert stat.S_IMODE(private.stat().st_mode) == 0o600


def test_an_mcp_tool_of_a_server_the_config_does_not_name_needs_the_os_layer():
    scope = {"read": ["."], "write": ["."]}
    causes = fs_sandbox.os_layer_causes(["Read", "mcp__ghost__run"], {}, scope)
    assert any("mcp__ghost__run" in c for c in causes)
    # known-negative: a named server's tool is the server's cause only, not an unbound tool
    named = fs_sandbox.os_layer_causes(["Read", "mcp__fs__read"], {"fs": {"command": "x"}}, scope)
    assert named == ["an mcp server in the session"]


def test_a_short_proxy_password_is_redacted_only_in_its_full_userinfo_form(monkeypatch):
    monkeypatch.setattr(bench, "agent_env", lambda rt: {"HTTPS_PROXY": "http://bob:pw12@proxy.example:3128"})
    found = bench._run_secrets(None)
    assert "pw12" not in found.values() and "bob:pw12" not in found.values()
    assert "bob:pw12@" in found.values()
    # known-negative: a long password is still redacted on its own, wherever the run printed it
    monkeypatch.setattr(bench, "agent_env", lambda rt: {"HTTPS_PROXY": "http://bob:pr0xy-s3cret-pw@proxy:3128"})
    assert "pr0xy-s3cret-pw" in bench._run_secrets(None).values()


from test_bench import fake, tasks  # noqa: E402,F401  (fake is a fixture)
from test_d7_fs_sandbox import manifest  # noqa: E402


def test_a_layer_refused_row_in_the_probe_is_neither_counted_nor_charged(tmp_path, fake, monkeypatch):
    import pytest
    from ritma.loader import load
    claude, _argv = fake
    # A layer exists at launch (a restricting fs with no layer is refused before launch since the check runs the
    # agent's code); t2's layer then refuses at run time, which is the row this test is about.
    from ritma import fs_sandbox
    monkeypatch.setattr(fs_sandbox, "os_layer", lambda: ("landlock", ""))
    probe = bench.Probe(str(tasks(tmp_path, "t1", "t2")), max_total_usd=5.0, claude=str(claude),
                        logs=str(tmp_path / "l"))
    rows = iter([{"id": "t1", "status": "ok", "passed": True, "cost_usd": 0.25},
                 {"id": "t2", "status": "refused", "passed": False,
                  "reason": "sandbox.fs: layer 2 (landlock) refused before launch; nothing was started"}])
    monkeypatch.setattr(bench, "run_task", lambda *a, **k: next(rows))
    data, errors = load(manifest()[1])
    assert not errors, errors
    with pytest.raises(ValueError) as raised:
        probe(data, "files")
    assert "layer 2" in str(raised.value)
    # t1 ran and is one call at its cost; t2 started nothing and is neither (bench() does the same)
    runs, spent = probe.calls, probe.spent
    assert runs == 1 and spent == 0.25
