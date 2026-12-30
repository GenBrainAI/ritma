"""The public resolve command prints full, validated, reusable data."""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ritma.loader import load
from ritma.schema import COMPONENTS, validate

ROOT = Path(__file__).resolve().parent.parent


def resolve(path):
    return subprocess.run([sys.executable, '-m', 'ritma', 'resolve', str(path)],
                          cwd=ROOT, text=True, capture_output=True)


@pytest.mark.parametrize('base', ['claude-code', 'minimal'])
def test_full_manifest_inherits_omissions_and_replaces_components(tmp_path, base):
    patch = {'name': 'probe', 'base': base, 'prompt': {'system': 'Answer briefly.'}, 'tools': []}
    path = tmp_path / 'patch.yaml'
    path.write_text(yaml.safe_dump(patch))
    result = resolve(path)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    full, errors = load(result.stdout)
    assert not errors
    assert not validate(full, is_base=True)
    original, errors = load((ROOT / 'ritma' / 'bases' / f'{base}.yaml').read_text())
    assert not errors
    assert full['name'] == 'probe'
    assert 'base' not in full
    for component in COMPONENTS:
        assert full[component] == patch.get(component, original[component])
    assert full['prompt'] == {'system': 'Answer briefly.'}  # no nested inheritance


@pytest.mark.parametrize(('extra', 'field'), [
    ('invented: true\n', 'invented'),
    ('tools: [{id: nonexistent-tool}]\n', 'tools[0].id'),
    ('script: touch sentinel\n', 'script'),
    ('prompt:\n  system: !!js hello\n', 'prompt.system'),
    ('hooks: [{on: pre_tool, tool: bash, run: touch sentinel}]\n', 'hooks[0].run'),
])
def test_resolve_refuses_invalid_patch_without_output(tmp_path, extra, field):
    path = tmp_path / 'bad.yaml'
    path.write_text('name: probe\nbase: minimal\n' + extra)
    result = resolve(path)
    assert result.returncode == 1
    assert result.stdout == ''
    assert field + ':' in result.stderr


def test_unknown_base_refused(tmp_path):
    path = tmp_path / 'bad.yaml'
    path.write_text('name: probe\nbase: nonexistent\n')
    result = resolve(path)
    assert result.returncode == 1
    assert result.stdout == ''
    assert 'base: not in the vetted registry' in result.stderr


def test_missing_file_is_read_error(tmp_path):
    result = resolve(tmp_path / 'missing.yaml')
    assert result.returncode == 2
    assert 'cannot read' in result.stderr
    assert not result.stdout
