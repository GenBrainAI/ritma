"""The bench signals a run's process group only while that group's leader is still unreaped (cycle 5 Mac 6b).

A reaped leader frees its pid, which is the group id. Another process can then take that pid and lead its
own group, and a later killpg would hit it. So every killpg the bench sends must find the leader not yet reaped.
"""
import os
import sys

import pytest

from ritma import bench
from test_bench import fake, manifest, tasks  # noqa: F401  (fake is a fixture)

needs_waitid = pytest.mark.skipif(not hasattr(os, "waitid"), reason="the observer needs os.waitid WNOWAIT (Linux; macOS 3.13+)")


def _observe(monkeypatch):
    sent = []
    real = os.killpg

    def killpg(pgid, sig):
        if sig != 0:
            try:
                os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)  # running or exited, not reaped
                pinned = True
            except ChildProcessError:
                pinned = False  # the leader is already reaped (or is not ours): its pid may be reused
            sent.append((sig, pinned))
        return real(pgid, sig)

    monkeypatch.setattr(bench.os, "killpg", killpg)
    return sent


@needs_waitid
@pytest.mark.parametrize("extra,seconds", [("", 60), ("SLEEP", 1)], ids=["exited", "timed-out"])
def test_every_group_signal_finds_the_leader_unreaped(tmp_path, fake, monkeypatch, extra, seconds):
    claude, _ = fake
    monkeypatch.setenv("FAKE_BACKGROUND", "sleep 30")   # a process the agent leaves running
    sent = _observe(monkeypatch)
    result = bench.bench([manifest(seconds=seconds)], tasks(tmp_path, "t1", extra=extra), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["killed"] is (extra == "SLEEP")
    assert sent, "the bench sent no group signal: the leftover process was not stopped"
    unpinned = [sig for sig, pinned in sent if not pinned]
    assert not unpinned, f"killpg after the leader was reaped: signals {unpinned}"


def test_known_negative_the_observer_sees_a_reaped_leader(monkeypatch):
    """Control: the observer must report a group signalled after its leader was reaped."""
    import subprocess
    if not hasattr(os, "waitid"):
        pytest.skip("needs os.waitid")
    sent = _observe(monkeypatch)
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    proc.wait()
    try:
        bench.os.killpg(proc.pid, 15)
    except (ProcessLookupError, PermissionError):
        pass
    assert sent == [(15, False)]
