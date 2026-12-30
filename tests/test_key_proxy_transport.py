"""Controlled TLS upstream and real store-reader controls; no model calls."""
import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from hashlib import sha256
from request_assertions import REQUEST_HEADERS, request_summary
from unittest.mock import patch
from controlled_deadline import ControlledDeadline, WATCHDOG

from ritma import key_proxy, runs
from ritma.cli import main
from ritma.diagnostic_export import export_diagnostic

CANARY = 'synthetic-provider-canary-cd418672'


class TransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.cert, cls.key = root / 'cert.pem', root / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(cls.key), '-out', str(cls.cert), '-days', '1',
                        '-subj', '/CN=api.deepseek.com', '-addext', 'subjectAltName=DNS:api.deepseek.com'],
                       check=True, capture_output=True, timeout=20)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        owner = self
        self.seen = []
        self.status = 200
        self.body = b'{"answer":"hello"}'
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                owner.seen.append((self.path, self.headers['Host'], self.headers['Authorization'],
                                   self.rfile.read(int(self.headers['Content-Length'])),
                                   self.command, frozenset(name.lower() for name in self.headers)))
                self.send_response(owner.status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Location', 'https://unselected.invalid/stolen')
                self.send_header('Content-Length', str(len(owner.body)))
                self.end_headers()
                self.wfile.write(owner.body)
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, self.key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        self.worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.context = ssl.create_default_context(cafile=str(self.cert))
        self.addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', self.server.server_address)]

    def call(self):
        with patch.object(key_proxy.socket, 'getaddrinfo', return_value=self.addresses) as dns, \
                patch.object(key_proxy.ssl, 'create_default_context', return_value=self.context):
            result = key_proxy.deepseek_transport(b'{}', 'Bearer ' + CANARY, WATCHDOG)
            dns.assert_called_once_with('api.deepseek.com', 443, type=socket.SOCK_STREAM)
            return result

    def test_actual_tls_fixed_host_route_auth_and_redirect_refusal(self):
        self.assertEqual(self.call(), (200, self.body))
        self.assertEqual([request_summary(item, 'Bearer ' + CANARY) for item in self.seen],
                         [('POST', '/chat/completions', 'api.deepseek.com',
                           REQUEST_HEADERS, sha256(b'{}').hexdigest(), True)])
        self.status = 307
        self.assertEqual(self.call(), (502, b''))
        self.assertEqual(len(self.seen), 2)  # no Location follow-up

    def test_untrusted_certificate_sends_no_http_request(self):
        self.context = ssl.create_default_context()  # does not trust fixture CA
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.call()
        self.assertEqual(len(self.seen), 0)

    def test_dns_deadline_does_not_send_after_late_resolution(self):
        self.assertEqual(self.call(), (200, self.body))
        self.seen.clear()
        gate, entered = threading.Event(), threading.Event()
        clock, workers, joins = ControlledDeadline(), [], []
        real_join = threading.Thread.join
        def resolver(*args, **kwargs):
            workers.append(threading.current_thread())
            entered.set()
            if not gate.wait(WATCHDOG):
                raise OSError('resolver fixture never released')
            return self.addresses
        def expire_join(worker, timeout=None):
            self.assertTrue(entered.wait(WATCHDOG), 'resolver never entered')
            self.assertIs(worker, workers[0])
            joins.append(timeout)
            clock.value = timeout  # DNS budget expires while the resolver is held.
        try:
            with patch.object(key_proxy.socket, 'getaddrinfo', side_effect=resolver), \
                    patch.object(key_proxy, 'time', clock), \
                    patch.object(threading.Thread, 'join', expire_join):
                with self.assertRaises(OSError):
                    key_proxy.deepseek_transport(b'{}', 'Bearer ' + CANARY, .05)
            self.assertEqual(joins, [.05])
            self.assertTrue(workers[0].is_alive(), 'resolver was not actually held')
        finally:
            gate.set()
            for worker in workers:
                real_join(worker, WATCHDOG)
                self.assertFalse(worker.is_alive(), 'late resolver never finished')
        # Assert after late resolution completes, not before a lingering worker exits.
        self.assertEqual(len(self.seen), 0)


class StoreBoundaryTests(unittest.TestCase):
    def test_real_proxy_results_persist_without_key_or_token_and_unknown_run_refuses(self):
        import http.client
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            response = [b'{"answer":"ordinary text"}']
            proxy = key_proxy.KeyProxy(CANARY, lambda *args: (200, response[0])).start()
            token = proxy.token
            try:
                for echo in (False, True):
                    if echo:
                        response[0] = json.dumps({'answer': CANARY}).encode()
                    connection = http.client.HTTPConnection(*proxy.address, timeout=2)
                    connection.request('POST', '/chat/completions', b'{}',
                                       {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
                    reply = connection.getresponse()
                    data = reply.read().decode()
                    connection.close()
                    if echo:
                        self.assertEqual(reply.status, 502)
                        run_id = runs.refuse(home, {'name': 'synthetic'}, field='launcher.proxy',
                                             reason=json.loads(data)['error'])
                        expected = 'refused'
                    else:
                        self.assertEqual(reply.status, 200)
                        run_id = runs.start(home, {'name': 'synthetic'}, argv=[], env_names=[])
                        session = [{'type': 'session', 'version': 4},
                                   {'type': 'turn/start', 'data': {'turn': 1}},
                                   {'type': 'assistant/message', 'data': {'text': data}},
                                   {'type': 'turn/end', 'data': {'turn': 1, 'reason': {'kind': 'completed'}}}]
                        runs.finish(home, run_id, exit_code=0, session=[json.dumps(e) for e in session], denials=[])
                        expected = 'succeeded'
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(main(['runs', '--home', folder, 'show', run_id, '--json']), 0)
                    record = json.loads(out.getvalue())
                    self.assertEqual(record['status'], expected)
                    self.assertNotIn(CANARY, out.getvalue())
                    self.assertNotIn(token, out.getvalue())
                self.assertTrue(proxy.stop())
                self.assertEqual(export_diagnostic(json.dumps({'status': 'refused', 'reason': 'upstream_refused',
                                                              'messages': proxy.events}).encode(), home / 'kept.json',
                                                   secret_values=(CANARY, token), proxy_token_revoked=True), [])
                for file in home.rglob('*'):
                    if file.is_file():
                        self.assertNotIn(CANARY.encode(), file.read_bytes())
                        self.assertNotIn(token.encode(), file.read_bytes())
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(['runs', '--home', folder, 'show', 'missing', '--json']), 1)
            finally:
                proxy.stop()

    def test_slow_client_is_closed_and_proxy_remains_usable(self):
        with patch.object(key_proxy, 'REQUEST_SECONDS', .15):
            proxy = key_proxy.KeyProxy(CANARY, lambda *args: (200, b'{}')).start()
            try:
                with socket.create_connection(proxy.address, timeout=WATCHDOG) as client:
                    client.sendall(b'POST /chat/completions HTTP/1.1\r\n')
                    self.assertEqual(client.recv(100), b'')
                self.assertTrue(proxy.stop())
            finally:
                proxy.stop()

    def test_stuck_trusted_transport_reports_cleanup_unresolved(self):
        import http.client
        gate, entered = threading.Event(), threading.Event()
        def stuck(*args):
            entered.set()
            gate.wait(WATCHDOG)
            return 200, b'{}'
        clock = ControlledDeadline()
        with patch.object(key_proxy, 'REQUEST_SECONDS', .1), \
                patch.object(key_proxy, 'time', clock), \
                patch.object(threading, 'Timer', clock.timer):
            proxy = key_proxy.KeyProxy(CANARY, stuck).start()
            client = http.client.HTTPConnection(*proxy.address, timeout=WATCHDOG)
            try:
                client.request('POST', '/chat/completions', b'{}',
                               {'Authorization': 'Bearer ' + proxy.token, 'Content-Type': 'application/json'})
                self.assertTrue(entered.wait(WATCHDOG))
                self.assertFalse(proxy.stop())
                self.assertIn('cleanup_unresolved', proxy.events)
                gate.set()
                with patch.object(key_proxy, 'REQUEST_SECONDS', WATCHDOG):
                    self.assertTrue(proxy.stop())
            finally:
                gate.set()
                client.close()
                with patch.object(key_proxy, 'REQUEST_SECONDS', WATCHDOG):
                    proxy.stop()
