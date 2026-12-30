"""generated policy contract; runtime acceptance is tools/d7_k8_mac.sh on macOS."""
import pytest

from test_d7_layer2 import profile


@pytest.mark.parametrize('operation', ['signal', 'process-info*'])
def test_process_operations_are_closed_before_narrow_reopens(tmp_path, operation):
    text = profile(tmp_path)[3]
    deny = f'(deny {operation})'
    assert deny in text
    assert f'(deny {operation} (target others))' not in text
    assert text.index(deny) > text.index('(allow default)')
    assert f'(allow {operation})' not in text
    assert '(target pgrp)' not in text  # a group is not necessarily confined to this run
    assert f'(allow {operation} (target others))' not in text


@pytest.mark.parametrize('operation', ['signal', 'process-info*'])
@pytest.mark.parametrize('target', ['self', 'children', 'same-sandbox'])
def test_process_operations_reopen_only_owned_targets(tmp_path, operation, target):
    text = profile(tmp_path)[3]
    allow = f'(allow {operation} (target {target}))'
    assert allow in text
    assert text.index(allow) > text.index(f'(deny {operation})')
    allows = [line for line in text.splitlines() if line.startswith(f'(allow {operation}')]
    assert set(allows) == {f'(allow {operation} (target {t}))' for t in ('self', 'children', 'same-sandbox')}
