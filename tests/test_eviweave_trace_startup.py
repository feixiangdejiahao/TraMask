"""Real fork startup failures stay inside the child process boundary."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys


PROBE = r'''
import json
import os
import sys
from pathlib import Path

from eviweave.blobs import BlobStore
from eviweave import trace_guest

directory = Path(sys.argv[1])
mode = sys.argv[2]
missing = str(directory / 'missing')
request = {'root': str(directory), 'workdir': str(directory),
           'command': 'printf command-ran', 'env': {},
           'output': str(directory / 'output.bin'),
           'trace_directory': str(directory / 'trace'), 'timeout': 5}
if mode == 'chdir':
    request['workdir'] = missing
elif mode == 'ptrace':
    real_ptrace = trace_guest.ptrace
    def ptrace(request, pid, address=0, data=0):
        if request == trace_guest.TRACEME:
            # The kernel rejects a second TRACEME on an already traced child.
            real_ptrace(request, pid, address, data)
        return real_ptrace(request, pid, address, data)
    trace_guest.ptrace = ptrace
elif mode == 'exec':
    real_execve = os.execve
    def execve(path, args, env):
        return real_execve(missing, args, env)
    os.execve = execve
elif mode == 'program_error':
    request['env'] = {'INVALID': '\0'}

before_fds = set(os.listdir('/proc/self/fd'))
try:
    trace_guest.execute(request, BlobStore)
except BaseException as error:
    result = {'pid': os.getpid(), 'type': type(error).__name__,
              'message': str(error), 'errno': getattr(error, 'errno', None),
              'filename': getattr(error, 'filename', None),
              'cause': str(error.__cause__)}
else:
    raise AssertionError('startup unexpectedly succeeded')
result['same_fds'] = before_fds == set(os.listdir('/proc/self/fd'))
try:
    result['remaining_child'] = os.waitpid(-1, os.WNOHANG)
except ChildProcessError:
    result['remaining_child'] = None
print(json.dumps(result))
'''


def startup_failure(tmp_path, mode):
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}
    process = subprocess.Popen([sys.executable, '-c', PROBE, str(tmp_path), mode],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        stdout, stderr = process.communicate(timeout=15)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert process.returncode == 0, stderr.decode()
    rows = stdout.decode().splitlines()
    assert len(rows) == 1, (rows, stderr.decode())
    result = json.loads(rows[0])
    assert result['pid'] == process.pid, result
    assert result['remaining_child'] is None, result
    assert result['same_fds'], result
    assert (tmp_path / 'output.bin').read_bytes() == b''
    return result


def test_missing_workdir_reports_original_error_and_reaps_child(tmp_path):
    result = startup_failure(tmp_path, 'chdir')
    assert result['type'] == 'FileNotFoundError'
    assert result['errno'] == errno.ENOENT
    assert result['filename'] == str(tmp_path / 'missing')
    assert result['cause'] == 'Tracee startup failed during chdir'


def test_traceme_permission_error_stays_in_child_and_reaches_parent(tmp_path):
    result = startup_failure(tmp_path, 'ptrace')
    assert result['type'] == 'PermissionError'
    assert result['errno'] == errno.EPERM
    assert result['cause'] == 'Tracee startup failed during ptrace(TRACEME)'


def test_exec_failure_after_initial_stop_preserves_original_error(tmp_path):
    result = startup_failure(tmp_path, 'exec')
    assert result['type'] == 'FileNotFoundError'
    assert result['errno'] == errno.ENOENT
    assert result['filename'] == str(tmp_path / 'missing')
    assert result['cause'] == 'Tracee startup failed during execve'


def test_startup_programming_error_keeps_child_traceback(tmp_path):
    result = startup_failure(tmp_path, 'program_error')
    assert result['type'] == 'RuntimeError'
    assert 'Tracee startup failed during execve' in result['message']
    assert 'Traceback (most recent call last):' in result['message']
    assert 'ValueError: embedded null byte' in result['message']
