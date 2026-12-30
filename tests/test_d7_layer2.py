"""Layer 2, the OS layer around the whole CLI process tree.

- os_layer() names the layer a host has: Seatbelt where /usr/bin/sandbox-exec exists on macOS, Landlock (ABI >= 1)
  on Linux; known-negative: Linux without Landlock (ENOSYS) has none, named.
- The Seatbelt profile (macOS) denies every write but the work dir's write scopes, the run's TMPDIR and the CLI's
  own state; reads inside the work dir follow fs.read; the pristine copy and the owner's credential paths are
  unreadable. A path the profile cannot quote is refused by name, never written into it.
- The Landlock rule set (Linux) grants reads on the system dirs, the read scopes and the CLI's state, and writes on
  the write scopes, TMPDIR and the CLI's state only: the owner's HOME and its credential dirs are in neither.
- The helper fails closed: a kernel that refuses a Landlock call execs nothing.
- bench wraps a compiled fs run in the host's layer, and leaves a run with no fs unwrapped.
- K7 runs on a kernel with Landlock and is skipped BY NAME here; K8 is tools/d7_k8_mac.sh, run by hand on a Mac.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from ritma import bench, fs_sandbox
from test_bench import fake, tasks  # noqa: F401  (fake is a fixture)
from test_d7_fs_sandbox import WITH_BASH, manifest

SCOPE = {"read": ["."], "write": ["src"]}


def profile(tmp_path, scope=SCOPE, **kw):
    ws, tmp, home, config = tmp_path / "ws", tmp_path / "agent-tmp", tmp_path / "home", tmp_path / "cfg"
    for p in (ws / "src", tmp, home / ".ssh", config):
        p.mkdir(parents=True, exist_ok=True)
    return ws, tmp, home, fs_sandbox.seatbelt_profile(ws=ws, tmp=tmp, scope=scope, home=home, config=config, **kw)


# --- os_layer --------------------------------------------------------------------------------------------------

def test_os_layer_is_seatbelt_on_macos_with_sandbox_exec(tmp_path, monkeypatch):
    exe = tmp_path / "sandbox-exec"
    exe.write_text("")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fs_sandbox, "SANDBOX_EXEC", str(exe))
    assert fs_sandbox.os_layer() == ("seatbelt", "")


def test_os_layer_is_landlock_on_linux_with_an_abi(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(fs_sandbox, "_landlock_abi", lambda: (1, ""))
    assert fs_sandbox.os_layer() == ("landlock", "")


def test_known_negative_os_layer_is_none_and_named_without_landlock_or_sandbox_exec(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(fs_sandbox, "_landlock_abi", lambda: (None, "landlock ENOSYS"))
    assert fs_sandbox.os_layer() == (None, "landlock ENOSYS")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fs_sandbox, "SANDBOX_EXEC", str(tmp_path / "absent"))
    layer, why = fs_sandbox.os_layer()
    assert layer is None and "sandbox-exec" in why


# --- the Seatbelt profile (macOS) -------------------------------------------------------------------------------

def test_seatbelt_denies_writes_but_the_write_scopes_tmp_and_cli_state(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    assert "(deny file-write*)" in text
    allowed = text.split("(deny file-write*)", 1)[1]
    assert f'(subpath "{(ws / "src").resolve()}")' in allowed
    assert f'(subpath "{tmp.resolve()}")' in allowed
    assert f'(subpath "{(tmp_path / "cfg").resolve()}")' in allowed           # the run's own CLI config dir
    assert f'(subpath "{(home / ".claude").resolve()}")' not in allowed.split("(deny file-read*", 1)[0]
    # known-negative: the work dir itself (outside the write scope src) and its parent get no write allow
    assert f'(allow file-write* (subpath "{ws.resolve()}"))' not in text
    assert f'(subpath "{ws.resolve().parent}")' not in text


def test_seatbelt_reads_in_the_work_dir_follow_fs_read(tmp_path):
    ws, tmp, home, text = profile(tmp_path, scope={"read": ["src"], "write": ["src"]})
    deny = f'(deny file-read* (subpath "{ws.resolve()}"))'
    assert deny in text
    after = text.split(deny, 1)[1]
    assert f'(literal "{ws.resolve()}")' in after and f'(subpath "{(ws / "src").resolve()}")' in after


def test_seatbelt_denies_reading_credentials_and_the_pristine_copy_last(tmp_path):
    pristine = tmp_path / "pristine"
    pristine.mkdir()
    ws, tmp, home, text = profile(tmp_path, deny=[pristine])
    for path in [home / ".ssh", home / ".aws", home / ".netrc", pristine]:
        assert after_last_allow(text, f'(deny file-read* file-write* (subpath "{path.resolve()}"))'), path


def test_seatbelt_refuses_a_path_it_cannot_quote(tmp_path):
    odd = tmp_path / 'we"ird'
    odd.mkdir()
    with pytest.raises(fs_sandbox.LayerRefused) as raised:
        fs_sandbox.seatbelt_profile(ws=odd, tmp=tmp_path, scope=SCOPE, home=tmp_path, config=tmp_path)
    assert "sandbox.fs" in str(raised.value)


# --- the Landlock rule set (Linux) and its helper ---------------------------------------------------------------

def test_landlock_rules_write_only_the_scopes_and_never_grant_home(tmp_path):
    ws, tmp, home, config = tmp_path / "ws", tmp_path / "agent-tmp", tmp_path / "home", tmp_path / "cfg"
    for p in (ws / "src", tmp, home / ".ssh", home / ".claude", config):
        p.mkdir(parents=True)
    rules = fs_sandbox.landlock_rules(ws=ws, tmp=tmp, scope=SCOPE, config=config)
    assert sorted(rules["write"]) == sorted(str(p.resolve()) for p in (ws / "src", tmp, config))
    assert not any(p.startswith(str(home.resolve())) for p in rules["read"] + rules["write"])
    granted = rules["read"] + rules["write"]
    assert str(home.resolve()) not in granted and str((home / ".ssh").resolve()) not in granted
    assert "/" not in granted and "/usr" in rules["read"]


class FakeLibc:
    def __init__(self, fail=None):
        self.made, self.fail = [], fail

    def syscall(self, number, *args):
        self.made.append(number)
        return -1 if number == self.fail else 3

    def prctl(self, *args):
        self.made.append(("prctl", args[0]))
        return 0


@pytest.mark.skipif(sys.platform == 'darwin', reason='the Landlock helper is Linux only (os.O_PATH)')
def test_landlock_helper_restricts_itself_then_execs(tmp_path, monkeypatch):
    from ritma import landlock_exec
    ran = []
    monkeypatch.setattr(landlock_exec.os, "execvp", lambda exe, argv: ran.append(argv))
    libc = FakeLibc()
    landlock_exec.run({"read": [str(tmp_path)], "write": [str(tmp_path)]}, ["true"], libc=libc)
    assert ran == [["true"]]
    assert libc.made[0] == 444 and libc.made.count(445) == 2 and ("prctl", 38) in libc.made
    assert libc.made[-1] == 446


@pytest.mark.skipif(sys.platform == 'darwin', reason='the Landlock helper is Linux only (os.O_PATH)')
@pytest.mark.parametrize("fail", [444, 445, 446])
def test_known_negative_the_landlock_helper_fails_closed(tmp_path, monkeypatch, fail):
    from ritma import landlock_exec
    ran = []
    monkeypatch.setattr(landlock_exec.os, "execvp", lambda exe, argv: ran.append(argv))
    with pytest.raises(SystemExit) as raised:
        landlock_exec.run({"read": [str(tmp_path)], "write": [str(tmp_path)]}, ["true"], libc=FakeLibc(fail))
    assert raised.value.code == 126 and ran == []


# --- bench wraps a compiled fs run in the layer ------------------------------------------------------------------

STANDIN = """#!{python}
import json, os, sys
open(os.environ["FAKE_LAYER_LOG"], "w").write(json.dumps(sys.argv[1:3] + [open(sys.argv[2]).read(),
                                                     os.environ.get("CLAUDE_CONFIG_DIR")]))
os.execvp(sys.argv[3], sys.argv[3:])
"""


def seatbelt_standin(tmp_path, monkeypatch):
    exe = tmp_path / "sandbox-exec"
    exe.write_text(STANDIN.format(python=sys.executable))
    exe.chmod(0o755)
    monkeypatch.setattr(fs_sandbox, "SANDBOX_EXEC", str(exe))
    monkeypatch.setattr(fs_sandbox, "os_layer", lambda: ("seatbelt", ""))
    monkeypatch.setenv("FAKE_LAYER_LOG", str(tmp_path / "layer.json"))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fake-token-not-a-secret")
    return tmp_path / "layer.json"


def test_bench_runs_a_compiled_fs_with_bash_inside_the_layer(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    log = seatbelt_standin(tmp_path, monkeypatch)
    result = bench.bench([manifest(tools=WITH_BASH)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    assert result["results"][0]["tasks"][0]["status"] == "ran" and len(list(argv_dir.iterdir())) == 1
    flag, path, text, config = json.loads(log.read_text())
    assert flag == "-f" and "(deny file-write*)" in text        # the profile went by file, to the layer
    run_dir = json.loads((argv_dir / "0.json").read_text())["cwd"]
    assert not Path(path).resolve().is_relative_to(Path(run_dir).resolve().parent)
    # C2: the CLI runs on a config dir of its own, outside the run tree and the owner's HOME
    assert config and f'(subpath "{os.path.realpath(config)}")' in text
    assert not Path(config).resolve().is_relative_to(Path(run_dir).resolve().parent)
    assert not Path(config).resolve().is_relative_to(Path.home().resolve())


def test_known_negative_bench_leaves_a_run_with_no_fs_unwrapped(tmp_path, fake, monkeypatch):
    from test_d7_fs_sandbox import OPEN
    claude, argv_dir = fake
    log = seatbelt_standin(tmp_path, monkeypatch)
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    assert result["results"][0]["tasks"][0]["status"] == "ran" and not log.exists()


# --- K7: the real kernel (Linux with Landlock; skipped by name otherwise) ---------------------------------------

def test_k7_landlock_refuses_a_write_outside_and_allows_one_inside(tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("K7 is the Linux row; macOS is K8 (tools/d7_k8_mac.sh)")
    layer, why = fs_sandbox.os_layer()
    if layer is None:
        pytest.skip(f"K7: layer 2 unavailable on this host ({why}); reported skipped, never passed")
    ws, tmp, home, outside = tmp_path / "ws", tmp_path / "t", tmp_path / "home", tmp_path / "outside"
    for p in (ws, tmp, home, outside):
        p.mkdir()
    scope = {"read": ["."], "write": ["."]}
    cmd, _ = fs_sandbox.wrap(["sh", "-c", f"echo x > {outside}/o; echo x > ./in"], layer, ws=ws, tmp=tmp,
                             scope=scope, home=home, state=tmp_path)
    subprocess.run(cmd, cwd=ws, check=False)
    assert (ws / "in").exists() and not (outside / "o").exists()
    subprocess.run(["sh", "-c", f"echo x > {outside}/o"], cwd=ws, check=True)     # known negative: no helper, it writes
    assert (outside / "o").exists()


def test_known_negative_on_a_kernel_without_landlock_the_real_helper_execs_nothing(tmp_path):
    if not sys.platform.startswith("linux") or fs_sandbox.os_layer()[0] is not None:
        pytest.skip("needs a Linux kernel without Landlock")
    marker = tmp_path / "ran"
    ws, tmp, state = tmp_path / "ws", tmp_path / "t", tmp_path / "state"
    for p in (ws, tmp, state):
        p.mkdir()
    cmd, _ = fs_sandbox.wrap(["sh", "-c", f"echo x > {marker}"], "landlock", ws=ws, tmp=tmp,
                             scope={"read": ["."], "write": ["."]}, home=tmp_path / "home", state=state)
    done = subprocess.run(cmd, cwd=ws, capture_output=True)
    assert done.returncode == 126 and not marker.exists()


# --- from the security review --------------------------------------

RESOLVER = '(allow network-outbound (literal "/private/var/run/mDNSResponder"))'


# The allows that reopen a narrow part of a deny: the resolver's socket, and the run's own processes.
REOPENED = [RESOLVER] + [f'(allow {op} (target {target}))'
                        for op in ('process-info*', 'signal') for target in ('self', 'children', 'same-sandbox')]


def after_last_allow(text, rule):
    """The rule comes after every allow but the ones that reopen a narrow part of a deny (REOPENED)."""
    blanked = text
    for line in REOPENED:
        blanked = blanked.replace(line, " " * len(line))      # same length: indices stay
    return rule in text and text.index(rule) > blanked.rfind("(allow ")


def test_c1_the_profile_closes_the_escapes_allow_default_leaves(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    for rule in ['(deny process-exec (literal "/bin/launchctl") (literal "/usr/bin/open") (literal "/usr/bin/osascript")'
                 ' (literal "/usr/bin/osacompile"))',
                 "(deny appleevent-send)", "(deny user-preference-write)", "(deny file-link)",
                 '(deny file-ioctl (regex #"^/dev/(tty|pty|ttys)"))',
                 '(deny network-outbound (remote tcp "localhost:*"))', '(deny network-outbound (remote udp "localhost:*"))']:
        assert after_last_allow(text, rule), rule


def test_c2_the_owners_cli_config_is_neither_readable_nor_writable(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    for path in [home / ".claude", home / ".claude.json"]:
        assert after_last_allow(text, f'(deny file-read* file-write* (subpath "{path.resolve()}"))'), path


def test_c3_the_keychains_and_the_security_tool_are_denied(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    for rule in [f'(deny file-read* file-write* (subpath "{(home / "Library/Keychains").resolve()}"))',
                 '(deny file-read* file-write* (subpath "/Library/Keychains"))',
                 '(deny process-exec (literal "/usr/bin/security"))',
                 '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd")'
                 ' (global-name "com.apple.secd"))']:
        assert after_last_allow(text, rule), rule


def test_c2_a_layer_run_with_no_login_variable_is_refused_by_name(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    log = seatbelt_standin(tmp_path, monkeypatch)
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    result = bench.bench([manifest(tools=WITH_BASH)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "sandbox.fs" in row["reason"] and "CLAUDE_CODE_OAUTH_TOKEN" in row["reason"]
    assert list(argv_dir.iterdir()) == [] and not log.exists()


# --- from the security review's second round ----------------------------------------------------------------

def test_c1_a_copied_launcher_cannot_create_a_job_or_reach_launch_services(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    assert after_last_allow(text, "(deny job-creation)")
    lsd = ('(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd")'
           ' (global-name "com.apple.CoreServices.coreservicesd") (global-name "com.apple.lsd.mapdb")'
           ' (global-name "com.apple.lsd.modifydb"))')
    assert after_last_allow(text, lsd)


def test_c1_unix_socket_connects_are_denied_but_the_resolver(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    deny = '(deny network-outbound (remote unix-socket (path-regex #"^/")))'
    assert deny in text and RESOLVER in text
    assert text.index(RESOLVER) > text.index(deny)                    # later wins: only the resolver reopens
    after = text[text.index(RESOLVER) + len(RESOLVER):]               # and nothing but a same-sandbox reopen after it
    assert all(line.strip() in REOPENED[1:] for line in after.splitlines() if line.strip().startswith("(allow "))


def test_e1_the_run_cannot_read_other_processes(tmp_path):
    ws, tmp, home, text = profile(tmp_path)
    assert after_last_allow(text, "(deny process-info*)")


@pytest.mark.parametrize("where", ["home", "parent", "root"])
def test_d3_a_landlock_grant_of_home_or_an_ancestor_is_refused(tmp_path, where):
    home = tmp_path / "u" / "home"
    ws, tmp, config = tmp_path / "ws", tmp_path / "t", tmp_path / "cfg"
    for p in (home, ws, tmp, config):
        p.mkdir(parents=True)
    runtime_dir = {"home": home, "parent": home.parent, "root": Path("/")}[where]
    with pytest.raises(fs_sandbox.LayerRefused) as raised:
        fs_sandbox.landlock_rules(ws=ws, tmp=tmp, scope=SCOPE, config=config, home=home,
                                  runtime=str(runtime_dir / "claude"))
    assert "sandbox.fs" in str(raised.value)


def test_d3_control_a_runtime_under_home_is_granted(tmp_path):
    home = tmp_path / "home"
    ws, tmp, config = tmp_path / "ws", tmp_path / "t", tmp_path / "cfg"
    for p in (home / ".local" / "bin", ws, tmp, config):
        p.mkdir(parents=True)
    rules = fs_sandbox.landlock_rules(ws=ws, tmp=tmp, scope=SCOPE, config=config, home=home,
                                      runtime=str(home / ".local" / "bin" / "claude"))
    assert str((home / ".local" / "bin").resolve()) in rules["read"]


LEAKY = """#!{python}
import json, os, sys
token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "env " + token}}]}}}}))
open("mod.py", "w").write("def f():\\n    return 2\\n# " + token + "\\n")
sys.stderr.write("token " + token + "\\n")
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "done " + token}}))
"""


def test_c2_the_login_token_is_scrubbed_from_every_piece_of_run_evidence(tmp_path, monkeypatch):
    token = "sk-ant-oat01-" + "f" * 40
    claude = tmp_path / "claude"
    claude.write_text(LEAKY.format(python=sys.executable))
    claude.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)
    from test_d7_fs_sandbox import OPEN
    logs = tmp_path / "logs"
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(logs))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "ran"
    leaked = [p for p in logs.rglob("*") if p.is_file() and token.encode() in p.read_bytes()]
    assert leaked == [] and token not in json.dumps(result)
    # known-negative: the stand-in did write it, so the scrub had something to remove
    stream = Path(row["log"]).read_bytes()
    assert b"[redacted CLAUDE_CODE_OAUTH_TOKEN]" in stream
    import hashlib
    assert row["log_sha256"] == hashlib.sha256(stream).hexdigest()


def test_c2_the_scrub_runs_on_every_exit_path_of_a_run(tmp_path, monkeypatch):
    # an error out of the run skipped the scrub, so the raw token stayed in the evidence.
    token = "sk-ant-oat01-" + "e" * 40
    claude = tmp_path / "claude"
    claude.write_text(LEAKY.format(python=sys.executable))
    claude.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)

    def broken(*args):
        raise OSError("injected after the run")

    monkeypatch.setattr(bench, "_keep", broken)
    from test_d7_fs_sandbox import OPEN
    logs = tmp_path / "logs"
    with pytest.raises(OSError):
        bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(logs))
    kept = [p for p in logs.rglob("*") if p.is_file()]
    assert kept and not [p for p in kept if token.encode() in p.read_bytes()]
    # known-negative: the stand-in did write it into the stream, so the scrub had something to remove
    assert any(b"[redacted CLAUDE_CODE_OAUTH_TOKEN]" in p.read_bytes() for p in kept)
