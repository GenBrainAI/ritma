"""Deterministic delayed-event models for the socket test fixtures (no host-speed assertion)."""
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import test_sse_proxy as sse


@pytest.mark.parametrize("method,owner,index", [
    ("test_no_response_prefix_before_complete_upstream", "test_no_response_prefix_before_complete_upstream", 1),
    ("test_stop_during_upstream_marks_unresolved_until_worker_exits", "test_stop_during_upstream_marks_unresolved_until_worker_exits", 1),
    ("test_body_write_failure_is_not_forwarded", "_failed_downstream_write", 0),
    ("test_partial_body_write_failure_is_not_forwarded", "_failed_downstream_write", 0),
    ("test_disconnect_while_upstream_in_flight_never_records_forwarded", "test_disconnect_while_upstream_in_flight_never_records_forwarded", 0),
    ("test_disconnect_while_upstream_in_flight_never_records_forwarded", "test_disconnect_while_upstream_in_flight_never_records_forwarded", 2),
])
def test_delayed_sse_event(method, owner, index):
    real_event = threading.Event
    created = []

    class DelayedEvent(real_event):
        # Completion is delivered after .11 * 10 virtual seconds. The real
        # producer still runs: only delivery to the observer is controlled.
        def __init__(self):
            super().__init__()
            self.produced = real_event()
        def set(self):
            self.produced.set()
        def wait(self, timeout=None):
            assert self.produced.wait(10), "producer never reached the event"
            if timeout is not None and timeout < 1.1:
                return False
            super().set()
            return super().wait(timeout)

    def event():
        if sys._getframe(1).f_code.co_name == owner:
            number = len(created)
            created.append(number)
            if number == index:
                return DelayedEvent()
        return real_event()

    result = unittest.TestResult()
    with patch.object(threading, "Event", event):
        sse.SSEProxyTests(method).run(result)
    assert result.wasSuccessful(), str(result.failures + result.errors)


def test_delayed_forwarded_record():
    original_setup = sse.SSEProxyTests.setUp
    original_wait = threading.Event.wait
    pending = []
    produced = threading.Event()
    target = []
    clock = [0.0]

    def setup(case):
        original_setup(case)
        target.append(getattr(case, "forwarded", None))
        original = case.proxy._event
        def record(reason):
            if reason == "forwarded":
                pending.append(lambda: original(reason))
                produced.set()
            else:
                original(reason)
        case.proxy._event = record

    def wait(event, timeout=None):
        if target and event is target[0]:
            assert original_wait(produced, 10), "forwarded producer never completed"
            if timeout is not None and timeout < 1.1:
                return False
            pending.pop(0)()
        return original_wait(event, timeout)

    def now():
        clock[0] += .6
        return clock[0]

    # Patch only the test module clock: the product still uses real time.
    import test_sse_proxy
    result = unittest.TestResult()
    with patch.object(sse.SSEProxyTests, "setUp", setup), \
            patch.object(threading.Event, "wait", wait), \
            patch.object(test_sse_proxy, "time", SimpleNamespace(monotonic=now, sleep=lambda _: None)):
        sse.SSEProxyTests("test_ordinary_stream_fixed_headers_and_single_provider_call").run(result)
    assert result.wasSuccessful(), str(result.failures + result.errors)


def test_silent_surviving_writer_is_rejected(tmp_path, monkeypatch):
    import shlex
    import test_bench_scoring as scoring
    from test_bench import fake
    from ritma import bench

    claude, _ = fake.__wrapped__(tmp_path, monkeypatch)
    setenv = monkeypatch.setenv
    groups = []
    reap = bench._reap_group

    def delayed_writer(name, value, **kwargs):
        if name == 'FAKE_BACKGROUND' and 'sleep 0.05' in value:
            # Old observation window: a writer paused before its next tick
            # stays silent throughout it. No scheduling race or real delay
            # is needed to model the 0.05 * 10 > 0.4 blind spot.
            value = 'exec ' + shlex.quote(sys.executable) + " -c 'import threading; threading.Event().wait()'"
        setenv(name, value, **kwargs)

    monkeypatch.setattr(monkeypatch, 'setenv', delayed_writer)
    def reap_reports_success(group):
        # The reap claims success but signals nothing: the writer survives, and only the
        # writer check can catch it (a False return would end the row before the check).
        groups.append(group)
        return True

    monkeypatch.setattr(bench, '_reap_group', reap_reports_success)
    try:
        with pytest.raises(AssertionError, match='writer survived'):
            scoring.test_kn_a_background_writer_left_by_the_agent_is_killed_before_the_check(
                tmp_path, (claude, None), monkeypatch)
    finally:
        # Narrow mutation only; always clean the actual isolated process group.
        for group in groups:
            reap(group)


def test_deadline_refusal_does_not_require_a_socket_exception():
    from ritma import key_proxy
    clock = [0.0]

    class DelayedTimer:
        def __init__(self, seconds, callback):
            self.seconds = seconds
        def start(self):
            # Model a request worker scheduled only after its .05s budget.
            # The callback has not run yet: the deadline check must refuse.
            if self.seconds == .05:
                clock[0] += .05 * 10
        def cancel(self):
            pass

    result = unittest.TestResult()
    with patch.object(key_proxy, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
            patch.object(threading, 'Timer', DelayedTimer):
        sse.SSEProxyTests('test_late_upstream_result_never_forwards').run(result)
    assert result.wasSuccessful(), str(result.failures + result.errors)
