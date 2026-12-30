"""Incomplete probe evidence must not abort composition.

Uses the documented probe seam; no model, subprocess, socket or paid call.
"""
from ritma.improve import improve

INPUT = 'name: probe\nbase: minimal\nprompt: {system: baseline}\n'


class Probe:
    target = 'claude-code'
    spent = 0.0
    max_total_usd = 1.0
    max_runs = None
    logs = 'synthetic-no-logs'
    probes = ()
    calls = 0

    def __init__(self, incomplete=False):
        self.incomplete = incomplete
        self.seen = []

    def __call__(self, manifest, label):
        self.seen.append(label)
        if label == 'input':
            return {'keep': True, 'gain': False}
        if self.incomplete and label == 'a-incomplete':
            return {'gain': True}  # no evidence that the previously passing task still passes
        return {'keep': True, 'gain': True}


def run(probe, proposals):
    return improve(INPUT, None, proposals, probe=probe, tasks_sha256='fixed-two-task-set')


def test_complete_probe_control_can_compose_a_real_gain():
    result = run(Probe(), [('good', 'prompt: {system: good}\n')])
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['table'] == [
        {'id': 'keep', 'input': True, 'patched': True},
        {'id': 'gain', 'input': False, 'patched': True},
    ]


def test_incomplete_proposal_is_refused_and_complete_proposal_still_composes():
    probe = Probe(incomplete=True)
    result = run(probe, [
        ('a-incomplete', 'prompt: {system: incomplete}\n'),
        ('b-good', 'prompt: {system: good}\n'),
    ])
    rows = {row['id']: row for row in result['proposals']}
    assert rows['a-incomplete']['status'] == 'refused'
    assert 'keep' in rows['a-incomplete']['reason']
    assert rows['b-good']['status'] == 'composed'
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['table'] == [
        {'id': 'keep', 'input': True, 'patched': True},
        {'id': 'gain', 'input': False, 'patched': True},
    ]


def test_incomplete_composition_preserves_the_last_complete_patch():
    class CompositionProbe(Probe):
        def __call__(self, manifest, label):
            if label == 'input':
                return {'keep': True, 'a': False, 'b': False}
            if label == 'a-prompt':
                return {'keep': True, 'a': True, 'b': False}
            if label == 'b-tools':
                return {'keep': True, 'a': False, 'b': True}
            assert label == 'compose-b-tools'
            return {'a': True, 'b': True}

    result = run(CompositionProbe(), [
        ('a-prompt', 'prompt: {system: good}\n'),
        ('b-tools', 'tools: []\n'),
    ])
    rows = {row['id']: row for row in result['proposals']}
    assert rows['a-prompt']['status'] == 'composed'
    assert rows['b-tools']['status'] == 'refused'
    assert 'keep' in rows['b-tools']['reason']
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['table'] == [
        {'id': 'keep', 'input': True, 'patched': True},
        {'id': 'a', 'input': False, 'patched': True},
        {'id': 'b', 'input': False, 'patched': False},
    ]
