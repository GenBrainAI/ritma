"""Streamed answers over a controlled local TLS connection; never contacts a provider."""
import json
import http.client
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
from http.server import BaseHTTPRequestHandler, HTTPServer

BODY = b'data: {"text":"ordinary"}\n\ndata: [DONE]\n\n'


class SSETransportTests(unittest.TestCase):
    def setUp(self):
        from ritma import key_proxy
        self.module = key_proxy
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cert, key = Path(tmp.name, 'cert.pem'), Path(tmp.name, 'key.pem')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(key), '-out', str(cert), '-days', '1',
                        '-subj', '/CN=api.deepseek.com', '-addext',
                        'subjectAltName=DNS:api.deepseek.com'], check=True,
                       capture_output=True, timeout=20)
        self.seen = []
        self.status = 200
        self.mime = 'text/event-stream'
        self.encoding = 'identity'
        self.extra = []
        self.after_byte = None
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                owner.seen.append((self.path, self.headers['Host'], self.headers['Accept'],
                                   self.rfile.read(int(self.headers['Content-Length'])),
                                   self.command, frozenset(name.lower() for name in self.headers)))
                self.send_response(owner.status)
                self.send_header('Content-Type', owner.mime)
                self.send_header('Content-Encoding', owner.encoding)
                self.send_header('Content-Length', str(len(BODY)))
                self.send_header('Location', 'https://unselected.invalid/')
                for name, value in owner.extra:
                    self.send_header(name, value)
                self.end_headers()
                try:
                    for byte in BODY:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        if owner.after_byte is not None:
                            owner.after_byte()
                except OSError:
                    pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.context = ssl.create_default_context(cafile=str(cert))
        self.addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', server.server_address)]

    def call(self, timeout=WATCHDOG):
        with patch.object(self.module.socket, 'getaddrinfo', return_value=self.addresses) as dns, \
                patch.object(self.module.ssl, 'create_default_context', return_value=self.context):
            result = self.module.deepseek_transport(b'{"stream":true}', 'Bearer synthetic-provider', timeout)
            dns.assert_called_once_with('api.deepseek.com', 443, type=socket.SOCK_STREAM)
            return result

    def test_fragmented_tls_stream_uses_fixed_origin_and_accept(self):
        self.assertEqual(self.call(), (200, BODY))
        self.assertEqual([request_summary(item, 'text/event-stream') for item in self.seen],
                         [('POST', '/chat/completions', 'api.deepseek.com',
                           REQUEST_HEADERS, sha256(b'{"stream":true}').hexdigest(), True)])

    def test_status_mime_encoding_and_redirect_refusal(self):
        self.assertEqual(self.call(), (200, BODY))
        for attribute, value in [('status', 307), ('mime', 'application/json'), ('encoding', 'gzip')]:
            old = getattr(self, attribute)
            setattr(self, attribute, value)
            self.assertEqual(self.call(), (502, b''))
            setattr(self, attribute, old)
        self.assertEqual(len(self.seen), 4)  # redirect must not add another request

    def test_ambiguous_framing_refuses(self):
        self.assertEqual(self.call(), (200, BODY))
        for headers in [[('Content-Length', str(len(BODY)))], [('Transfer-Encoding', 'chunked')]]:
            self.extra = headers
            self.assertEqual(self.call(), (502, b''))

    def test_drip_bytes_cannot_extend_absolute_deadline(self):
        self.assertEqual(self.call(), (200, BODY))
        clock = ControlledDeadline()
        release, stalled, reading = threading.Event(), threading.Event(), threading.Event()
        progress, errors = [], []
        def drip():
            progress.append(None)
            if len(progress) == 3:
                try:
                    self.assertTrue(reading.wait(WATCHDOG), 'body reader never entered')
                    clock.expire()  # Real TLS progress and body-read entry precede expiry.
                    if not release.wait(WATCHDOG):
                        stalled.set()
                except Exception as error:
                    errors.append(error)
        self.after_byte = drip
        original_body_read = http.client.HTTPResponse.read
        def read_body(response, *args, **kwargs):
            reading.set()
            return original_body_read(response, *args, **kwargs)
        original_read = ssl.SSLSocket.read
        def read(connection, *args, **kwargs):
            try:
                return original_read(connection, *args, **kwargs)
            except socket.timeout as error:
                raise AssertionError('socket watchdog fired instead of controlled deadline') from error
        try:
            with patch.object(self.module, 'time', clock), \
                    patch.object(threading, 'Timer', clock.timer), \
                    patch.object(http.client.HTTPResponse, 'read', read_body), \
                    patch.object(ssl.SSLSocket, 'read', read):
                with self.assertRaises(OSError):
                    self.call()
            self.assertEqual(len(progress), 3, 'read must end while the fixture still holds the body')
            self.assertTrue(reading.is_set(), 'body reader was not observed')
            self.assertFalse(stalled.is_set(), 'fixture watchdog released the body')
            self.assertEqual(errors, [])
            self.assertEqual(len(clock.timers), 1)
            self.assertEqual(clock.value, clock.timers[0].seconds)
            self.assertEqual(len(self.seen), 2)
        finally:
            release.set()

    def test_untrusted_certificate_sends_no_request(self):
        self.context = ssl.create_default_context()
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.call()
        self.assertEqual(len(self.seen), 0)
