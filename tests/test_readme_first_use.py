"""First-use regressions from the README flow; no runtime or model is launched."""
import subprocess
import pytest
from pathlib import Path

from ritma import bench, cli

ROOT = Path(__file__).resolve().parent.parent


def test_readme_venv_is_ignored_but_source_is_visible(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    (tmp_path / '.gitignore').write_text((ROOT / '.gitignore').read_text())
    (tmp_path / '.venv').mkdir()
    (tmp_path / '.venv' / 'pyvenv.cfg').write_text('home = /usr/bin\n')
    (tmp_path / 'new_source.py').write_text('# visible control\n')
    status = subprocess.run(['git', '-C', str(tmp_path), 'status', '--porcelain',
                             '--untracked-files=all'], check=True, text=True,
                            capture_output=True).stdout
    assert 'new_source.py' in status
    assert '.venv/' not in status


def test_refused_bench_prints_only_existing_logs(tmp_path, monkeypatch, capsys):
    # Deterministic pre-launch refusal on every host, using the real bench/CLI path.
    monkeypatch.setattr(bench, 'known_negative', lambda *args: 'fixture refused for test')
    monkeypatch.setattr(bench.fs_sandbox, 'launch_refusal', lambda config: None)
    monkeypatch.setattr(bench, 'run_task', lambda *args: pytest.fail('must not launch'))
    logs = tmp_path / 'logs'
    assert cli.main(['bench', str(ROOT / 'examples/bench/capable.yaml'),
                     '--tasks', str(ROOT / 'examples/bench/tasks.yaml'),
                     '--logs', str(logs)]) == 1  # a refused run is not a bench result
    out = capsys.readouterr().out
    assert 'REFUSED' in out and 'model calls: 0' in out
    assert 'fixture refused for test' in out
    for line in out.splitlines():
        if '  logs: ' in line:
            assert Path(line.split('  logs: ', 1)[1]).is_dir()


def test_existing_log_directory_is_still_printed(tmp_path):
    result = {'results': [], 'model_calls': 0, 'spent_usd': 0,
              'logs': str(tmp_path), 'refused': {}}
    assert f'logs: {tmp_path}' in bench.table(result)
