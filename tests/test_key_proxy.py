"""Real loopback requests; synthetic credentials, no provider/model calls."""
import http.client
import importlib
import json
import socket
import unittest

KEY = 'synthetic-provider-canary-39ad7820'


class KeyProxyTests(unittest.TestCase):
    def setUp(self):
        self.mod = importlib.import_module('ritma.key_proxy')
        self.calls = []
        self.response = (200, b'{"answer":"ordinary text"}')

        def upstream(body, authorization, timeout):
            self.calls.append((body, authorization, timeout))
            return self.response

        self.proxy = self.mod.KeyProxy(KEY, upstream)
        self.proxy.start()
        self.addCleanup(self.proxy.stop)

    def request(self, path='/chat/completions', method='POST', headers=None, body=b'{}'):
        conn = http.client.HTTPConnection(*self.proxy.address, timeout=3)
        hdr = {'Authorization': 'Bearer ' + self.proxy.token,
               'Content-Type': 'application/json'}
        hdr.update(headers or {})
        conn.request(method, path, body, hdr)
        reply = conn.getresponse()
        result = reply.status, reply.read(), dict(reply.getheaders())
        conn.close()
        return result

    def test_positive_injection_and_no_header_forwarding(self):
        status, data, headers = self.request(headers={'X-Provider-Key': 'child-value'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {'answer': 'ordinary text'})
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0][1] == 'Bearer ' + KEY, 'provider Authorization mismatch')
        self.assertNotIn(KEY, repr((data, headers, self.proxy.events)))

    def test_bad_targets_and_methods_make_zero_upstream_calls(self):
        for path, method, headers in [
            ('https://evil.invalid/chat/completions', 'POST', {}),
            ('//evil.invalid/chat/completions', 'POST', {}),
            ('/chat/completions?url=https://evil.invalid', 'POST', {}),
            ('/chat/completions', 'CONNECT', {}),
            ('/chat/completions', 'GET', {}),
            ('/chat/completions', 'POST', {'Host': 'evil.invalid'}),
            ('/chat/completions', 'POST', {'Authorization': 'Bearer child-key'}),
            ('/chat/completions', 'POST', {'Transfer-Encoding': 'chunked'}),
            ('/chat/completions', 'POST', {'Content-Encoding': 'gzip'}),
        ]:
            with self.subTest(path=path, method=method, headers=headers):
                self.assertGreaterEqual(self.request(path, method, headers)[0], 400)
        self.assertEqual(len(self.calls), 0)
        self.assertTrue(self.proxy.events)

    def test_raw_target_spelling_refuses_normalized_slashes(self):
        # Canonical control proves the authenticated request can forward.
        self.assertEqual(self.request()[0], 200)
        self.calls.clear()
        host, port = self.proxy.address
        for target in ('//chat/completions', '///chat/completions'):
            with self.subTest(target=target):
                with socket.create_connection((host, port), timeout=3) as sock:
                    payload = (f'POST {target} HTTP/1.1\r\nHost: {host}:{port}\r\n'
                               f'Authorization: Bearer {self.proxy.token}\r\n'
                               'Content-Type: application/json\r\nContent-Length: 2\r\n'
                               '\r\n{}').encode()
                    sock.sendall(payload)
                    reply = http.client.HTTPResponse(sock)
                    reply.begin()
                    self.assertEqual(reply.status, 400)
                    self.assertEqual(json.loads(reply.read()), {'error': 'invalid_request'})
                    self.assertEqual(self.proxy.events[-1], 'invalid_request')
        self.assertEqual(len(self.calls), 0)

    def test_redirects_and_errors_are_fixed_and_do_not_echo(self):
        for status in [301, 302, 307, 308, 400, 500]:
            self.response = (status, KEY.encode())
            code, data, headers = self.request()
            self.assertEqual(code, 502)
            self.assertNotIn(KEY, repr((data, headers, self.proxy.events)))
        self.assertEqual(len(self.calls), 6)

    def test_echo_and_split_fragments_refuse_before_any_response_bytes(self):
        for value in [KEY, KEY[:12], self.proxy.token,
                      [KEY[:5], KEY[5:]], {'x': KEY},
                      {'x': KEY[:5], 'y': KEY[5:]}]:
            with self.subTest(kind=type(value).__name__):
                self.response = (200, json.dumps(value).encode())
                status, data, headers = self.request()
                self.assertEqual(status, 502)
                self.assertNotIn(KEY[:12], repr((data, headers, self.proxy.events)))
                self.assertNotIn(self.proxy.token, repr((data, headers, self.proxy.events)))

    def test_body_response_and_request_count_limits(self):
        self.assertEqual(self.request(body=b'x' * (self.mod.MAX_BODY + 1))[0], 413)
        self.assertEqual(self.request(body=b'not json')[0], 400)
        self.assertEqual(self.request(body=b'{"stream":"true"}')[0], 400)
        self.assertEqual(len(self.calls), 0)
        self.response = (200, b'x' * (self.mod.MAX_BODY + 1))
        self.assertEqual(self.request()[0], 502)
        self.proxy.stop()
        self.proxy = self.mod.KeyProxy(KEY, lambda *a: (200, b'{}'), max_requests=1)
        self.proxy.start()
        self.assertEqual(self.request()[0], 200)
        self.assertEqual(self.request()[0], 429)

    def test_stop_revokes_listener_and_cannot_restart(self):
        address = self.proxy.address
        self.proxy.stop()
        with self.assertRaises(OSError):
            socket.create_connection(address, timeout=.2)
        with self.assertRaises(ValueError):
            self.proxy.start()

    def test_transport_exception_is_sanitized(self):
        self.proxy.stop()
        def broken(*args):
            raise RuntimeError(KEY)
        self.proxy = self.mod.KeyProxy(KEY, broken)
        self.proxy.start()
        status, data, headers = self.request()
        self.assertEqual(status, 502)
        self.assertNotIn(KEY, repr((data, headers, self.proxy.events)))

    def test_raw_duplicate_auth_and_length_refuse(self):
        host, port = self.proxy.address
        for extra in ['Authorization: Bearer wrong', 'Content-Length: 0']:
            with socket.create_connection((host, port), timeout=3) as sock:
                payload = (f'POST /chat/completions HTTP/1.1\r\nHost: {host}:{port}\r\n'
                           f'Authorization: Bearer {self.proxy.token}\r\n'
                           'Content-Type: application/json\r\nContent-Length: 2\r\n'
                           f'{extra}\r\n\r\n{{}}').encode()
                sock.sendall(payload)
                self.assertIn(b'400', sock.recv(1024).split(b'\r\n')[0])
        self.assertEqual(len(self.calls), 0)

    def test_missing_key_is_refused_without_environment_fallback(self):
        for value in ['', None, 'bad\r\nheader']:
            with self.assertRaisesRegex(ValueError, 'model.credential'):
                self.mod.KeyProxy(value, lambda *a: None)
