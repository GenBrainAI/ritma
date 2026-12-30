"""a user with only a Claude subscription token can run `ritma bench`.

The rule: a model run uses the API key if one is available, otherwise the subscription. A subscription
user has only CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`), so the claude run must receive it.

- A claude-code bench run gets CLAUDE_CODE_OAUTH_TOKEN from the host; the value never appears in what
  bench prints, returns, or writes (its logs and workspaces under the test dir).
- Known-negative: every other CLAUDE_CODE_* name (CLAUDE_CODE_USE_BEDROCK, CLAUDE_CODE_EFFORT) and
  CLAUDECODE stay out; codex and cursor runs do not get the token.
- With ANTHROPIC_API_KEY also set, both reach the run. That matches the rule: claude itself prefers the
  API key over the OAuth token when both are present.

Only synthetic values are used. The fake claude is test_bench's, with one line that records the token.
"""
import json
import sys
from pathlib import Path

import pytest

from ritma import bench
from ritma.runtimes import runtime
from test_bench import FAKE, manifest, tasks

OAUTH = "sk-ant-oat01-TESTONLY"
API_KEY = "sk-ant-api03-TESTONLY"
DROPPED = {"CLAUDECODE": "1", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_EFFORT": "max"}


def files_holding(root: Path, value: str, skip: Path) -> list[str]:
    needle = value.encode()
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and skip not in p.parents and needle in p.read_bytes())


@pytest.fixture
def recording_claude(tmp_path, monkeypatch):
    """test_bench's fake claude, plus a record of the token value it was started with (outside the logs)."""
    probe = tmp_path / "probe"
    probe.mkdir()
    record = (f"open({str(probe / 'token.txt')!r}, 'w').write(os.environ.get('CLAUDE_CODE_OAUTH_TOKEN', '<unset>'))\n"
              f"open({str(probe / 'key.txt')!r}, 'w').write(os.environ.get('ANTHROPIC_API_KEY', '<unset>'))\n"
              f"open({str(probe / 'names.json')!r}, 'w').write(json.dumps(sorted(os.environ)))\n")
    imports = "import json, os, sys, time\n"
    before, found, after = FAKE.format(python=sys.executable).partition(imports)
    assert found, "test_bench.FAKE changed its import line"
    path = tmp_path / "claude"
    path.write_text(before + imports + record + after)
    path.chmod(0o755)
    argv_dir = tmp_path / "argv_dir"
    argv_dir.mkdir()
    monkeypatch.setenv("FAKE_ARGV_DIR", str(argv_dir))
    monkeypatch.setenv("FAKE_FIX", json.dumps({"mod.py": "def f():\n    return 2\n"}))
    return path, probe


def run_bench(tmp_path, claude, capsys):
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    shown = capsys.readouterr()
    return json.dumps(result, default=str) + shown.out + shown.err


def test_subscription_token_reaches_the_claude_run_and_is_never_shown(tmp_path, recording_claude, monkeypatch, capsys):
    claude, probe = recording_claude
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", OAUTH)
    for name, value in DROPPED.items():
        monkeypatch.setenv(name, value)
    shown = run_bench(tmp_path, claude, capsys)
    reached = (probe / "token.txt").exists() and (probe / "token.txt").read_text() == OAUTH
    assert reached, "CLAUDE_CODE_OAUTH_TOKEN did not reach the claude run"
    # Known-negative: the allowlist gains one name; other CLAUDE_CODE_* and CLAUDECODE stay out.
    leaked = sorted(set(DROPPED) & set(json.loads((probe / "names.json").read_text())))
    assert leaked == [], f"parent session variables reached the run: {leaked}"
    printed = OAUTH in shown
    assert not printed, "bench printed or returned the subscription token value"
    holders = files_holding(tmp_path, OAUTH, probe)
    assert holders == [], f"files holding the subscription token value: {holders}"
    # Control: the scan finds the value where it is planted (the fake's own record).
    assert files_holding(probe, OAUTH, tmp_path / "none") == ["token.txt"]


def test_api_key_and_subscription_token_both_reach_the_claude_run(tmp_path, recording_claude, monkeypatch, capsys):
    # claude prefers ANTHROPIC_API_KEY when both are set: the API key if available, else the subscription.
    claude, probe = recording_claude
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", OAUTH)
    monkeypatch.setenv("ANTHROPIC_API_KEY", API_KEY)
    shown = run_bench(tmp_path, claude, capsys)
    both = (probe / "token.txt").read_text() == OAUTH and (probe / "key.txt").read_text() == API_KEY
    assert both, "both credentials should reach the claude run"
    for value in (OAUTH, API_KEY):
        printed = value in shown
        assert not printed, "bench printed or returned a credential value"
        holders = files_holding(tmp_path, value, probe)
        assert holders == [], f"files holding a credential value: {holders}"


@pytest.mark.parametrize("target", ["codex", "cursor"])
def test_other_clis_never_get_the_subscription_token(monkeypatch, target):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", OAUTH)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in bench.agent_env(runtime(target))
