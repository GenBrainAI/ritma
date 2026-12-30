"""Deterministic slow-step controls for transport test budgets, not host-speed checks."""
import http.client
import socket
import ssl
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from ritma import key_proxy
import test_key_proxy_transport as key_tests
import test_sse_proxy as proxy_tests
import test_sse_transport as stream_tests


def run_case(kind, method):
    result = unittest.TestResult()
    unittest.TestSuite([kind(method)]).run(result)
    assert result.wasSuccessful(), str(result.failures + result.errors)


@pytest.mark.parametrize('module,kind,method', [
    (key_tests, key_tests.TransportTests, 'test_dns_deadline_does_not_send_after_late_resolution'),
    (stream_tests, stream_tests.SSETransportTests, 'test_drip_bytes_cannot_extend_absolute_deadline'),
])
def test_delayed_observer(module, kind, method):
    clock = [0.0]
    def now():
        clock[0] += .06 * 10
        return clock[0]
    # The product clock is untouched: the observer is rescheduled .6s later.
    with patch.object(module, 'time', SimpleNamespace(monotonic=now, sleep=time.sleep), create=True):
        run_case(kind, method)


@pytest.mark.parametrize('kind,method', [
    (key_tests.TransportTests, 'test_actual_tls_fixed_host_route_auth_and_redirect_refusal'),
    (stream_tests.SSETransportTests, 'test_fragmented_tls_stream_uses_fixed_origin_and_accept'),
])
def test_tls_step_takes_ten_times_longer(kind, method):
    clock = [0.0]
    original = ssl.SSLContext.wrap_socket
    steps = []
    def wrap(context, *args, **kwargs):
        connection = original(context, *args, **kwargs)
        if kwargs.get('do_handshake_on_connect') is False:
            clock[0] += .15 * 10
            steps.append(clock[0])
        return connection
    with patch.object(key_proxy, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
            patch.object(ssl.SSLContext, 'wrap_socket', wrap):
        run_case(kind, method)
    assert steps, 'TLS slow-step model was not exercised'


@pytest.mark.parametrize('kind,method,operation', [
    (proxy_tests.SSEProxyTests, 'test_no_response_prefix_before_complete_upstream', 'create'),
    (proxy_tests.SSEProxyTests, 'test_no_response_prefix_before_complete_upstream', 'read'),
    (proxy_tests.SSEProxyTests, 'test_stop_during_upstream_marks_unresolved_until_worker_exits', 'http'),
    (proxy_tests.SSEProxyTests, 'test_disconnect_mid_request_never_calls_provider', 'create'),
    (proxy_tests.SSEProxyTests, 'test_slow_reader_write_exits_at_request_deadline', 'connect'),
    (proxy_tests.SSEProxyTests, 'test_disconnect_while_upstream_in_flight_never_records_forwarded', 'create'),
    (key_tests.StoreBoundaryTests, 'test_slow_client_is_closed_and_proxy_remains_usable', 'create'),
    (key_tests.StoreBoundaryTests, 'test_stuck_trusted_transport_reports_cleanup_unresolved', 'http'),
])
def test_socket_step_takes_ten_times_longer(kind, method, operation):
    exercised = []
    owner = threading.current_thread()
    def step(budget):
        exercised.append(budget)
        if budget is not None and budget < .15 * 10:
            raise socket.timeout('controlled socket step exceeded fixture budget')

    if operation == 'create':
        original = socket.create_connection
        def call(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, *args, **kwargs):
            if sys._getframe(1).f_code.co_name == method:
                step(timeout)
            return original(address, timeout, *args, **kwargs)
        target, name = socket, 'create_connection'
    elif operation == 'http':
        original = http.client.HTTPConnection.connect
        def call(connection):
            step(connection.timeout)
            return original(connection)
        target, name = http.client.HTTPConnection, 'connect'
    elif operation == 'connect':
        original = socket.socket.connect
        def call(connection, address):
            if threading.current_thread() is owner:
                step(connection.gettimeout())
            return original(connection, address)
        target, name = socket.socket, 'connect'
    else:
        original = socket.socket.recv_into
        def call(connection, *args, **kwargs):
            if threading.current_thread() is owner:
                step(connection.gettimeout())
            return original(connection, *args, **kwargs)
        target, name = socket.socket, 'recv_into'
    with patch.object(target, name, call):
        run_case(kind, method)
    assert exercised, 'socket slow-step model was not exercised'


def test_stuck_transport_entry_is_not_a_one_second_race():
    original = threading.Event
    created = []
    class DelayedEntry(original):
        def __init__(self):
            super().__init__()
            self.produced = original()
        def set(self):
            self.produced.set()
        def wait(self, timeout=None):
            assert self.produced.wait(10), 'transport never entered'
            if timeout is not None and timeout < .15 * 10:
                return False
            super().set()
            return super().wait(timeout)
    def event():
        if sys._getframe(1).f_code.co_name == 'test_stuck_trusted_transport_reports_cleanup_unresolved':
            created.append(None)
            if len(created) == 2:
                return DelayedEntry()
        return original()
    with patch.object(threading, 'Event', event):
        run_case(key_tests.StoreBoundaryTests, 'test_stuck_trusted_transport_reports_cleanup_unresolved')


def test_drip_cutoff_waits_for_a_delayed_body_reader():
    from controlled_deadline import ControlledDeadline
    ready = threading.Event()
    active = [False]
    original_timer = ControlledDeadline.timer
    original_expire = ControlledDeadline.expire
    original_begin = http.client.HTTPResponse.begin
    original_wait = threading.Event.wait

    def timer(clock, *args):
        active[0] = True
        return original_timer(clock, *args)
    def begin(response):
        original_begin(response)
        if active[0]:
            # Hold the client at the header/body boundary until the fixture
            # requests body-reader evidence, rather than racing its callback.
            assert ready.wait(10), 'fixture never requested body-reader evidence'
    def wait(event, timeout=None):
        if sys._getframe(1).f_code.co_name == 'drip':
            ready.set()
        return original_wait(event, timeout)
    def expire(clock):
        assert ready.is_set(), 'cutoff fired before the delayed body reader could proceed'
        return original_expire(clock)
    with patch.object(ControlledDeadline, 'timer', timer), \
            patch.object(ControlledDeadline, 'expire', expire), \
            patch.object(http.client.HTTPResponse, 'begin', begin), \
            patch.object(threading.Event, 'wait', wait):
        run_case(stream_tests.SSETransportTests, 'test_drip_bytes_cannot_extend_absolute_deadline')
