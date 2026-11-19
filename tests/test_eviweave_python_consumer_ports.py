"""Real file/stdio consumers bind content and observations, not source credit."""
import ast
import copy
import difflib
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import pytest

from eviweave.execution_input_ports import merge_execution_input_projection
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.python_consumer_ports import python_consumer_ports, python_launch_requests
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials


LIBRARY = '''import io
import os
import sys

class Scanner:
    def __init__(self):
        self.queue = []
        self.results = []

    def load(self, paths):
        self.queue = list(paths)

    def scan(self):
        files = self.queue
        for filename in files:
            if filename == "-":
                handle = os.fdopen(sys.stdin.fileno(), "rb", 0)
                stream = io.BytesIO(handle.read())
                self.consume("<stdin>", stream)
            else:
                with open(filename, "rb") as stream:
                    self.consume(filename, stream)

    def consume(self, filename, stream):
        self.results.append(stream.read().decode("utf-8").strip())
'''

CLI = '''import argparse
from fixturelib.core import Scanner

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sources", nargs="*")
    args = parser.parse_args()
    scanner = Scanner()
    scanner.load(args.sources)
    scanner.scan()
    for result in scanner.results:
        print(result)
'''

DRIVER = '''from fixturelib.core import Scanner
import os
import tempfile

scanner = Scanner()
source = b"item = 1\\n"
fd, path = tempfile.mkstemp(suffix=".py")
os.write(fd, source)
os.close(fd)
scanner.load([path])
scanner.scan()
for result in scanner.results:
    print(result)
os.unlink(path)
'''

RUNTIME = '''import subprocess
import unittest

class Runtime(unittest.TestCase):
    def invoke(self, cmdlist, infile=None):
        process = subprocess.Popen(
            cmdlist,
            stdin=infile if infile else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            close_fds=True,
        )
        stdout, stderr = process.communicate()
        retcode = process.poll()
        return (retcode, stdout.decode("utf-8"))

    def test_stream(self):
        with open("specimen.py") as infile:
            retcode, output = self.invoke(["fixture-read", "-"], infile)
            self.assertEqual(0, retcode)
            self.assertIn("item = 2", output)

if __name__ == "__main__":
    unittest.main()
'''


def source(path, text):
    return {'path': str(path), 'text': text,
            'sha256': hashlib.sha256(text.encode()).hexdigest(),
            'origin': {'source': str(path)}, 'execution_refs': []}


def material(sid, entry, *, kind='direct_script', name='<program>', body_range=None, executions=()):
    size = len(entry['text'].encode())
    return {'id': sid, 'source': sid, 'path': entry['path'], 'sha256': entry['sha256'],
            'text': entry['text'], 'kind': kind, 'name': name, 'ranges': [[0, size]],
            'body_range': [0, size] if body_range is None else body_range,
            'parts': [], 'support_sources': [sid], 'carrier_ids': [],
            'execution_actions': [], 'execution_refs': list(executions)}


def function_range(text, name):
    function, = [node for node in ast.walk(ast.parse(text))
                 if isinstance(node, ast.FunctionDef) and node.name == name]
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line.encode()))
    return [offsets[function.lineno - 1] + function.col_offset,
            offsets[function.end_lineno - 1] + function.end_col_offset]


def example(tmp_path, *, input_text='item = 2\n', driver=DRIVER, cli_test=False,
            library=LIBRARY, cli=CLI, runtime=RUNTIME):
    package = tmp_path / 'fixturelib'
    package.mkdir()
    (tmp_path / 'bin').mkdir()
    files = {
        'package': source(package / '__init__.py', ''),
        'core': source(package / 'core.py', library),
        'cli': source(package / 'cli.py', cli),
        'module_entry': source(package / '__main__.py', 'from fixturelib.cli import main\nmain()\n'),
        'console_entry': source(tmp_path / 'bin/fixture-read',
                                '#!' + sys.executable + '\nfrom fixturelib.cli import main\nmain()\n'),
        'driver': source(tmp_path / 'driver.py', driver),
        'input': source(tmp_path / 'specimen.py', input_text),
    }
    programs = [material('driver', files['driver']),
                material('input', files['input'], kind='validation_input', name='<validation-input>', executions=['scan'])]
    if cli_test:
        files['runtime'] = source(tmp_path / 'runtime.py', runtime)
        programs.append(material('runtime', files['runtime'], kind='repository_test',
                                 name='Runtime::test_stream', body_range=function_range(runtime, 'test_stream')))
    for entry in files.values():
        Path(entry['path']).write_text(entry['text'])
    Path(files['console_entry']['path']).chmod(0o755)
    submitted = {entry['path']: entry['sha256'] for entry in files.values()}
    execution = {'action': 'scan_action', 'argv': [sys.executable, '-m', 'fixturelib', files['input']['path']],
        'cwd': str(tmp_path), 'executable_material': 'python-executable',
        'executable_version': {'material': 'python-executable', 'path': sys.executable,
                               'sha256': hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()},
        'executable_producer': None, 'executable_producer_action': None, 'executable_producer_root': None,
        'repository_linked': False, 'build_execution': False, 'producer_repository_sources': [],
        'build_context': None,
        'input_bindings': [{'source': 'input', 'path': files['input']['path'], 'sha256': files['input']['sha256'],
            'read_events': ['file-read'], 'material_ids': ['input-version'],
            'argument_bindings': [{'argv_index': 3, 'argument': files['input']['path'],
                                  'value': files['input']['path'], 'path': files['input']['path']}],
            'basis': 'explicit_argv_path_and_observed_version_read'}]}
    analyses = [program_profile(program, collect_material_facts=True) for program in programs]
    before = library.replace('self.results.append(stream.read().decode("utf-8").strip())',
                              'self.results.append("")')
    patch = ''.join(difflib.unified_diff(before.splitlines(keepends=True), library.splitlines(keepends=True),
                                      fromfile='a/fixturelib/core.py', tofile='b/fixturelib/core.py'))
    guidance = public_guidance('`Scanner` scans source content.', patch)
    projection = project_material_ports(programs, analyses, guidance)
    assert 'fixturelib.core.Scanner' in projection['programs'][0]
    assert projection['programs'][0]['fixturelib.core.Scanner'][0]['targets'] == ('fixturelib.core.Scanner',)
    return programs, analyses, projection, files, submitted, {'scan': execution}


def projected_rows(result, index):
    return [row for rows in result['projection']['programs'][index].values() for row in rows]


def pair_keys(result):
    return {(pair['a'], pair['b']) for pair in result['candidate_pairs']}


@pytest.mark.parametrize('driver,library', [
    (DRIVER.replace('for result in scanner.results:\n    print(result)\n', '').replace(
        'scanner = Scanner()\n', 'scanner = Scanner()\nprint(scanner.results)\n'), LIBRARY),
    (DRIVER.replace('os.write(fd, source)\nos.close(fd)\n', '').replace(
        'scanner.scan()\n', 'scanner.scan()\nos.write(fd, source)\nos.close(fd)\n'), LIBRARY),
    (DRIVER.replace('scanner.load([path])', 'path = "unrelated.py"\nscanner.load([path])'), LIBRARY),
    (DRIVER, LIBRARY.replace('open(filename, "rb")', 'open(filename, mode="wb")')),
    (DRIVER, LIBRARY.replace('        self.results.append(stream.read()',
                            '        stream = io.BytesIO(b"constant")\n        self.results.append(stream.read()')),
    (DRIVER, LIBRARY.replace('                    self.consume(filename, stream)',
                            '                    stream = io.BytesIO(b"constant")\n                    self.consume(filename, stream)')),
], ids=['observation-before-scan', 'write-after-scan', 'rebound-path', 'write-only-mode',
        'rebound-formal-stream', 'rebound-opened-stream'])
def test_current_input_and_result_require_the_same_binding_and_execution_stage(tmp_path, driver, library):
    # The original fragments remain available for future edits; this test only
    # rejects the claimed current writer -> reader -> result relationship.
    result = python_consumer_ports(*example(tmp_path, driver=driver, library=library))
    assert (0, 1) not in pair_keys(result)
    assert (1, 0) not in pair_keys(result)


def test_reassigned_helper_argv_does_not_inherit_the_callers_literal_command(tmp_path):
    runtime = RUNTIME.replace('        process = subprocess.Popen(',
        '        cmdlist = ["different-command", "-"]\n        process = subprocess.Popen(')
    data = example(tmp_path, cli_test=True, runtime=runtime)
    launches = python_launch_requests(data[0], data[3])
    assert ['fixture-read', '-'] not in [request['argv'] for request in launches['requests']]
    result = python_consumer_ports(*data)
    assert (1, 2) not in pair_keys(result)
    assert (2, 1) not in pair_keys(result)


@pytest.mark.parametrize('replacement', [
    'deferred = (x for unused in [] for x in (scanner.scan(),))\n',
    'try:\n    raise ValueError()\nexcept ValueError:\n    pass\nelse:\n    scanner.scan()\n',
    'for unused in [1]:\n    break\nelse:\n    scanner.scan()\n',
], ids=['deferred-inner-generator', 'try-else-skipped', 'loop-else-skipped'])
def test_nonactivated_consumer_does_not_establish_a_postconsume_observation(tmp_path, replacement):
    driver = DRIVER.replace('scanner.scan()\n', replacement)
    result = python_consumer_ports(*example(tmp_path, driver=driver))
    assert (0, 1) not in pair_keys(result)
    assert (1, 0) not in pair_keys(result)


def test_real_file_writer_stream_reader_and_result_observer_form_one_port(tmp_path):
    data = example(tmp_path)
    programs, _, _, sources, _, _ = data
    executed = subprocess.run([sys.executable, sources['driver']['path']], cwd=tmp_path,
                              check=True, capture_output=True, text=True)
    assert executed.stdout == 'item = 1\n'
    executed_input = subprocess.run([sys.executable, '-m', 'fixturelib', sources['input']['path']],
                                    cwd=tmp_path, check=True, capture_output=True, text=True)
    assert executed_input.stdout == 'item = 2\n'
    original_programs = copy.deepcopy(programs)
    result = python_consumer_ports(*data)
    assert programs == original_programs
    assert {(0, 1), (1, 0)} <= pair_keys(result)
    driver, = projected_rows(result, 0)
    donor, = projected_rows(result, 1)
    slot = driver['receipt']['canonical_stream_slot']
    assert slot['formal']['text'] == 'stream'
    assert slot['slot'] == 'arg1:stream_bytes'
    assert 'stream.read()' in slot['stream_reader'][0]['text']
    assert 'self.consume(filename, stream)' in slot['stream_call']['text']
    assert driver['targets'] == ('fixturelib.core.Scanner',)
    assert not donor['targets']
    assert driver['receipt']['payload']['text'] == 'item = 1\n'
    assert driver['receipt']['observation_sources'][0]['kind'] == 'print'
    assert driver['receipt']['source_edge_credit'] is False
    assert driver['receipt']['dynamic_execution_claim'] is False


def test_literal_stdin_helper_and_decoded_stdout_belong_to_the_same_launch(tmp_path):
    data = example(tmp_path, cli_test=True)
    env = {**os.environ, 'PATH': str(tmp_path / 'bin') + os.pathsep + os.environ['PATH'],
           'PYTHONPATH': str(tmp_path)}
    ran = subprocess.run([sys.executable, str(tmp_path / 'runtime.py')], cwd=tmp_path,
                         env=env, check=True, capture_output=True, text=True)
    assert 'OK' in ran.stderr
    result = python_consumer_ports(*data)
    assert (1, 2) in pair_keys(result)
    donor, = projected_rows(result, 1)
    cli, = projected_rows(result, 2)
    assert not donor['targets'] and cli['targets'] == ('fixturelib.core.Scanner',)
    assert cli['receipt']['payload'] is None
    observed, = cli['receipt']['observation_sources']
    assert observed['kind'] == 'assertIn'
    assert 'process.communicate()' in observed['communicate']['text']
    assert 'stdout.decode("utf-8")' in observed['decoder']['text']
    assert 'retcode, output' in observed['caller_assignment']['text']
    assert cli['receipt']['consumer_input']['resource_content'].startswith('unknown')
    assert cli['receipt']['dynamic_execution_claim'] is False


def test_different_receivers_do_not_join_load_to_another_scanners_run(tmp_path):
    driver = DRIVER.replace('scanner = Scanner()', 'first = Scanner()\nsecond = Scanner()')
    driver = driver.replace('scanner.load(', 'first.load(').replace('scanner.scan()', 'second.scan()')
    driver = driver.replace('scanner.results', 'second.results')
    result = python_consumer_ports(*example(tmp_path, driver=driver))
    assert projected_rows(result, 0) == []
    assert (0, 1) not in pair_keys(result) and (1, 0) not in pair_keys(result)


def test_same_input_and_an_unknown_observer_do_not_create_a_contrast(tmp_path):
    result = python_consumer_ports(*example(tmp_path, input_text='item = 1\n'))
    driver, = projected_rows(result, 0)
    donor, = projected_rows(result, 1)
    assert driver['receipt']['observation_sources']
    assert donor['receipt']['observation_sources'] == []
    assert not donor['targets']
    assert (0, 1) not in pair_keys(result) and (1, 0) not in pair_keys(result)


def test_missing_console_source_stays_unknown_without_library_name_guessing(tmp_path):
    data = example(tmp_path, cli_test=True)
    sources, submitted = data[3], data[4]
    omitted = sources.pop('console_entry')
    submitted.pop(omitted['path'])
    result = python_consumer_ports(*data)
    assert (1, 2) not in pair_keys(result)
    assert projected_rows(result, 2) == []
    assert any(issue.get('reason') == 'console_entry_source_missing' for issue in result['unresolved'])


def test_metadata_only_rows_cannot_add_a_transfer_cell(tmp_path):
    programs, analyses, original, sources, submitted, executions = example(tmp_path)
    result = python_consumer_ports(programs, analyses, original, sources, submitted, executions)
    pair, = [pair for pair in result['candidate_pairs'] if (pair['a'], pair['b']) == (0, 1)]
    empty = copy.deepcopy(result['projection'])
    for operations in empty['programs']:
        for api, rows in operations.items():
            for row in rows:
                slot = row['receipt']['canonical_stream_slot']['slot']
                row['ports'] = ((slot, ()), ('invocation', (('operation', api),)))
    merged = merge_execution_input_projection(copy.deepcopy(original), empty)
    ranked = rank_uniform_materials(programs, [0], [pair], merged, relation_unit='context_pair', budget=1)
    assert ranked['summary']['zero_addition_AB'] == 1
    assert ranked['summary']['candidate_AB'] == 0
    baseline = rank_uniform_materials(programs, [0], [], original, relation_unit='context_pair', budget=1)
    assert ranked['summary']['relation_cells'] == baseline['summary']['relation_cells']
    assert ranked['summary']['target_ports'] == baseline['summary']['target_ports']
    assert ranked['summary']['objective'] == baseline['summary']['objective']


def test_launch_requests_follow_the_invoked_helper_before_console_recovery(tmp_path):
    programs, _, _, sources, _, _ = example(tmp_path, cli_test=True)
    console = sources.pop('console_entry')
    assert Path(console['path']).is_file()
    result = python_launch_requests(programs, sources)
    request, = result['requests']
    assert request['program'] == 'runtime'
    assert request['argv'] == ['fixture-read', '-']
    assert request['helper']['source'] == 'runtime'
    assert request['subprocess_constructor']['source'] == 'runtime'
    for key in ['argv_call', 'helper', 'subprocess_constructor']:
        receipt = request[key]
        start, end = receipt['range']
        original = sources[receipt['source']]
        assert receipt['sha256'] == original['sha256']
        assert receipt['text'] == original['text'].encode()[start:end].decode()

    uninvoked = RUNTIME.replace('retcode, output = self.invoke(["fixture-read", "-"], infile)',
                                'retcode, output = 0, "item = 2"')
    sources['runtime'] = source(sources['runtime']['path'], uninvoked)
    programs[-1] = material('runtime', sources['runtime'], kind='repository_test',
                            name='Runtime::test_stream', body_range=function_range(uninvoked, 'test_stream'))
    assert python_launch_requests(programs, sources)['requests'] == []


def test_stdio_observation_does_not_cross_a_reassigned_process_receiver(tmp_path):
    runtime = RUNTIME.replace('stdout, stderr = process.communicate()',
        'process = subprocess.Popen(["/bin/echo", "unrelated"], stdout=subprocess.PIPE)\n'
        '        stdout, stderr = process.communicate()')
    data = example(tmp_path, cli_test=True, runtime=runtime)
    env = {**os.environ, 'PATH': str(tmp_path / 'bin') + os.pathsep + os.environ['PATH'],
           'PYTHONPATH': str(tmp_path)}
    ran = subprocess.run([sys.executable, str(tmp_path / 'runtime.py')], cwd=tmp_path,
                         env=env, capture_output=True, text=True)
    assert ran.returncode == 1 and 'unrelated' in ran.stderr
    result = python_consumer_ports(*data)
    assert projected_rows(result, 2) == []
    assert (1, 2) not in pair_keys(result)
    assert any(issue.get('reason') == 'Popen_receiver_reassigned' for issue in result['unresolved'])


def test_cli_constructor_reassignment_does_not_keep_the_old_consumer(tmp_path):
    different = LIBRARY.replace('class Scanner:', 'class Different:').replace(
        'self.results.append(stream.read().decode("utf-8").strip())',
        'self.results.append("different:" + stream.read().decode("utf-8").strip())')
    cli = CLI.replace('from fixturelib.core import Scanner', 'from fixturelib.core import Scanner, Different')
    cli = cli.replace('scanner = Scanner()', 'scanner = Scanner()\n    scanner = Different()')
    data = example(tmp_path, library=LIBRARY + '\n' + different, cli=cli)
    ran = subprocess.run([sys.executable, '-m', 'fixturelib', data[3]['input']['path']],
                         cwd=tmp_path, check=True, capture_output=True, text=True)
    assert ran.stdout == 'different:item = 2\n'
    result = python_consumer_ports(*data)
    assert (0, 1) not in pair_keys(result) and (1, 0) not in pair_keys(result)
    assert any(issue.get('reason') == 'CLI_receiver_reassigned' for issue in result['unresolved'])


def test_unused_nested_cli_body_does_not_establish_a_scanner_consumer(tmp_path):
    start = CLI.index('    scanner = Scanner()')
    body = ''.join('    ' + line for line in CLI[start:].splitlines(keepends=True))
    cli = CLI[:start] + '    def unused():\n' + body
    cli += '    with open(args.sources[0], "rb") as direct_input:\n        direct_input.read()\n'
    data = example(tmp_path, cli=cli)
    result = python_consumer_ports(*data)
    assert (0, 1) not in pair_keys(result) and (1, 0) not in pair_keys(result)
    assert any(issue.get('reason') == 'CLI_consumer_state_protocol_not_bound' for issue in result['unresolved'])


def test_repeated_exact_input_executions_keep_receipts_but_not_duplicate_pairs(tmp_path):
    data = example(tmp_path)
    programs, _, _, _, _, executions = data
    programs[1]['execution_refs'].append('scan_again')
    executions['scan_again'] = copy.deepcopy(executions['scan'])
    executions['scan_again']['action'] = 'scan_again_action'
    executions['scan_again']['input_bindings'][0]['read_events'] = ['file-read-again']
    result = python_consumer_ports(*data)
    input_rows = projected_rows(result, 1)
    assert {row['receipt']['consumer_input']['execution'] for row in input_rows} == {'scan', 'scan_again'}
    assert len(input_rows) == 2
    assert len({row['api'] for row in input_rows}) == 1
    pairs = {(pair['a'], pair['b']): pair for pair in result['candidate_pairs']}
    assert {(0, 1), (1, 0)} <= pairs.keys()
    assert len(pairs) == len(result['candidate_pairs'])
    for key in [(0, 1), (1, 0)]:
        assert len(pairs[key]['common']) == len(set(pairs[key]['common'])) == 1
