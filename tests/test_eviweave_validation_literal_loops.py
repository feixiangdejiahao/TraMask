"""Finite source-edit loops retain each real file's guard/write identity."""
import ast
import subprocess
import sys

import pytest

from eviweave.validation_materials import _python_edit_guards, validation_candidates


EDIT_LOOP = '''import re
rows = [('first', ('1', '3')), ('second', ('2', '4'))]
for [name, (old, new)] in rows:
    path = f'{name}.py'
    text = open(path).read()
    pattern = re.compile(f'value = {old}')
    text, count = pattern.subn(f'value = {new}', text)
    assert count == 1
    open(path, 'w').write(text)
'''


def real_script(tmp_path, body, *, eligible, files=None, env=None):
    for path, text in {'first.py': 'value = 1\n', 'second.py': 'value = 2\n',
                       **(files or {})}.items():
        (tmp_path / path).write_text(text)
    path = tmp_path / 'edit.py'
    path.write_text(body)
    subprocess.run([sys.executable, '-B', str(path)], cwd=tmp_path, env=env,
                   check=True, capture_output=True, text=True)
    assert _python_edit_guards(ast.parse(body)) is not eligible
    source = {'id': 'executed', 'path': str(path), 'raw': path.read_bytes(), 'initial': None,
              'kind': 'collected_version', 'creator': 's1', 'authored': True,
              'writes_code': True, 'consumed_actions': ['s1'], 'runner_actions': []}
    result = validation_candidates([source], [{'id': 's1', 'command': f'{sys.executable} -B {path}'}], {})
    assert bool(result['candidates']) is eligible
    if not eligible:
        assert result['issues'] == [{'source': 'executed', 'reason': 'editor_supplies_validation_code'}]
    return tmp_path


def test_two_real_paths_tuple_list_bindings_fstrings_and_regex_subn_are_an_editor(tmp_path):
    real_script(tmp_path, EDIT_LOOP, eligible=False)
    assert [(tmp_path / path).read_text() for path in ['first.py', 'second.py']] == [
        'value = 3\n', 'value = 4\n']


@pytest.mark.parametrize('check', [
    'assert api.operation() == 7',
    'subprocess.run([sys.executable, "-B", "verify.py"], check=True)',
    'assert open(path).read() == text',
])
def test_real_validation_inside_literal_loop_stays_eligible(tmp_path, check):
    body = 'import api, subprocess, sys\n' + EDIT_LOOP + '    ' + check + '\n'
    real_script(tmp_path, body, eligible=True, files={
        'api.py': 'def operation():\n    return 7\n',
        'verify.py': 'from pathlib import Path\nassert "value = " in Path("first.py").read_text()\n',
    })


def test_guard_for_another_file_is_not_proved_by_this_files_write(tmp_path):
    body = '''for path, other in [('first.py', 'second.py')]:
    text = open(path).read()
    assert 'value = 2' in open(other).read()
    text = text.replace('1', '3')
    open(path, 'w').write(text)
'''
    real_script(tmp_path, body, eligible=True)


def test_same_path_second_version_assertion_keeps_postwrite_policy(tmp_path):
    body = '''for path, old, new in [('first.py', '1', '3'), ('first.py', '3', '5')]:
    text = open(path).read()
    assert old in text
    text = text.replace(old, new)
    open(path, 'w').write(text)
'''
    real_script(tmp_path, body, eligible=True)
    assert (tmp_path / 'first.py').read_text() == 'value = 5\n'


def test_source_text_line_loop_keeps_its_existing_editor_role(tmp_path):
    body = '''path = 'first.py'
lines = open(path).readlines()
updated = []
for line in lines:
    updated.append(line.replace('1', '3'))
open(path, 'w').writelines(updated)
'''
    real_script(tmp_path, body, eligible=False)


def test_unknown_iteration_and_mutated_literal_iteration_stay_eligible(tmp_path):
    body = '''import sys
paths = sys.argv[1:] or ['first.py']
for path in paths:
    text = open(path).read()
    open(path, 'w').write(text.replace('1', '3'))
'''
    real_script(tmp_path, body, eligible=True)
    body = '''paths = ['first.py']
alias = paths
alias.append('second.py')
for path in paths:
    text = open(path).read()
    open(path, 'w').write(text.replace('value', 'number'))
'''
    real_script(tmp_path, body, eligible=True)


def test_empty_literal_loop_does_not_supply_a_possible_source_write(tmp_path):
    body = '''for path in []:
    text = open(path).read()
    open(path, 'w').write(text.replace('1', '3'))
'''
    real_script(tmp_path, body, eligible=True)
    assert (tmp_path / 'first.py').read_text() == 'value = 1\n'
