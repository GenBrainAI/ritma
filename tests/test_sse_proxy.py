"""The key proxy with streamed (SSE) answers over real local sockets; synthetic inputs only."""
import http.client
import json
import socket
import socketserver
import select
from types import SimpleNamespace
import struct
import time
from http.server import HTTPServer
import threading
import unittest
from hashlib import sha256
from unittest.mock import patch
from controlled_deadline import ControlledDeadline, WATCHDOG

KEY = 'synthetic-provider-ABCDE-FGHIJ-KLMNO'
ORDINARY = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n'


class SSEProxyTests(unittest.TestCase):
    def setUp(self):
        from ritma import key_proxy
        self.module = key_proxy
        self.calls = []
        self.body = ORDINARY
        def transport(*args):
            self.calls.append(args)
            return 200, self.body
        self.proxy = key_proxy.KeyProxy(KEY, transport, max_requests=3).start()
        self.token = self.proxy.token
        self.forwarded = threading.Event()
        record = self.proxy._event
        def observed(reason):
            record(reason)
            if reason == 'forwarded':
                self.forwarded.set()
        self.proxy._event = observed
        self.addCleanup(self.proxy.stop)

    def call(self, token=None, stream=True):
        self.forwarded.clear()
        connection = http.client.HTTPConnection(*self.proxy.address, timeout=2)
        try:
            connection.request('POST', '/chat/completions', json.dumps({'stream': stream}),
                               {'Authorization': 'Bearer ' + (self.token if token is None else token),
                                'Content-Type': 'application/json'})
            response = connection.getresponse()
            body = response.read()
            if response.status == 200:
                # Completion evidence, with a watchdog only for a missing event.
                self.assertTrue(self.forwarded.wait(10), 'forwarded was never recorded')
            return response.status, dict(response.getheaders()), body
        finally:
            connection.close()

    def test_ordinary_stream_fixed_headers_and_single_provider_call(self):
        status, headers, body = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(body, ORDINARY)
        self.assertEqual(headers['Content-Type'], 'text/event-stream')
        self.assertEqual(headers['Content-Length'], str(len(body)))
        self.assertEqual(headers['Connection'], 'close')
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0][1] == 'Bearer ' + KEY, 'provider Authorization mismatch')
        self.assertEqual(sha256(self.calls[0][0]).hexdigest(),
                         sha256(json.dumps({'stream': True}).encode()).hexdigest())
        self.assertGreater(self.calls[0][2], 0)

    def test_wrong_bearer_never_calls_provider(self):
        self.assertEqual(self.call(token='wrong')[0], 403)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.call()[0], 200)  # prove route can reach provider
        self.assertEqual(len(self.calls), 1)

    def test_split_credentials_refuse_whole_response(self):
        self.assertEqual(self.call()[0], 200)
        for secret in (KEY, self.token):
            with self.subTest(credential='provider' if secret == KEY else 'run'):
                self.body = b''.join(b'data: ' + json.dumps({'choices': [{'delta': {
                    'content': secret[i:i + 5]}}]}).encode() + b'\n\n'
                    for i in range(0, len(secret), 5)) + b'data: [DONE]\n\n'
                # Each refusal consumes one attempted provider request.
                status, headers, body = self.call()
                self.assertEqual(status, 502)
                self.assertEqual(json.loads(body), {'error': 'upstream_refused'})
                self.assertNotIn(b'data:', body)
        self.assertEqual(len(self.calls), 3)
        self.assertNotIn(KEY, repr(self.proxy.events))
        self.assertNotIn(self.token, repr(self.proxy.events))

    def test_missing_done_refuses_and_attempt_counts(self):
        self.body = ORDINARY.split(b'data: [DONE]')[0]
        self.assertEqual(self.call()[0], 502)
        self.body = ORDINARY
        self.assertEqual(self.call()[0], 200)
        self.assertEqual(self.call()[0], 200)
        self.assertEqual(self.call()[0], 429)
        self.assertEqual(len(self.calls), 3)

    def test_non_boolean_stream_is_refused_without_provider(self):
        for value in (1, 'true', None, [], {}):
            self.assertEqual(self.call(stream=value)[0], 400)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.call()[0], 200)

    def test_no_response_prefix_before_complete_upstream(self):
        gate, entered, complete = threading.Event(), threading.Event(), threading.Event()
        early_writes = []
        clock = ControlledDeadline()
        def delayed(*args):
            entered.set()
            # No timeout can substitute for release; the controller's finally
            # releases this gate even when its own watchdog fails.
            gate.wait()
            complete.set()
            return 200, ORDINARY
        original_write = socketserver._SocketWriter.write
        def write(writer, data):
            # Observe every server write, not a quiet interval on the client.
            # This catches a prefix however late the writer is scheduled.
            if not complete.is_set():
                early_writes.append(True)
            return original_write(writer, data)
        self.proxy._transport = delayed
        client = socket.create_connection(self.proxy.address, timeout=WATCHDOG)
        self.addCleanup(client.close)
        try:
            with patch.object(self.module, 'time', clock), \
                    patch.object(threading, 'Timer', clock.timer), \
                    patch.object(socketserver._SocketWriter, 'write', write):
                self._stream_request(client)
                self.assertTrue(entered.wait(WATCHDOG), 'upstream never entered')
                gate.set()
                reply = http.client.HTTPResponse(client)
                reply.begin()
                self.assertEqual(reply.status, 200)
                self.assertEqual(reply.read(), ORDINARY)
                self.assertTrue(self.forwarded.wait(WATCHDOG), 'response never completed')
                self.assertEqual(early_writes, [], 'response prefix preceded upstream completion')
        finally:
            gate.set()

    def test_stop_during_upstream_marks_unresolved_until_worker_exits(self):
        gate, entered = threading.Event(), threading.Event()
        joins = []
        clock = ControlledDeadline()
        def stuck(*args):
            entered.set()
            # No timeout can substitute for release; the controller's finally
            # releases this gate even when its own watchdog fails.
            gate.wait()
            return 200, ORDINARY
        self.proxy._transport = stuck
        connection = http.client.HTTPConnection(*self.proxy.address, timeout=WATCHDOG)
        original_join = threading.Thread.join
        def budget_expired(thread, timeout=None):
            if getattr(thread, '_target', None) == self.proxy._server.shutdown:
                # Model expiry of the stop budget while upstream is still held.
                # The worker cannot exit until this test releases its gate.
                joins.append(timeout)
                return
            return original_join(thread, timeout)
        try:
            with patch.object(self.module, 'time', clock), \
                    patch.object(threading, 'Timer', clock.timer):
                connection.request('POST', '/chat/completions', '{"stream":true}',
                                   {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
                self.assertTrue(entered.wait(WATCHDOG), 'upstream never entered')
                with patch.object(threading.Thread, 'join', budget_expired):
                    self.assertFalse(self.proxy.stop())
                self.assertEqual(joins, [self.module.REQUEST_SECONDS + .2])
                self.assertIn('cleanup_unresolved', self.proxy.events)
                self.assertNotIn('forwarded', self.proxy.events)
                gate.set()
                with patch.object(self.module, 'REQUEST_SECONDS', WATCHDOG):
                    self.assertTrue(self.proxy.stop())
                self.assertEqual(self.proxy.token, '')
        finally:
            gate.set()
            connection.close()

    def test_late_upstream_result_never_forwards(self):
        self.assertEqual(self.call()[0], 200)
        self.proxy.events.clear()
        clock, entered = [0.0], threading.Event()
        class Deadline:
            def __init__(self, seconds, callback):
                pass
            def start(self):
                pass
            def cancel(self):
                pass
        def late(*args):
            entered.set()
            clock[0] = .05 * 10
            return 200, ORDINARY
        self.proxy._transport = late
        # Advance only after reaching upstream. The callback is held so that
        # the product's post-upstream deadline check must reject the result.
        # A real timer racing the handler can close the socket OR yield a 502;
        # neither outcome promises which thread the host schedules first.
        with patch.object(self.module, 'REQUEST_SECONDS', .05), \
                patch.object(self.module, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
                patch.object(threading, 'Timer', Deadline):
            self.assertEqual(self.call()[0], 502)
        self.assertTrue(entered.is_set(), 'upstream was never reached')
        self.assertTrue(self.proxy.stop())
        self.assertNotIn('forwarded', self.proxy.events)

    def _failed_downstream_write(self, partial):
        # Positive route first: a refusal-only proxy cannot satisfy this control.
        self.assertEqual(self.call()[0], 200)
        self.proxy.events.clear()
        original = socketserver._SocketWriter.write
        failed = threading.Event()
        def write(writer, data):
            if data.startswith(b'data:'):
                if partial:
                    original(writer, data[:7])
                failed.set()
                raise BrokenPipeError('synthetic write fault ' + KEY + self.token)
            return original(writer, data)
        with patch.object(socketserver._SocketWriter, 'write', write):
            with self.assertRaises((OSError, http.client.HTTPException)):
                self.call()
            self.assertTrue(failed.wait(10))
            self.assertTrue(self.proxy.stop())
        self.assertEqual(len(self.calls), 2)  # never retry a partially sent response
        self.assertIn('request_failed', self.proxy.events)
        self.assertNotIn('forwarded', self.proxy.events)
        self.assertNotIn(KEY, repr(self.proxy.events))
        self.assertNotIn(self.token, repr(self.proxy.events))
        self.assertEqual(self.proxy.token, '')

    def test_body_write_failure_is_not_forwarded(self):
        self._failed_downstream_write(partial=False)

    def test_partial_body_write_failure_is_not_forwarded(self):
        self._failed_downstream_write(partial=True)

    def test_disconnect_mid_request_never_calls_provider(self):
        self.assertEqual(self.call()[0], 200)
        client = socket.create_connection(self.proxy.address, timeout=WATCHDOG)
        request = ('POST /chat/completions HTTP/1.1\r\nHost: %s:%s\r\n'
                   'Authorization: Bearer %s\r\nContent-Type: application/json\r\n'
                   'Content-Length: 15\r\n\r\n' % (*self.proxy.address, self.token))
        try:
            client.sendall(request.encode() + b'{"stream":')
            client.shutdown(socket.SHUT_WR)
            response = http.client.HTTPResponse(client)
            response.begin()
            self.assertEqual(response.status, 400)
            self.assertEqual(json.loads(response.read()), {'error': 'invalid_body'})
        finally:
            client.close()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.call()[0], 200)
        self.assertEqual(len(self.calls), 2)

    def _stream_request(self, client):
        body = b'{"stream":true}'
        request = ('POST /chat/completions HTTP/1.1\r\nHost: %s:%s\r\n'
                   'Authorization: Bearer %s\r\nContent-Type: application/json\r\n'
                   'Content-Length: %s\r\n\r\n' % (*self.proxy.address, self.token, len(body)))
        client.sendall(request.encode() + body)

    def test_slow_reader_write_exits_at_request_deadline(self):
        self.assertEqual(self.call()[0], 200)
        self.proxy.events.clear()
        # Four individually valid events, below both event and stream limits.
        self.body = (b'data: {"text":"' + b'x' * 60000 + b'"}\n\n') * 4 + b'data: [DONE]\n\n'
        entered, exited = threading.Event(), threading.Event()
        # Drive the request clock only after validation and real backpressure.
        # A loaded host can spend more than .3 wall seconds validating this body.
        clock, timers, writers = [0.0], [], []
        class Deadline:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.started = seconds, callback, False
                self.cancelled = False
                timers.append(self)
            def start(self):
                self.started = True
            def cancel(self):
                self.cancelled = True
        original_write = socketserver._SocketWriter.write
        original_accept = HTTPServer.get_request
        def accept(server):
            connection, address = original_accept(server)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            return connection, address
        def write(writer, data):
            if not data.startswith(b'data:'):
                return original_write(writer, data)
            # Disable the idle-write fallback: the absolute-deadline callback
            # must release this write. Cleanup still closes the client on failure.
            writer._sock.settimeout(None)
            writers.append(writer._sock)
            entered.set()
            try:
                return original_write(writer, data)
            finally:
                exited.set()
        client = socket.socket()
        self.addCleanup(client.close)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        client.settimeout(WATCHDOG)
        with patch.object(HTTPServer, 'get_request', accept), \
                patch.object(socketserver._SocketWriter, 'write', write), \
                patch.object(self.module, 'REQUEST_SECONDS', .3), \
                patch.object(self.module, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
                patch.object(threading, 'Timer', Deadline):
            client.connect(self.proxy.address)
            self._stream_request(client)
            # Watchdogs bound a broken fixture; they do not assert host speed.
            self.assertTrue(entered.wait(10), 'SSE body write never began')
            watchdog = time.monotonic() + 10
            while select.select([], [writers[0]], [], 0)[1]:
                if exited.wait(.001) or time.monotonic() >= watchdog:
                    self.fail('fixture did not produce backpressure')
            self.assertFalse(exited.is_set(), 'fixture did not produce backpressure')
            self.assertEqual(len(timers), 1)
            self.assertTrue(timers[0].started, 'absolute deadline was not armed')
            self.assertEqual(timers[0].seconds, .3)
            self.assertFalse(timers[0].cancelled, 'absolute deadline was cancelled early')
            clock[0] = timers[0].seconds
            timers[0].callback()
            self.assertTrue(exited.wait(10), 'write survived absolute deadline')
        # Cleanup must not be what unblocks the write.
        self.assertTrue(self.proxy.stop())
        self.assertEqual(len(self.calls), 2)
        self.assertIn('request_failed', self.proxy.events)
        self.assertNotIn('forwarded', self.proxy.events)
        self.assertNotIn(KEY, repr(self.proxy.events))
        self.assertNotIn(self.token, repr(self.proxy.events))
        self.assertEqual(self.proxy.token, '')

    def test_disconnect_while_upstream_in_flight_never_records_forwarded(self):
        self.assertEqual(self.call()[0], 200)
        self.proxy.events.clear()
        entered, release, failed = threading.Event(), threading.Event(), threading.Event()
        clock = ControlledDeadline()
        def delayed(*args):
            self.calls.append(args)
            entered.set()
            # The controller always releases in finally, including failures.
            release.wait()
            return 200, ORDINARY
        self.proxy._transport = delayed
        original_event = self.proxy._event
        def event(reason):
            original_event(reason)
            if reason == 'request_failed':
                failed.set()
        client = socket.create_connection(self.proxy.address, timeout=WATCHDOG)
        try:
            with patch.object(self.proxy, '_event', event), \
                    patch.object(self.module, 'time', clock), \
                    patch.object(threading, 'Timer', clock.timer):
                self._stream_request(client)
                self.assertTrue(entered.wait(10))
                # Abort with RST, not a write half-close which allows a response.
                client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                client.close()
                release.set()
                self.assertTrue(failed.wait(WATCHDOG), 'disconnect has no fixed failure record')
                self.assertTrue(self.proxy.stop())
        finally:
            release.set()
            client.close()
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn('forwarded', self.proxy.events)
        self.assertNotIn(KEY, repr(self.proxy.events))
        self.assertNotIn(self.token, repr(self.proxy.events))
        self.assertEqual(self.proxy.token, '')
