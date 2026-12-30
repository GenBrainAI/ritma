"""User-facing truth controls, synthetic launchers only (SPEND=0)."""
import json
from pathlib import Path

from ritma import cli
from test_bench import fake, manifest, tasks

ROOT = Path(__file__).resolve().parents[1]


def checked(condition):
    diagnostic_ok = bool(condition)
    assert diagnostic_ok, 'truth contract failed (values withheld)'


def bench_cli(tmp_path, capsys, binary, task_file, text=None):
    path = tmp_path / 'manifest.yaml'
    path.write_text(text or manifest()[1])
    output = tmp_path / 'result.json'
    code = cli.main(['bench', str(path), '--tasks', task_file, '--claude', str(binary),
                     '--logs', str(tmp_path / 'logs'), '--max-total-usd', '1', '-o', str(output)])
    captured = capsys.readouterr()
    return code, json.loads(output.read_text()), captured.out, captured.err


def test_missing_launch_has_no_call_no_charge_and_nonzero_exit(tmp_path, capsys):
    code, result, out, err = bench_cli(tmp_path, capsys, tmp_path / 'no-cli', tasks(tmp_path, 'work'))
    checked(result['model_calls'] == 0 and result['spent_usd'] == 0)
    checked(code != 0 and 'claude did not start' in out + err)


def test_launchable_stub_is_counted_control(tmp_path, capsys, fake):
    binary, argv_dir = fake
    code, result, out, err = bench_cli(tmp_path, capsys, binary, tasks(tmp_path, 'work'))
    checked(code == 0 and result['model_calls'] == 1 and result['spent_usd'] == 0.01)
    checked(bool(list(argv_dir.iterdir())))
    checked('max_steps=' not in out and 'max_steps=' not in json.dumps(result))


def test_max_steps_stop_names_limit_in_stdout_and_json(tmp_path, capsys, fake):
    binary, argv_dir = fake
    binary.write_text(binary.read_text().replace('"subtype": "success"', '"subtype": "error_max_turns"')
                      .replace('"num_turns": 3', '"num_turns": 2'))
    code, result, out, err = bench_cli(tmp_path, capsys, binary, tasks(tmp_path, 'work'),
                                     manifest()[1].replace('max_steps: 5', 'max_steps: 2'))
    checked('max_steps=2 reached' in out and 'max_steps=2 reached' in json.dumps(result))
    checked(not result['results'][0]['tasks'][0]['passed'])


def test_damaged_library_refusal_readable_and_recovery_explicit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('HOME', str(tmp_path))
    library = tmp_path / 'library.jsonl'
    damaged = b'not-json-private-marker\n'
    library.write_bytes(damaged)
    args = ['improve', str(ROOT / 'examples/improve/harness.yaml'), '--tasks',
            str(ROOT / 'examples/improve/tasks.json'), '--proposals', str(ROOT / 'examples/improve/proposals'),
            '--allow-widen', 'tools', '--library', str(library)]
    checked(cli.main(args) == 1)
    refused = capsys.readouterr()
    checked(cli.main(['runs', 'list', '--json']) == 0)
    listing = json.loads(capsys.readouterr().out)
    checked(len(listing['runs']) == 1 and listing['runs'][0]['status'] == 'refused')
    checked(cli.main(['runs', 'show', listing['runs'][0]['run'], '--json']) == 0)
    record = json.loads(capsys.readouterr().out)
    checked('library' in json.dumps(record) and '--library' in refused.err)
    checked(library.read_bytes() == damaged)
    checked('private-marker' not in json.dumps(record) + refused.err)
    fresh = tmp_path / 'fresh.jsonl'
    args[-1] = str(fresh)
    checked(cli.main(args) == 0 and fresh.exists() and library.read_bytes() == damaged)


def test_build_mismatch_names_selected_target_and_other_target_builds(capsys):
    path = str(ROOT / 'examples/deepseek-harness-reviewer.yaml')
    checked(cli.main(['build', path, '--base', 'claude-code']) == 1)
    refused = capsys.readouterr()
    checked('no build target' not in refused.err and '--base claude-code' in refused.err)
    checked(cli.main(['build', path, '--base', 'deepseek-harness']) == 0)
    capsys.readouterr()


def test_improve_probe_missing_launch_has_no_call_or_charge(tmp_path):
    import pytest
    import yaml
    from ritma import bench
    probe = bench.Probe(tasks(tmp_path, 'work'), claude=str(tmp_path / 'no-cli'),
                        logs=str(tmp_path / 'logs'), max_total_usd=1)
    with pytest.raises(ValueError, match='did not start'):
        probe(yaml.safe_load(manifest()[1]), 'missing')
    checked(probe.calls == 0 and probe.spent == 0)


def test_damaged_library_store_failure_is_named(tmp_path, monkeypatch, capsys):
    from argparse import Namespace
    from ritma import improve, runs
    library = tmp_path / 'bad.jsonl'
    library.write_text('bad\n')
    def cannot_write(*args, **kwargs):
        raise OSError('synthetic-private-marker')
    monkeypatch.setattr(runs, 'refuse', cannot_write)
    args = Namespace(command='improve', library=str(library), file='manifest.yaml')
    checked(improve._refuse(args, 'run-refused', ValueError('line 1: not a library row')) == 1)
    captured = capsys.readouterr()
    checked('cannot record the library refusal' in captured.err and 'private-marker' not in captured.err)
    checked(library.read_text() == 'bad\n')
