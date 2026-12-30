"""Bounded loopback JSON/SSE proxy mechanism; not wired to a launcher.

The trusted caller supplies a resolved key only AFTER sandbox readiness, and a
trusted transport (never a manifest callback). No environment/file fallback.
JSON and SSE are buffered in full before release. SSE uses the buffering
credential guard; adapter/launcher integration remains separate. This is not an OS jail.
"""
from __future__ import annotations

import hmac
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import socket
import ssl
import threading
import time

from .sse_guard import SSEGuard

MAX_BODY = 256 * 1024
REQUEST_SECONDS = 5
MAX_REQUESTS = 50


def _json(data):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError('duplicate')
            out[key] = value
        return out
    def constant(value):
        raise ValueError('constant')
    return json.loads(data.decode('utf-8'), object_pairs_hook=pairs, parse_constant=constant)


def _contains_secret(data, values):
    """Check decoded JSON and concatenated strings, including literal fragments.

    Not universal DLP: arbitrary encodings/encryption are not detectable. The
    entire response refuses on a match; no streamed prefix can leak first.
    """
    parsed = _json(data)
    strings = []
    def walk(value):
        if isinstance(value, str):
            strings.append(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                strings.append(key)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(parsed)
    texts = (data.decode('utf-8'), ''.join(strings))
    fragments = {value[i:i + 8] for value in values for i in range(len(value) - 7)}
    return any(any(text[i:i + 8] in fragments for i in range(len(text) - 7))
               or any(value in text for value in values) for text in texts)


def deepseek_transport(body: bytes, authorization: str, timeout: float):
    """Package-selected origin/route, verified TLS, no redirect/proxy-env support.

    This helper is not called by the CLI. Tests use a controlled transport; no
    real provider calls are necessary to exercise the loopback boundary.
    """
    stream = _json(body).get('stream', False) is True
    mime = 'text/event-stream' if stream else 'application/json'
    deadline = time.monotonic() + timeout
    addresses = []
    def resolve():
        try:
            addresses.extend(socket.getaddrinfo('api.deepseek.com', 443, type=socket.SOCK_STREAM))
        except OSError:
            pass
    # Resolver never receives a credential. One daemon per attempted request,
    # bounded by the per-run request cap; a timed-out lookup cannot later send.
    resolver = threading.Thread(target=resolve, daemon=True)
    resolver.start()
    resolver.join(max(0, deadline - time.monotonic()))
    if resolver.is_alive() or not addresses:
        raise OSError('upstream unavailable')
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection('api.deepseek.com', 443, timeout=timeout, context=context)
    family, kind, proto, _, address = addresses[0]
    raw = socket.socket(family, kind, proto)
    active = [raw]
    def cancel():
        try:
            active[0].shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    timer = threading.Timer(max(0, deadline - time.monotonic()), cancel)
    timer.daemon = True
    timer.start()
    try:
        raw.settimeout(max(.001, deadline - time.monotonic()))
        raw.connect(address)
        secure = context.wrap_socket(raw, server_hostname='api.deepseek.com', do_handshake_on_connect=False)
        active[0] = secure
        secure.settimeout(max(.001, deadline - time.monotonic()))
        secure.do_handshake()
        if time.monotonic() >= deadline:
            raise OSError('upstream unavailable')
        connection.sock = secure
        connection.request('POST', '/chat/completions', body,
                           {'Authorization': authorization, 'Content-Type': 'application/json',
                            'Accept': mime, 'Accept-Encoding': 'identity'})
        response = connection.getresponse()
        if (response.status != 200 or response.getheader('Content-Encoding') not in (None, 'identity')
                or response.getheader('Content-Type', '').split(';')[0].strip() != mime
                or len(response.headers.get_all('Content-Type', [])) != 1
                or len(response.headers.get_all('Content-Encoding', [])) > 1
                or len(response.headers.get_all('Content-Length', [])) > 1
                or (response.getheader('Transfer-Encoding') is not None
                    and response.getheader('Content-Length') is not None)):
            return 502, b''
        result = response.read(MAX_BODY + 1)
        if time.monotonic() >= deadline:
            raise OSError('upstream unavailable')
        length = response.getheader('Content-Length')
        if length is not None and (not length.isascii() or not length.isdigit()
                                   or len(length) > 10 or int(length) != len(result)):
            return 502, b''
        return 200, result
    finally:
        timer.cancel()
        connection.close()
        active[0].close()
        raw.close()


class KeyProxy:
    """One IPv4 loopback listener, per-run bearer, closed route and fixed errors.

    `transport` is trusted launcher code. It receives only body, injected auth,
    and a timeout, never a child destination/header. It must honor cancellation
    and time bounds; stop() returns False if its worker fails to stop, requiring
    an unresolved-operation record and prohibiting run success/tree recycling.
    `events` contains only bounded fixed reason codes, suitable for a recorder.
    No raw request, response, token or exception is logged or persisted here.
    """
    def __init__(self, provider_key: str, transport, *, max_requests: int = MAX_REQUESTS):
        if (not isinstance(provider_key, str) or not 8 <= len(provider_key) <= 4096
                or any(ord(c) < 33 or ord(c) > 126 for c in provider_key)):
            raise ValueError('model.credential: valid resolved reference required')
        if not callable(transport):
            raise ValueError('launcher.proxy: trusted transport required')
        if type(max_requests) is not int or not 1 <= max_requests <= MAX_REQUESTS:
            raise ValueError('launcher.proxy: invalid request bound')
        self._key = provider_key
        self._transport = transport
        self._max_requests = max_requests
        self._count = 0
        self._token = secrets.token_urlsafe(32)
        self.events = []
        self._closed = False
        self._thread = None
        self._active = None
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.0'
            def log_message(self, *args):
                pass
            def version_string(self):
                return 'Ritma'
            def send_error(self, code, message=None, explain=None):
                self.reply(400, 'invalid_request')
            def reply(self, status, reason, body=None, mime='application/json'):
                if reason != 'forwarded':
                    owner._event(reason)
                body = body if body is not None else json.dumps({'error': reason}).encode()
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)
                if reason == 'forwarded':
                    owner._event(reason)
            def handle(self):
                with owner._lock:
                    if owner._closed:
                        return
                    owner._active = self.connection
                self.connection.settimeout(REQUEST_SECONDS)
                self.deadline = time.monotonic() + REQUEST_SECONDS
                def cancel():
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                timer = threading.Timer(REQUEST_SECONDS, cancel)
                timer.daemon = True
                timer.start()
                try:
                    super().handle()
                except (OSError, ValueError, RecursionError):
                    owner._event('request_failed')
                finally:
                    timer.cancel()
                    with owner._lock:
                        owner._active = None
            def do_POST(self):
                # Reject ambiguous framing/auth before reading or forwarding.
                for field in ('Host', 'Authorization', 'Content-Length', 'Content-Type'):
                    if len(self.headers.get_all(field, [])) != 1:
                        return self.reply(400, 'invalid_request')
                host = '%s:%s' % owner.address
                # The HTTP parser normalizes leading // in self.path. Check the
                # original target too, before credentials or upstream forwarding.
                raw_target = self.requestline.split()[1]
                if (raw_target != '/chat/completions'
                        or self.path != '/chat/completions' or self.headers['Host'] != host
                        or self.headers.get('Transfer-Encoding') is not None
                        or self.headers.get('Content-Encoding') is not None
                        or self.headers['Content-Type'] != 'application/json'):
                    return self.reply(400, 'invalid_request')
                supplied = self.headers['Authorization']
                expected = 'Bearer ' + owner._token
                if not hmac.compare_digest(supplied.encode(), expected.encode()):
                    return self.reply(403, 'access_denied')
                length = self.headers['Content-Length']
                if not length.isascii() or not length.isdigit() or len(length) > 10:
                    return self.reply(400, 'invalid_request')
                length = int(length)
                if length > MAX_BODY:
                    return self.reply(413, 'body_limit')
                body = self.rfile.read(length)
                try:
                    record = _json(body)
                    if (len(body) != length or not isinstance(record, dict)
                            or type(record.get('stream', False)) is not bool):
                        raise ValueError('invalid')
                except (ValueError, UnicodeError, RecursionError):
                    return self.reply(400, 'invalid_body')
                with owner._lock:
                    if owner._closed:
                        return self.reply(503, 'stopped')
                    if owner._count >= owner._max_requests:
                        return self.reply(429, 'request_limit')
                    owner._count += 1
                    authorization = 'Bearer ' + owner._key
                try:
                    remaining = self.deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError('deadline')
                    status, response = owner._transport(body, authorization, remaining)
                    if time.monotonic() >= self.deadline:
                        raise ValueError('deadline')
                    if status != 200 or not isinstance(response, bytes) or len(response) > MAX_BODY:
                        raise ValueError('refused')
                    if record.get('stream', False):
                        guard = SSEGuard(secrets=(owner._key, owner._token))
                        try:
                            guard.feed(response)
                            response = guard.finish()
                        finally:
                            guard.abort()
                    elif _contains_secret(response, (owner._key, owner._token)):
                        raise ValueError('refused')
                    if time.monotonic() >= self.deadline:
                        raise ValueError('deadline')
                except Exception:
                    return self.reply(502, 'upstream_refused')
                with owner._lock:
                    if owner._closed:
                        return self.reply(503, 'stopped')
                return self.reply(200, 'forwarded', response,
                                  'text/event-stream' if record.get('stream', False) else 'application/json')

        class Server(HTTPServer):
            allow_reuse_address = False
            request_queue_size = 4
            def handle_error(self, request, client_address):
                owner._event('request_failed')

        self._server = Server(('127.0.0.1', 0), Handler)
        self.address = self._server.server_address

    @property
    def token(self):
        return self._token

    def _event(self, reason):
        # Bounded fixed-code history, never attacker strings or counters-as-logs.
        if len(self.events) < 100:
            self.events.append(reason)

    def start(self):
        if self._closed or self._thread is not None:
            raise ValueError('launcher.proxy: cannot restart')
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={'poll_interval': .05}, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        with self._lock:
            self._closed = True
            active = self._active
        if active is not None:
            try:
                active.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # shutdown() itself waits for a handler; bound that wait and report it.
        if self._thread is not None and self._thread.is_alive():
            stopper = threading.Thread(target=self._server.shutdown, daemon=True)
            stopper.start()
            stopper.join(REQUEST_SECONDS + .2)
            if stopper.is_alive():
                self._event('cleanup_unresolved')
                return False
            self._thread.join(.2)
        self._server.server_close()
        self._key = ''
        self._token = ''
        return True
