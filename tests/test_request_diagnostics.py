"""Force failures at real capture assertion sites without network fixtures."""
import ast
import importlib
import json
from pathlib import Path
import unittest

SITES = [('test_key_proxy', 'KeyProxyTests', 'test_positive_injection_and_no_header_forwarding', 3), ('test_key_proxy', 'KeyProxyTests', 'test_bad_targets_and_methods_make_zero_upstream_calls', 1), ('test_key_proxy', 'KeyProxyTests', 'test_raw_target_spelling_refuses_normalized_slashes', 4), ('test_key_proxy', 'KeyProxyTests', 'test_body_response_and_request_count_limits', 3), ('test_key_proxy', 'KeyProxyTests', 'test_raw_duplicate_auth_and_length_refuse', 1), ('test_key_proxy_transport', 'TransportTests', 'test_actual_tls_fixed_host_route_auth_and_redirect_refusal', 1), ('test_key_proxy_transport', 'TransportTests', 'test_untrusted_certificate_sends_no_http_request', 0), ('test_key_proxy_transport', 'TransportTests', 'test_dns_deadline_does_not_send_after_late_resolution', 6), ('test_sse_transport', 'SSETransportTests', 'test_fragmented_tls_stream_uses_fixed_origin_and_accept', 1), ('test_sse_transport', 'SSETransportTests', 'test_untrusted_certificate_sends_no_request', 0), ('test_sse_proxy', 'SSEProxyTests', 'test_ordinary_stream_fixed_headers_and_single_provider_call', 6), ('test_sse_proxy', 'SSEProxyTests', 'test_ordinary_stream_fixed_headers_and_single_provider_call', 7), ('test_sse_proxy', 'SSEProxyTests', 'test_wrong_bearer_never_calls_provider', 1), ('test_sse_proxy', 'SSEProxyTests', 'test_non_boolean_stream_is_refused_without_provider', 1)]

class RequestDiagnosticTests(unittest.TestCase):
    def test_capture_mismatches_do_not_disclose_request_material(self):
        body_marker = 'diagnostic-body-marker-7f153'
        auth_marker = 'Bearer diagnostic-authorization-marker-a1829'
        for module_name, class_name, method_name, ordinal in SITES:
            with self.subTest(module=module_name, method=method_name, assertion=ordinal):
                module = importlib.import_module(module_name)
                tree = ast.parse(Path(module.__file__).read_text())
                cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
                method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method_name)
                assertions = sorted((n for n in ast.walk(method)
                    if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                    and isinstance(n.value.func, ast.Attribute)
                    and n.value.func.attr.startswith('assert')), key=lambda n: n.lineno)
                statement = assertions[ordinal]
                probe = unittest.TestCase()
                probe.maxDiff = None
                probe.calls = [(json.dumps({'stream': body_marker}).encode(), auth_marker, 1)]
                probe.seen = [('/wrong', 'wrong.invalid', auth_marker, body_marker.encode(),
                               'POST', frozenset({'authorization', 'content-type'}))]
                namespace = dict(vars(module), self=probe)
                code = compile(ast.Module(body=[statement], type_ignores=[]), module.__file__, 'exec')
                try:
                    exec(code, namespace)
                except AssertionError as error:
                    # Never repeat the unsafe exception in this regression's diagnostics.
                    clean = body_marker not in str(error) and auth_marker not in str(error)
                else:
                    self.fail('mismatch did not trigger the capture assertion')
                self.assertTrue(clean, 'capture assertion exposed request material')
