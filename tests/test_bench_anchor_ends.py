"""The bench's anchor (the run's group leader) never outlives the bench, and reaping it never hangs.

point 1: an interrupt or an error inside a run, or the bench itself dying, must not leave the anchor paused for ever.
point 2: a refused SIGTERM still gets a SIGKILL, and the wait for the anchor is bounded and reported.
points 3 and 4: the status report is capped and parsed strictly; a run with no status says so.
"""
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from ritma import bench
from test_bench import fake, manifest, tasks  # noqa: F401  (fake is a fixture)

REAL_KILLPG = os.killpg


def _gone(pid: int, seconds: float = 10) -> bool:
    """True once ``pid`` no longer runs (absent, or a zombie its new parent has not reaped yet)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not out or out.startswith("Z"):
            return True
        time.sleep(0.1)
    return False


def _kill(proc) -> None:
    """Test cleanup: SIGKILL the anchor's group only while the anchor is unreaped (poll() reaps it if it exited), so a
    cleanup never signals an id that may already belong to someone else."""
    if proc.poll() is not None:
        return
    try:
        REAL_KILLPG(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _anchor(cmd):
    """Start an anchor the way the bench does; return it and every fd the bench keeps for it."""
    started = bench._start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return started[0], list(started[1:])


def _close(fds):
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass


def test_an_interrupt_mid_run_leaves_no_anchor(tmp_path, fake, monkeypatch):
    claude, _ = fake
    anchors = []
    real_start = bench._start

    def start(cmd, **popen):
        started = real_start(cmd, **popen)
        anchors.append(started[0])
        return started

    def interrupted(status_r, seconds):
        time.sleep(0.5)  # the agent is running (SLEEP)
        raise KeyboardInterrupt

    monkeypatch.setattr(bench, "_start", start)
    monkeypatch.setattr(bench, "_await_status", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            bench.bench([manifest(seconds=60)], tasks(tmp_path, "t1", extra="SLEEP"), claude=str(claude),
                        logs=str(tmp_path / "logs"))
        assert anchors, "the bench started no anchor"
        assert anchors[0].poll() is not None, "the anchor is still running after the interrupt"
    finally:
        for proc in anchors:
            _kill(proc)
            proc.wait()


def test_the_anchor_exits_when_the_bench_dies():
    """A bench killed with SIGKILL runs no handler; its anchor must still end (EOF on a pipe the bench held).

    The bench dies after the anchor reported: before that, the anchor's own status write fails and ends it."""
    probe = textwrap.dedent("""
        import os, subprocess, sys
        from ritma import bench
        started = bench._start([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        assert bench._await_status(started[1], 20) is not None   # the agent ended and the anchor reported
        print(started[0].pid, flush=True)
        os._exit(9)   # like SIGKILL: no finally, no atexit
    """)
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=30)
    pid = int(out.stdout.split()[0])
    # The anchor was reparented, so it is not this test's child: never signal it, only report it.
    assert _gone(pid), f"stray anchor pid {pid} left running after the bench died"


def _reap_in_thread(proc, seconds=20):
    result = []
    worker = threading.Thread(target=lambda: result.append(bench._reap_group(proc)), daemon=True)
    worker.start()
    worker.join(seconds)
    return worker, result


def test_a_refused_sigterm_still_sends_sigkill(monkeypatch):
    sent = []

    def killpg(pgid, sig):
        if sig:
            sent.append(sig)
        if sig == signal.SIGTERM:
            raise PermissionError(1, "refused")
        return REAL_KILLPG(pgid, sig)

    proc, fds = _anchor([sys.executable, "-c", "pass"])
    monkeypatch.setattr(bench.os, "killpg", killpg)
    try:
        worker, _ = _reap_in_thread(proc)
        assert not worker.is_alive(), "_reap_group hangs after a refused SIGTERM"
        assert signal.SIGKILL in sent, f"no SIGKILL after the refused SIGTERM: {sent}"
        assert proc.returncode is not None
    finally:
        worker.join(10)   # the reap ends first, so the cleanup never races it
        _kill(proc)
        _close(fds)


def test_the_wait_for_the_anchor_is_bounded_and_reported(monkeypatch, capsys):
    def killpg(pgid, sig):
        if sig:
            raise PermissionError(1, "refused")
        return REAL_KILLPG(pgid, sig)

    monkeypatch.setattr(bench, "GRACE_SECONDS", 1)
    proc, fds = _anchor([sys.executable, "-c", "pass"])
    monkeypatch.setattr(bench.os, "killpg", killpg)
    try:
        worker, result = _reap_in_thread(proc)
        assert not worker.is_alive(), "_reap_group waits for ever for an anchor that does not exit"
        assert result == [False]
        assert "did not exit" in capsys.readouterr().err
    finally:
        worker.join(10)   # the reap ends first, so the cleanup never races it
        _kill(proc)
        proc.wait()
        _close(fds)


def test_the_status_read_is_capped():
    r, w = os.pipe()
    os.write(w, b"1" * 500)
    os.close(w)
    try:
        assert len(bench._await_status(r, 5)) <= 65
    finally:
        os.close(r)


@pytest.mark.parametrize("report", [b"", b"--5", b"\xc2\xb2", b"7 extra"], ids=["empty", "double-minus", "superscript", "trailing"])
def test_a_run_with_no_valid_status_says_no_status(tmp_path, fake, monkeypatch, report):
    claude, _ = fake
    real = bench._await_status
    reads = []

    def forged(status_r, seconds):
        data = real(status_r, seconds)
        reads.append(data)
        return report if data is not None else None

    monkeypatch.setattr(bench, "_await_status", forged)
    result = bench.bench([manifest(seconds=60)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert reads and reads[0] is not None
    assert row["status"] == "error" and "no status" in row["reason"], row


def test_cleanups_never_signal_a_reaped_anchor(monkeypatch):
    """review point 3: the test-side cleanup must not signal an anchor that is already reaped (its id may be reused)."""
    proc, fds = _anchor([sys.executable, "-c", "pass"])
    assert bench._reap_group(proc) and proc.returncode is not None
    sent = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append((pgid, sig)))
    monkeypatch.setitem(globals(), "REAL_KILLPG", lambda pgid, sig: sent.append((pgid, sig)))
    try:
        _kill(proc)
        assert sent == [], f"the cleanup signalled a reaped anchor: {sent}"
    finally:
        _close(fds)


def test_a_group_that_did_not_end_is_an_error_row_and_no_check_runs(tmp_path, fake, monkeypatch):
    """review point 1: when the reap reports failure the row is an error and the workspace is never checked."""
    claude, _ = fake
    real = bench._reap_group
    checks = []
    monkeypatch.setattr(bench, "_reap_group", lambda proc: real(proc) and False)
    real_check = bench.run_check

    def run_check(task, workspace, *a, **k):  # the known-negative pre-check also calls it, on its own copy
        checks.append(Path(workspace))
        return real_check(task, workspace, *a, **k)

    monkeypatch.setattr(bench, "run_check", run_check)
    result = bench.bench([manifest(seconds=60)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "error" and "did not end" in row["reason"], row
    assert checks, "the known-negative pre-check did not run"
    assert not [w for w in checks if w.parent.name.startswith("ritma-bench-")], \
        f"run_check ran on the run's workspace though its group did not end: {checks}"


def test_an_interrupted_reap_after_the_anchor_died_kills_the_pinned_group_then_reaps(tmp_path, fake, monkeypatch):
    """an interrupt inside the reap after the anchor is
    already dead must still SIGKILL the group, while the anchor is unreaped (a zombie still pins the group id), and
    only then reap it. The old rule (poll() reaps and nothing is signalled) let a TERM-ignoring agent that killed its
    own anchor outlive the bench. Nothing is signalled once the anchor is reaped."""
    claude, _ = fake
    real = bench._reap_group
    reaped, sent, targets = [], [], []

    def record(pgid, sig):
        if sig:
            sent.append((sig, reaped[0].returncode is None))   # was the anchor still unreaped (the group pinned)?
            targets.append(pgid)
        return REAL_KILLPG(pgid, sig)

    def interrupted(proc):
        reaped.append(proc)
        if len(reaped) == 1:
            REAL_KILLPG(proc.pid, signal.SIGKILL)   # ours, unreaped: the group is pinned
            assert _gone(proc.pid)                  # now a zombie, not yet reaped
            monkeypatch.setattr(bench.os, "killpg", record)
            raise KeyboardInterrupt
        return real(proc)

    monkeypatch.setattr(bench, "_reap_group", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            bench.bench([manifest(seconds=60)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
        assert reaped and reaped[0].returncode is not None, "the dead anchor was left unreaped"
        assert (signal.SIGKILL, True) in sent, f"the except path did not SIGKILL the pinned group: {sent}"
        assert all(pinned for _, pinned in sent), f"a signal went to the group after the anchor was reaped: {sent}"
        assert targets and set(targets) == {reaped[0].pid}, f"a signal went to a group other than the anchor's: {targets}"
    finally:
        monkeypatch.setattr(bench.os, "killpg", REAL_KILLPG)
        for proc in reaped:
            _kill(proc)


HOSTILE = """#!{python}
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open({pid_file!r}, "w") as out:
    out.write(str(os.getpid()))
if {kill_anchor}:
    os.kill(os.getppid(), signal.SIGKILL)
time.sleep(60)
"""


@pytest.mark.parametrize("kill_anchor", [True, False], ids=["agent-kills-its-anchor", "control-anchor-alive"])
def test_an_interrupt_in_the_grace_wait_leaves_no_term_ignoring_agent(tmp_path, monkeypatch, kill_anchor):
    """an agent that ignores SIGTERM, and in the hostile case SIGKILLs its own anchor,
    must not outlive a bench interrupted inside the SIGTERM grace wait. The control (anchor alive) passed before."""
    pid_file = tmp_path / "agent.pid"
    claude = tmp_path / "claude"
    claude.write_text(HOSTILE.format(python=sys.executable, pid_file=str(pid_file), kill_anchor=kill_anchor))
    claude.chmod(0o755)
    probes = []
    real_probe = bench._others_alive

    in_check = []                   # the task check's own group reap probes too (run_check confined); not the agent's
    real_check = bench._check_group

    def flagged(*a, **k):
        in_check.append(1)
        try:
            return real_check(*a, **k)
        finally:
            in_check.pop()

    def interrupted(pgid):          # ONE interrupt, at the first probe of the TERM grace wait (SIGTERM is sent and the
        if in_check:                # agent ignored it); later probes, the except path's own reap, are the real ones
            return real_probe(pgid)
        probes.append(pgid)
        if len(probes) > 1:
            return real_probe(pgid)
        deadline = time.monotonic() + 10
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr(bench, "_others_alive", interrupted)
    monkeypatch.setattr(bench, "_check_group", flagged)
    agent = None
    try:
        with pytest.raises(KeyboardInterrupt):
            bench.bench([manifest(seconds=3)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))  # the control times out at 3 s
        assert probes, "the bench never reached the TERM grace wait"
        agent = int(pid_file.read_text())
        assert _gone(agent), "a TERM-ignoring agent outlived the interrupted bench"
        assert kill_anchor or len(probes) > 1, "control: the except path did not run its own reap"
    finally:
        # Test cleanup: the agent's pid is read from a file it wrote, so never signal a pid that is not a plain
        # other process (<= 1, the test itself, its parent or its own group id).
        safe = agent is not None and agent > 1 and agent not in (os.getpid(), os.getppid(), os.getpgrp())
        if safe and not _gone(agent, 0.5):
            os.kill(agent, signal.SIGKILL)
