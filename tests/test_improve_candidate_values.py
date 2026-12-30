"""Malformed candidate evidence is not a pass/fail table."""
import pytest

from ritma.improve import _lessons, append_library, read_library
from test_improve_probe_task_set import Probe, run


@pytest.mark.parametrize('bad', [None, ['keep', 'gain'], {'keep': True, 'gain': 2},
                               {'keep': True, 'gain': 'pass'}, {'keep': True, 'gain': None}])
def test_malformed_candidate_refuses_and_valid_candidate_continues(bad, tmp_path):
    class MalformedProbe(Probe):
        def __call__(self, manifest, label):
            if label == 'a-bad':
                return bad
            return super().__call__(manifest, label)

    result = run(MalformedProbe(), [('a-bad', 'prompt: {system: bad}\n'),
                                    ('b-good', 'prompt: {system: good}\n')])
    rows = {row['id']: row for row in result['proposals']}
    assert rows['a-bad']['status'] == 'refused'
    assert 'boolean' in rows['a-bad']['reason'].lower()
    assert rows['b-good']['status'] == 'composed'
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['score'] == {'input': 0.5, 'patched': 1.0}
    library = tmp_path / 'library.jsonl'
    append_library(library, _lessons(result))
    stored = [row for row in read_library(library) if row.get('id') == 'a-bad']
    assert len(stored) == 1 and stored[0]['status'] == 'refused'
    assert 'boolean' in stored[0]['reason'].lower()


def test_non_boolean_composition_preserves_complete_patch():
    class Composition(Probe):
        def __call__(self, manifest, label):
            if label == 'input':
                return {'keep': True, 'a': False, 'b': False}
            if label == 'a-prompt':
                return {'keep': True, 'a': True, 'b': False}
            if label == 'b-tools':
                return {'keep': True, 'a': False, 'b': True}
            assert label == 'compose-b-tools'
            return {'keep': True, 'a': True, 'b': 1}

    result = run(Composition(), [('a-prompt', 'prompt: {system: good}\n'),
                                 ('b-tools', 'tools: []\n')])
    rows = {row['id']: row for row in result['proposals']}
    assert rows['b-tools']['status'] == 'refused'
    assert 'boolean' in rows['b-tools']['reason'].lower()
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['table'][-1] == {'id': 'b', 'input': False, 'patched': False}


def test_boolean_result_control_still_composes():
    result = run(Probe(), [('good', 'prompt: {system: good}\n')])
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['score'] == {'input': 0.5, 'patched': 1.0}
