"""deepseek-harness is a registered, pinned base: it resolves, and nothing runs it yet.

Registration is data only. The base's upstream pin lives in package data and must equal the
source verifier's pin. Until its own reviewed build target exists, no current target compiles it,
so a patch on this base cannot silently become a Claude Code run.
"""
import subprocess
import sys
from pathlib import Path

import yaml

from ritma import source
from ritma.build import build
from ritma.loader import load
from ritma.registry import registry
from ritma.schema import COMPONENTS, validate

ROOT = Path(__file__).resolve().parent.parent


def resolve(path):
    return subprocess.run([sys.executable, '-m', 'ritma', 'resolve', str(path)],
                          cwd=ROOT, text=True, capture_output=True)


def test_resolve_prints_full_manifest_with_the_base_omissions(tmp_path):
    path = tmp_path / 'patch.yaml'
    path.write_text('name: probe\nbase: deepseek-harness\nprompt: {system: Answer briefly.}\n')
    result = resolve(path)
    assert result.returncode == 0, result.stderr
    full, errors = load(result.stdout)
    assert not errors and not validate(full, is_base=True)
    base, _ = load((ROOT / 'ritma' / 'bases' / 'deepseek-harness.yaml').read_text())
    for component in COMPONENTS:
        assert full[component] == ({'system': 'Answer briefly.'} if component == 'prompt' else base[component])


def test_registry_pin_is_the_verified_source_pin():
    entry = registry().bases['deepseek-harness']
    assert entry['source'] == {'repo': 'deepseek-ai/deepseek-harness', 'commit': source.COMMIT,
                               'archive_sha256': source.ARCHIVE_SHA256, 'license': 'MIT'}


def test_versioned_or_unpinned_base_refused_naming_base(tmp_path):
    for name in (f'deepseek-harness@{source.COMMIT}', 'deepseek-harness@unpinned', 'DeepSeek-Harness'):
        path = tmp_path / 'bad.yaml'
        path.write_text(f'name: probe\nbase: {name}\n')
        result = resolve(path)
        assert result.returncode == 1 and result.stdout == ''
        assert 'base: not in the vetted registry' in result.stderr


def test_claude_code_target_refuses_the_base_even_with_an_anthropic_model():
    patch = yaml.safe_load('name: probe\nbase: deepseek-harness\n'
                           'model: {adapter: anthropic, route: claude-haiku-4-5-20251001}\n')
    config, errors = build(patch)
    assert config is None
    assert [e.path for e in errors] == ['base']
    assert 'deepseek-harness' in str(errors[0])


def test_control_claude_code_base_still_builds():
    config, errors = build(yaml.safe_load('name: probe\nbase: claude-code\n'))
    assert not errors and config
