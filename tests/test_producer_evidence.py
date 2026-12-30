"""Model a controller descheduled beyond the old producer gates, without sleeping."""
import sys
import threading
import unittest
from unittest.mock import patch

import pytest
import test_sse_proxy as sse


@pytest.mark.parametrize('method', [
    'test_no_response_prefix_before_complete_upstream',
    'test_stop_during_upstream_marks_unresolved_until_worker_exits',
    'test_disconnect_while_upstream_in_flight_never_records_forwarded',
])
def test_controller_resumes_after_old_gate_budget(method):
    real_event = threading.Event
    expired = []

    class SlowControllerEvent(real_event):
        def wait(self, timeout=None):
            if timeout == 2:
                # Controller resumes at virtual t=20, beyond the old 2 s gate.
                # Timeout is not release evidence, even if the outer test passes.
                expired.append(True)
                return False
            return super().wait(timeout)

    def event():
        if sys._getframe(1).f_code.co_name == method:
            return SlowControllerEvent()
        return real_event()

    result = unittest.TestResult()
    with patch.object(threading, 'Event', event):
        sse.SSEProxyTests(method).run(result)
    assert not expired, 'producer advanced on timeout before controller release'
    assert result.wasSuccessful(), str(result.failures + result.errors)


def test_prefix_scheduled_after_old_quiet_window_is_rejected():
    """Send a valid speculative header on gate release, after the old quiet recv.

    Suppress the later duplicate so this checks ordering, not malformed HTTP.
    """
    import socketserver
    real_event = threading.Event
    original_write = socketserver._SocketWriter.write
    injected, suppressed = [], []

    class DelayedPrefix(real_event):
        def wait(self, timeout=None):
            released = super().wait(timeout)
            if released:
                frame = sys._getframe(1)
                while frame and frame.f_code.co_name != 'do_POST':
                    frame = frame.f_back
                assert frame is not None, 'producer was not inside the request handler'
                handler = frame.f_locals['self']
                header = (b'HTTP/1.0 200 OK\r\nContent-Type: text/event-stream\r\n'
                          b'Content-Length: ' + str(len(sse.ORDINARY)).encode() +
                          b'\r\nConnection: close\r\n\r\n')
                handler.wfile.write(header)
                injected.append(True)
            return released

    def write(writer, data):
        if injected and data.startswith(b'HTTP/'):
            suppressed.append(True)
            return len(data)
        return original_write(writer, data)

    created = []
    def event():
        if sys._getframe(1).f_code.co_name == 'test_no_response_prefix_before_complete_upstream':
            created.append(True)
            if len(created) == 1:
                return DelayedPrefix()
        return real_event()

    result = unittest.TestResult()
    with patch.object(threading, 'Event', event), \
            patch.object(socketserver._SocketWriter, 'write', write):
        sse.SSEProxyTests('test_no_response_prefix_before_complete_upstream').run(result)
    assert injected and suppressed, 'late speculative-prefix model did not run'
    rejected = (not result.errors and len(result.failures) == 1 and
                'response prefix preceded upstream completion' in result.failures[0][1])
    assert result.wasSuccessful() or rejected, 'prefix model caused an unrelated fixture failure'
    assert rejected, 'quiet-window fixture accepted a late speculative response prefix'
