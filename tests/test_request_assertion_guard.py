"""CI lint for raw request comparisons (a syntactic guard, not taint analysis).

Capture convention: calls/seen/captured_requests; raw scalar convention:
request_body/authorization. Renamed aliases and arbitrary helper implementations
need review. Safe projections are len, request_summary and SHA256 hexdigests.
Exceptions live in request_assertion_allowlist.json as path/line/reason entries;
unused, duplicate or unexplained exceptions fail. Diagnostics print locations only.
"""
import ast
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).parent
RAW_NAMES = {'calls', 'seen', 'captured_requests', 'request_body', 'authorization'}


def raw(node):
    # A comprehension over captures is safe only when each item is projected.
    if (isinstance(node, ast.ListComp) and len(node.generators) == 1
            and isinstance(node.elt, ast.Call)
            and isinstance(node.elt.func, ast.Name)
            and node.elt.func.id == 'request_summary'
            and isinstance(node.generators[0].target, ast.Name)
            and len(node.elt.args) == 2 and not node.elt.keywords
            and isinstance(node.elt.args[0], ast.Name)
            and node.elt.args[0].id == node.generators[0].target.id
            and not raw(node.elt.args[1])
            and not node.generators[0].ifs):
        return False
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in {'len', 'request_summary'}:
            return False
        if (isinstance(node.func, ast.Attribute) and node.func.attr == 'hexdigest'
                and isinstance(node.func.value, ast.Call)
                and isinstance(node.func.value.func, ast.Name)
                and node.func.value.func.id == 'sha256'):
            return False
    # The third member of a proxy calls tuple is the numeric timeout.
    if (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and node.slice.value == 2 and isinstance(node.value, ast.Subscript)
            and isinstance(node.value.value, ast.Attribute)
            and node.value.value.attr == 'calls'):
        return False
    if isinstance(node, ast.Name) and node.id.lower() in RAW_NAMES:
        return True
    if isinstance(node, ast.Attribute) and node.attr.lower() in RAW_NAMES:
        return True
    if (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
            and node.slice.value.lower() == 'authorization'):
        return True
    return any(raw(child) for child in ast.iter_child_nodes(node))


def violations(source):
    lines = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assert) and raw(node):
            lines.append(node.lineno)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr.startswith('assert')):
            # unittest Boolean assertions report only the bool, unlike pytest's
            # rewritten bare assert. Explicit messages still need inspection.
            args = list(node.args)
            if node.func.attr in {'assertTrue', 'assertFalse'} and args:
                if (isinstance(args[0], ast.Compare)
                        or (isinstance(args[0], ast.UnaryOp)
                            and isinstance(args[0].op, ast.Not))
                        or (isinstance(args[0], ast.Call)
                            and isinstance(args[0].func, ast.Name)
                            and args[0].func.id in {'bool', 'isinstance', 'issubclass', 'any', 'all'})):
                    args = args[1:]
            if any(raw(arg) for arg in args + [k.value for k in node.keywords]):
                lines.append(node.lineno)
    return sorted(set(lines))


def scan(root, allowlist):
    found = {(p.relative_to(root).as_posix(), line)
             for p in root.rglob('*.py') for line in violations(p.read_text())}
    allowed = set()
    for entry in allowlist:
        if (set(entry) != {'path', 'line', 'reason'}
                or not isinstance(entry['reason'], str) or not entry['reason'].strip()
                or not isinstance(entry['path'], str)
                or type(entry['line']) is not int):
            raise ValueError('invalid request assertion exception')
        key = (entry['path'], entry['line'])
        if key in allowed or key not in found:
            raise ValueError('duplicate or stale request assertion exception')
        allowed.add(key)
    return sorted(found - allowed)


class RequestAssertionGuardTests(unittest.TestCase):
    def test_suite_does_not_compare_raw_requests(self):
        failures = scan(ROOT, json.loads((ROOT / 'request_assertion_allowlist.json').read_text()))
        self.assertEqual(failures, [], 'raw request assertion locations (no values)')

    def test_unsafe_and_safe_forms(self):
        unsafe = ["self.assertEqual(self.calls, [])",
                  "self.assertEqual(self.seen, [('path', 'host', 'Bearer example', b'{}')])",
                  "self.assertEqual(self.calls[0][1], expected)",
                  "self.assertEqual(json.loads(self.calls[0][0]), {})",
                  "self.assertEqual(headers['Authorization'], expected)",
                  "assert self.calls == []", "self.assertEqual(request_body, expected)",
                  "self.assertTrue(self.calls)",
                  "self.assertTrue(ok, msg=authorization)"]
        safe = ["self.assertEqual([request_summary(item, expected) for item in self.seen], summary)",
                "self.assertEqual(len(self.calls), 0)",
                "self.assertTrue(self.calls[0][1] == expected, 'mismatch')",
                "self.assertEqual(request_summary(self.seen[0], expected), summary)",
                "self.assertEqual(sha256(request_body).hexdigest(), digest)",
                "self.assertGreater(self.calls[0][2], 0)"]
        for source in unsafe:
            self.assertEqual(violations(source), [1])
        for source in safe:
            self.assertEqual(violations(source), [])

    def test_boolean_operators_can_return_raw_operands(self):
        for source in (
            "self.assertFalse(authorization or False)",
            "self.assertFalse(True and authorization)",
            "self.assertTrue(authorization and False)",
            "self.assertFalse(authorization or False, msg=authorization)",
        ):
            with self.subTest(source=source):
                self.assertEqual(violations(source), [1])

    def test_explicit_boolean_results_are_safe(self):
        for source in (
            "self.assertFalse(not authorization)",
            "self.assertTrue(bool(authorization))",
            "self.assertTrue(isinstance(request_body, bytes))",
            "self.assertFalse(any(self.calls))",
            "self.assertTrue(all(self.calls))",
        ):
            with self.subTest(source=source):
                self.assertEqual(violations(source), [])
        self.assertEqual(violations("self.assertTrue(bool(authorization), msg=authorization)"), [1])

    def test_allowlist_requires_reason_and_live_unique_location(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'sample.py').write_text('self.assertEqual(self.calls, [])')
            entry = {'path': 'sample.py', 'line': 1, 'reason': 'synthetic lint fixture'}
            self.assertEqual(scan(root, []), [('sample.py', 1)])
            self.assertEqual(scan(root, [entry]), [])
            for entries in ([dict(entry, reason=' ')], [dict(entry, line=2)], [entry, entry]):
                with self.assertRaises(ValueError):
                    scan(root, entries)
