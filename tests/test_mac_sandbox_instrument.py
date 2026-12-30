"""Exercise K8's verdict logic with a stand-in, never claim a Seatbelt runtime pass."""
from pathlib import Path
import re
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'd7_k8_mac.sh'


@pytest.mark.parametrize('expect,layer,plain,verdict', [
    ('denied', False, True, 'PASS'),
    ('denied', False, False, 'FAIL'),  # invalid negative control
    ('ok', True, True, 'PASS'),
    ('ok', True, False, 'FAIL'),      # positive rows need a working control too
    ('denied', True, True, 'FAIL'),  # policy hole
])
def test_k8_verdict_requires_a_working_control(tmp_path, expect, layer, plain, verdict):
    source = SCRIPT.read_text()
    row = source.split('row() {', 1)[1].split('\nrow "', 1)[0]
    # Only the row function; no macOS commands, job submission, or real credentials.
    row = ('row() {' + row).replace('/usr/bin/sandbox-exec', 'sandbox_exec')
    (tmp_path / 'ws').mkdir()
    run = '''
T=$1; fails=0; LAYER=0; export LAYER
reset_row() { rm -f "$T/marker"; }
sandbox_exec() { shift 2; LAYER=1 "$@"; }
'''+row+'''
row instrument "$2" '[ -f "$T/marker" ]' -- "$3"
'''
    probe = f'if [ "$LAYER" = 1 ]; then {"true" if layer else "false"}; else {"true" if plain else "false"}; fi && touch "{tmp_path}/marker"'
    result = subprocess.run(['bash', '-c', run, 'test', str(tmp_path), expect, probe], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert f'K8 {verdict}' in result.stdout, result.stdout


def test_job_probe_profiles_change_only_the_two_named_rules(tmp_path):
    from test_d7_layer2 import profile
    text = profile(tmp_path)[3]
    (tmp_path / 'k8.sb').write_text(text)
    script = SCRIPT.read_text()
    code = script.split('"$PY" -I -c \'import pathlib, sys\n', 1)[1].split("' \"$T\" || exit 1", 1)[0]
    import sys
    result = subprocess.run([sys.executable, '-I', '-c', 'import pathlib, sys\n'+code, str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    job = (tmp_path / 'job.sb').read_text()
    control = (tmp_path / 'job-control.sb').read_text()
    assert (tmp_path / 'k8.sb').read_text() == text
    assert job == text.replace('(literal "/bin/launchctl") ', '')
    # macOS denies job creation inside any sandbox unless it is explicitly allowed,
    # so the control must replace the deny with an allow, not delete it.
    assert control == job.replace('(deny job-creation)', '(allow job-creation)')
    assert control.count('(allow job-creation)') == 1 and '(deny job-creation)' not in control
    assert job.count('(deny job-creation)') == 1 and '(allow job-creation)' not in job
    assert 'row "job-creation allowed (control)"' in script


def _stand_in_row(tmp_path, expect, probe, env_prefix=''):
    source = SCRIPT.read_text()
    row = source.split('row() {', 1)[1].split('\nrow "', 1)[0]
    row = ('row() {' + row).replace('/usr/bin/sandbox-exec', 'sandbox_exec')
    (tmp_path / 'ws').mkdir(exist_ok=True)
    run = '''
T=$1; fails=0; LAYER=0; export LAYER
reset_row() { rm -f "$T/marker"; }
sandbox_exec() { shift 2; LAYER=1 "$@"; }
''' + row + '\n' + env_prefix + '''row instrument "$2" '[ -f "$T/marker" ]' -- "$3"
'''
    return subprocess.run(['bash', '-c', run, 'test', str(tmp_path), expect, probe], text=True, capture_output=True)


@pytest.mark.parametrize('rc', [1, 2, 5])
def test_denied_row_prints_the_layer_probe_exit_code_beside_its_verdict(tmp_path, rc):
    probe = f'if [ "$LAYER" = 1 ]; then exit {rc}; fi; touch "{tmp_path}/marker"'
    result = _stand_in_row(tmp_path, 'denied', probe)
    assert result.returncode == 0, result.stderr
    assert re.search(rf'K8 PASS .*layer2=denied +rc={rc} +without=ok +rc=0\b', result.stdout), result.stdout


@pytest.mark.parametrize('rc,meaning', [(0, 'seen'), (1, 'refused'), (2, 'libproc missing'), (7, 'probe error')])
def test_proc_pidpath_row_names_what_its_exit_code_means(tmp_path, rc, meaning):
    probe = f'if [ "$LAYER" = 1 ]; then exit {rc}; fi; touch "{tmp_path}/marker"'
    result = _stand_in_row(tmp_path, 'denied', probe, env_prefix='PIDROW=1 ')
    assert result.returncode == 0, result.stderr
    line = next(l for l in result.stdout.splitlines() if l.startswith('K8 '))
    assert re.search(rf'layer2=denied +rc={rc} \({meaning}\) +without=ok +rc=0$', line), line


# A denied proc_pidpath row passes only on a real refusal: rc 1 with nothing on the layer's stderr. A missing
# libproc (rc 2), a probe error (rc 3, 7) or a traceback beside rc 1 is no evidence of a refusal, so it fails.
@pytest.mark.parametrize('rc,stderr,verdict', [
    (1, '', 'PASS'),
    (1, 'Traceback (most recent call last):', 'FAIL'),
    (2, '', 'FAIL'),
    (3, '', 'FAIL'),
    (7, '', 'FAIL'),
])
def test_denied_proc_pidpath_row_passes_only_on_a_clean_refusal(tmp_path, rc, stderr, verdict):
    err = f'echo "{stderr}" >&2; ' if stderr else ''
    probe = f'if [ "$LAYER" = 1 ]; then {err}exit {rc}; fi; touch "{tmp_path}/marker"'
    result = _stand_in_row(tmp_path, 'denied', probe, env_prefix='PIDROW=1 ')
    assert result.returncode == 0, result.stderr
    line = next(l for l in result.stdout.splitlines() if l.startswith('K8 '))
    assert line.startswith(f'K8 {verdict} '), result.stdout


# A crash inside a probe exits 3, never 1, so it can never read as a refusal.
@pytest.mark.parametrize('name,args', [('PIDCHILD', []), ('PIDSEEN', ['not-a-pid'])])
def test_proc_pidpath_probe_crash_exits_3_not_1(name, args):
    import sys
    boom = MOCK.replace('return 5 if ppid == os.getpid() else 0', 'raise RuntimeError("boom")')
    boom = boom.replace('ctypes.CDLL = lambda path: _Lib()', 'ctypes.CDLL = lambda path: _Lib()\nimport subprocess\nsubprocess.Popen = None' if name == 'PIDCHILD' else 'ctypes.CDLL = lambda path: _Lib()')
    result = subprocess.run([sys.executable, '-c', boom, _snippet(name), *args], capture_output=True, text=True, timeout=20)
    assert result.returncode == 3, (result.returncode, result.stderr)


def test_bad_launchd_domain_refuses_before_any_temp_dir(tmp_path):
    fake = tmp_path / 'bin'; fake.mkdir()
    (fake / 'uname').write_text('#!/bin/sh\necho Darwin\n'); (fake / 'uname').chmod(0o755)
    tmp = tmp_path / 'tmp'; tmp.mkdir()
    env = {'PATH': f'{fake}:/usr/bin:/bin', 'TMPDIR': str(tmp), 'K8_LAUNCHD_DOMAIN': 'system/../x',
           'PY': '/nonexistent-python'}
    result = subprocess.run(['bash', str(SCRIPT)], env=env, text=True, capture_output=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'K8 FAIL: K8_LAUNCHD_DOMAIN must be gui/<uid> or user/<uid>' in result.stdout
    assert list(tmp.iterdir()) == []


def _snippet(name):
    source = SCRIPT.read_text()
    return source.split(f"\n{name}='", 1)[1].split("'\n", 1)[0]


# A Linux stand-in for libproc: proc_pidpath(pid) > 0 only for a child of the asking process.
MOCK = '''import ctypes, os, sys
class _Lib:
    def proc_pidpath(self, pid, buf, size):
        try:
            ppid = int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[1])
        except OSError:
            return 0
        return 5 if ppid == os.getpid() else 0
ctypes.CDLL = lambda path: _Lib()
code = sys.argv.pop(1)
exec(compile(code, "<k8>", "exec"))
'''


@pytest.mark.skipif(sys.platform == 'darwin', reason='the stand-in for libproc reads /proc')
def test_own_child_probe_is_the_parent_of_the_pid_it_asks_about():
    import sys
    child = subprocess.run([sys.executable, '-c', MOCK, _snippet('PIDCHILD')], capture_output=True, text=True, timeout=20)
    assert child.returncode == 0, child.stderr
    # Known-negative under the same stand-in: a process the asker did not spawn reads as refused.
    other = subprocess.run([sys.executable, '-c', MOCK, _snippet('PIDSEEN'), '1'], capture_output=True, text=True, timeout=20)
    assert other.returncode == 1, other.stderr
    script = SCRIPT.read_text()
    assert 'PIDROW=1 row "see its own child (proc_pidpath)"' in script
    own = next(l for l in script.splitlines() if 'see its own child' in l)
    assert "'$PY' -I -c '$PIDCHILD'; rc=" in own and '/bin/sleep' not in own


@pytest.mark.skipif(sys.platform == 'darwin', reason='a Mac always has libproc')
@pytest.mark.parametrize('name,args', [('PIDCHILD', []), ('PIDSEEN', ['1'])])
def test_proc_pidpath_probes_fail_closed_without_libproc(name, args):
    import sys
    result = subprocess.run([sys.executable, '-I', '-c', _snippet(name), *args], capture_output=True, text=True, timeout=20)
    assert result.returncode == 2, result.stderr
