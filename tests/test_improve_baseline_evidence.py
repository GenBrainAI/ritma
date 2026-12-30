"""Malformed baseline evidence refuses before any candidate probe."""
import json

import pytest

from ritma import improve
from ritma.cli import main
from test_improve_probe_task_set import INPUT, Probe, run


@pytest.mark.parametrize('baseline', [None, [], {}, {'keep': 2}, {'': True}, {1: True}])
def test_malformed_baseline_refuses_before_candidates(baseline):
    class BaselineProbe(Probe):
        def __call__(self, manifest, label):
            self.seen.append(label)
            if label == 'input':
                return baseline
            return {'keep': True}

    probe = BaselineProbe()
    with pytest.raises(ValueError, match="input's own probe.*baseline"):
        run(probe, [('good', 'prompt: {system: good}\n')])
    probed_labels = list(probe.seen)
    assert probed_labels == ['input']


def test_complete_boolean_baseline_control_still_composes():
    result = run(Probe(), [('good', 'prompt: {system: good}\n')])
    assert result['patch'] == {'prompt': {'system': 'good'}}
    assert result['score'] == {'input': 0.5, 'patched': 1.0}


def test_empty_baseline_cli_refusal_is_readable_from_the_library(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / 'manifest.yaml'
    manifest.write_text(INPUT)
    tasks = tmp_path / 'tasks.json'
    tasks.write_text(json.dumps([{'id': 'keep', 'input': 'q', 'expected': 'q'}]))
    proposals = tmp_path / 'proposals'
    proposals.mkdir()
    (proposals / 'good.yaml').write_text('prompt: {system: good}\n')
    library = tmp_path / 'library.jsonl'
    output = tmp_path / 'result.json'
    steps = []

    def empty(*args):
        steps.append('probe')
        return {}

    monkeypatch.setattr(improve, '_probe', empty)
    assert main(['improve', str(manifest), '--tasks', str(tasks), '--proposals', str(proposals),
                 '--library', str(library), '-o', str(output)]) == 1
    diagnostic = capsys.readouterr()
    assert "input's own probe" in diagnostic.err and 'baseline' in diagnostic.err
    assert diagnostic.out == '' and not output.exists()
    assert steps == ['probe']
    assert manifest.read_text() == INPUT
    assert main(['improve-library', str(library)]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(rows) == 1 and rows[0]['kind'] == 'run-refused'
    assert "input's own probe" in rows[0]['reason'] and 'baseline' in rows[0]['reason']
