"""Compare candidate evidence on exactly the baseline task set."""
import pytest

from ritma.improve import _lessons, append_library, read_library
from test_improve_probe_task_set import Probe, run


@pytest.mark.parametrize('extra', ['unexpected', 7])
def test_extra_candidate_task_is_refused_and_next_candidate_composes(extra, tmp_path):
    class ExtraProbe(Probe):
        def __call__(self, manifest, label):
            result = super().__call__(manifest, label)
            if label == 'a-extra':
                result[extra] = False
            return result

    result = run(ExtraProbe(), [('a-extra', 'prompt: {system: extra}\n'),
                                ('b-good', 'prompt: {system: good}\n')])
    rows = {row['id']: row for row in result['proposals']}
    assert rows['a-extra']['status'] == 'refused'
    assert str(extra) in rows['a-extra']['reason']
    assert rows['b-good']['status'] == 'composed'
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['score'] == {'input': 0.5, 'patched': 1.0}
    library = tmp_path / 'library.jsonl'
    append_library(library, _lessons(result))
    stored = [row for row in read_library(library) if row.get('id') == 'a-extra']
    assert len(stored) == 1 and stored[0]['status'] == 'refused'
    assert str(extra) in stored[0]['reason']


def test_extra_task_in_composition_preserves_the_complete_patch():
    class ExtraComposition(Probe):
        def __call__(self, manifest, label):
            if label == 'input':
                return {'keep': True, 'a': False, 'b': False}
            if label == 'a-prompt':
                return {'keep': True, 'a': True, 'b': False}
            if label == 'b-tools':
                return {'keep': True, 'a': False, 'b': True}
            assert label == 'compose-b-tools'
            return {'keep': True, 'a': True, 'b': True, 'unexpected': False}

    result = run(ExtraComposition(), [('a-prompt', 'prompt: {system: good}\n'),
                                      ('b-tools', 'tools: []\n')])
    rows = {row['id']: row for row in result['proposals']}
    assert rows['b-tools']['status'] == 'refused'
    assert 'unexpected' in rows['b-tools']['reason']
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['table'] == [
        {'id': 'keep', 'input': True, 'patched': True},
        {'id': 'a', 'input': False, 'patched': True},
        {'id': 'b', 'input': False, 'patched': False},
    ]


def test_exact_task_set_control_still_composes():
    result = run(Probe(), [('good', 'prompt: {system: good}\n')])
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['score'] == {'input': 0.5, 'patched': 1.0}
