"""Real Python source roles and small file edits without trajectory tracing."""
import ast
import shlex
import sys

import pytest

from eviweave.anchors import parse_source
from eviweave.validation_materials import _editor_only, _python_write_targets, validation_candidates


def source(body):
    return {'id': 'script', 'path': '<inline>.py', 'raw': body.encode(),
            'initial': None, 'kind': 'inline_script', 'creator': 's1',
            'authored': True, 'writes_code': True,
            'consumed_actions': ['s1'], 'runner_actions': []}


def candidates(body):
    return validation_candidates([source(body)],
                                 [{'id': 's1', 'command': 'python -c ' + shlex.quote(body)}], {})


@pytest.mark.parametrize('conditional', [False, True])
@pytest.mark.parametrize('filename', ['module.py', 'guide.md', 'manual.1', 'settings.toml', 'README'])
def test_with_open_source_edits_are_editors_and_execute_the_named_edit(tmp_path, monkeypatch, conditional, filename):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / filename
    path.write_text('value = 1\n')
    body = f"path={filename!r}\nwith open(path) as f:\n    src=f.read()\nold='value = 1'\nnew='value = 2'\n"
    if conditional:
        body += ("if old not in src:\n    print('missing')\nelse:\n"
                 "    src=src.replace(old,new)\n    with open(path,'w') as f:\n        f.write(src)\n")
    else:
        body += ("assert old in src\nsrc=src.replace(old,new)\n"
                 "with open(path,'w') as f:\n    f.write(src)\n")
    exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == 'value = 2\n'
    result = candidates(body)
    assert result['candidates'] == []
    assert result['issues'] == [{'source': 'script', 'reason': 'editor_supplies_validation_code'}]
    expected_targets = set() if conditional else {str(path)}
    assert _python_write_targets(ast.parse(body), str(tmp_path)) == expected_targets


@pytest.mark.parametrize('check', [
    'assert api.operation() == 1\n',
    "subprocess.run(['pytest'], check=True)\n",
    "with open(path) as f:\n    assert 'value = 2' in f.read()\n",
])
def test_editor_with_project_execution_or_postwrite_assert_remains_validation(check):
    body = ("path='module.py'\nwith open(path) as f:\n    src=f.read()\n"
            "src=src.replace('value = 1','value = 2')\n"
            "with open(path,'w') as f:\n    f.write(src)\n" + check)
    assert [row['kind'] for row in candidates(body)['candidates']] == ['direct_script']


@pytest.mark.parametrize('statement', [
    "if False:\n    with open(path,'w') as f:\n        f.write('value = 2')\n",
    "for _ in []:\n    with open(path,'w') as f:\n        f.write('value = 2')\n",
    "def write():\n    with open(path,'w') as f:\n        f.write('value = 2')\n",
])
def test_potential_branch_loop_or_function_writes_do_not_establish_authorship(statement):
    assert _python_write_targets(ast.parse("path='module.py'\n" + statement), '/app') == set()


def test_branch_path_alias_does_not_leak_to_another_branch_or_after_the_guard():
    body = ("path='first.py'\nsrc=open(path).read()\n"
            "if 'old' in src:\n    path='other.py'\n"
            "else:\n    open(path,'w').write(src.replace('old','new'))\n"
            "assert 'old' in src\nopen(path,'w').write(src.replace('old','new'))\n")
    # The later assertion follows a possible write to first.py, so it keeps
    # this program eligible; the other branch's local path cannot hide that.
    assert not _editor_only(source(body), parse_source('<inline>.py', body.encode()))


def test_python_guarded_editor_role_needs_no_observed_write_metadata(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 9\n')
    body = ("path='module.py'\nwith open(path) as f:\n    src=f.read()\n"
            "old='value = 1'\nif old not in src:\n    print('missing')\nelse:\n"
            "    with open(path,'w') as f:\n        f.write(src.replace(old,'value = 2'))\n")
    exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == 'value = 9\n'
    raw_source = {'path': '<inline>.py', 'raw': body.encode()}
    assert _editor_only(raw_source, parse_source(raw_source['path'], raw_source['raw']))
    assert _python_write_targets(ast.parse(body), str(tmp_path)) == set()


def test_non_python_editor_keeps_observed_write_requirement():
    body = b"open('module.js').write('value = 1');"
    assert not _editor_only({'path': 'editor.js', 'raw': body, 'writes_code': False},
                            parse_source('editor.js', body))


def test_transformed_text_preview_is_editor_without_writing_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'settings.toml'
    path.write_text('value = 1\n')
    body = ("path='settings.toml'\nsrc=open(path).read()\nassert 'value = 1' in src\n"
            "src=src.replace('value = 1','value = 2')\nprint(src)\n")
    exec(compile(body, '<preview>', 'exec'), {})
    assert capsys.readouterr().out == 'value = 2\n\n'
    assert path.read_text() == 'value = 1\n'
    assert candidates(body)['candidates'] == []


@pytest.mark.parametrize('observation', ['print(src)', 'print(len(src))', 'print(src[:5])'])
def test_text_read_or_derived_preview_observation_is_not_automatically_an_editor(observation):
    transform = '' if observation == 'print(src)' else "src=src.replace('old','new')\n"
    body = "src=open('settings.toml').read()\n" + transform + observation + '\n'
    assert [row['kind'] for row in candidates(body)['candidates']] == ['direct_script']


@pytest.mark.parametrize('observation', [
    "assert 'value = 2' in open(path).read()\n",
    "import subprocess\nsubprocess.run([interpreter, '-c', \"from pathlib import Path; assert 'value = 2' in Path('guide.md').read_text()\"], check=True)\n",
])
def test_document_edit_with_actual_postwrite_observation_remains_validation(tmp_path, monkeypatch, observation):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'guide.md'
    path.write_text('value = 1\n')
    body = ("path='guide.md'\nsrc=open(path).read()\nassert 'value = 1' in src\n"
            "src=src.replace('value = 1','value = 2')\nopen(path,'w').write(src)\n" + observation)
    exec(compile(body, '<edit-and-validate>', 'exec'), {'interpreter': sys.executable})
    assert path.read_text() == 'value = 2\n'
    assert [row['kind'] for row in candidates(body)['candidates']] == ['direct_script']


@pytest.mark.parametrize('setup,transform', [
    ('import re\npattern=re.compile(r"value = 1")\n', 'src,n=pattern.subn("value = 2", src, count=1)\n'),
    ('import re as regex\n', 'src,n=regex.subn(r"value = 1", "value = 2", src, count=1)\n'),
    ('from re import compile as build\npattern=build(r"value = 1")\n', 'src,n=pattern.subn("value = 2", src)\n'),
    ('from re import subn as rewrite\n', 'src,n=rewrite(r"value = 1", "value = 2", src)\n'),
    ('import re\ncompile_pattern=re.compile\nre=None\npattern=compile_pattern(r"value = 1")\n',
     'src,n=pattern.subn("value = 2", src)\n'),
])
def test_qualified_regex_editor_changes_real_text_and_keeps_count_as_guard(tmp_path, monkeypatch, capsys, setup, transform):
    monkeypatch.chdir(tmp_path)
    path=tmp_path/'module.py'
    path.write_text('value = 1\n')
    body=setup+'path="module.py"\nsrc=open(path).read()\n'+transform+'assert n==1\nprint("replaced:",n)\nopen(path,"w").write(src)\n'
    exec(compile(body,'<regex-editor>','exec'),{})
    assert path.read_text()=='value = 2\n'
    assert capsys.readouterr().out=='replaced: 1\n'
    assert candidates(body)['candidates']==[]


def test_regex_count_print_alone_does_not_claim_a_full_transformed_preview(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path/'module.py').write_text('value = 1\n')
    body='import re\nsrc=open("module.py").read()\nsrc,n=re.subn("1","2",src)\nprint(n)\n'
    exec(compile(body,'<count>','exec'),{})
    assert capsys.readouterr().out=='1\n'
    assert [row['kind'] for row in candidates(body)['candidates']]==['direct_script']


@pytest.mark.parametrize('observation,expected', [
    ('n += 1\nprint(n)\n', '2\n'),
    ('report="count="+str(n)\nprint(report)\n', 'count=1\n'),
    ('import re as src\nprint(src)\n', None),
    ('if "2" in src:\n    import re as src\nprint(src)\n', None),
])
def test_regex_counts_and_rebound_modules_never_become_complete_text_previews(tmp_path, monkeypatch, capsys, observation, expected):
    monkeypatch.chdir(tmp_path)
    (tmp_path/'module.py').write_text('value = 1\n')
    body='import re\nsrc=open("module.py").read()\nsrc,n=re.subn("1","2",src)\n'+observation
    exec(compile(body,'<derived-observation>','exec'),{})
    captured = capsys.readouterr().out
    assert captured == expected if expected is not None else "module 're'" in captured
    assert [row['kind'] for row in candidates(body)['candidates']]==['direct_script']


def test_enumeration_index_observation_does_not_preview_source_text(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path/'module.py').write_text('value = 1\n')
    body=('lines=open("module.py").read().splitlines()\n'
          'for i,line in enumerate(lines):\n    i += 1\n    print(i)\n')
    exec(compile(body,'<line-number>','exec'),{})
    assert capsys.readouterr().out=='1\n'
    assert [row['kind'] for row in candidates(body)['candidates']]==['direct_script']


@pytest.mark.parametrize('body', [
    'open("fixture.txt", "w").write("input value")\n',
    'path="fixture.txt"\nsrc=open(path).read()\nopen(path,"w").write(src)\n',
])
def test_write_alone_does_not_establish_a_source_text_transformation(body):
    assert not _editor_only(source(body), parse_source('<inline>.py', body.encode()))


def test_enumerated_line_builder_with_nested_guards_edits_a_real_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path=tmp_path/'module.rs'
    path.write_text('    handle.cancel();\nkeep\n')
    body=('path="module.rs"\nsrc=open(path).read()\nlines=src.split("\\n")\nout=[]\n'
          'for index,line in enumerate(lines):\n'
          '    stripped=line.strip()\n'
          '    if stripped=="handle.cancel();":\n'
          '        if line.startswith("    "):\n'
          '            indent=line[:len(line)-len(line.lstrip())]\n'
          '            out.append(f"{indent}let _ = {line.strip()}")\n'
          '            continue\n'
          '    out.append(line)\n'
          'src="\\n".join(out)\nopen(path,"w").write(src)\n')
    exec(compile(body,'<line-editor>','exec'),{})
    assert path.read_text()=='    let _ = handle.cancel();\nkeep\n'
    assert candidates(body)['candidates']==[]


@pytest.mark.parametrize('setup,transform', [
    ('import editing_api_probe as re\n', 'pattern=re.compile("1")\nsrc,n=pattern.subn("2",src)\n'),
    ('from editing_api_probe import compile as build\n', 'pattern=build("1")\nsrc,n=pattern.subn("2",src)\n'),
    ('import editing_api_probe as api\n', 'src=api.sub("1","2",src)\n'),
    ('import re\nimport editing_api_probe as api\nre=api\n', 'src=re.sub("1","2",src)\n'),
    ('import re\nimport editing_api_probe as api\n', 'if "1" in src:\n    re=api\nsrc=re.sub("1","2",src)\n'),
])
def test_project_compile_or_sub_is_not_a_standard_library_text_editor(tmp_path, monkeypatch, setup, transform):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path/'editing_api_probe.py').write_text('import re\ncompile=re.compile\nsub=re.sub\n')
    path=tmp_path/'module.py'
    path.write_text('value = 1\n')
    body=setup+'path="module.py"\nsrc=open(path).read()\n'+transform+'open(path,"w").write(src)\n'
    exec(compile(body,'<project-operation>','exec'),{})
    assert path.read_text()=='value = 2\n'
    assert [row['kind'] for row in candidates(body)['candidates']]==['direct_script']


@pytest.mark.parametrize('observation', [
    'assert "value = 2" in open(path).read()\n',
    'import subprocess\nsubprocess.run([interpreter,"-c","assert 1+1 == 2"],check=True)\n',
])
def test_regex_edit_plus_real_postwrite_or_process_validation_remains_eligible(tmp_path, monkeypatch, observation):
    monkeypatch.chdir(tmp_path)
    path=tmp_path/'module.py'
    path.write_text('value = 1\n')
    body=('import re\npath="module.py"\nsrc=open(path).read()\npattern=re.compile("1")\n'
          'src,n=pattern.subn("2",src)\nassert n==1\nopen(path,"w").write(src)\n'+observation)
    exec(compile(body,'<edit-and-check>','exec'),{'interpreter':sys.executable})
    assert path.read_text()=='value = 2\n'
    assert [row['kind'] for row in candidates(body)['candidates']]==['direct_script']


@pytest.mark.parametrize('helper', [
    ("def rewrite(old, new, count=1):\n"
     "    global src\n"
     "    assert old in src, f'NOT FOUND: {old[:120]!r}'\n"
     "    src = src.replace(old, new, count)\n"
     "rewrite('value = 1', 'value = 2')\n"
     "rewrite('value = 2', 'value = 3', count=1)\n"
     "open(path, 'w').write(src)\n"),
    ("def rewrite(text, target, old, new):\n"
     "    assert old in text\n"
     "    text = text.replace(old, new)\n"
     "    open(target, 'w').write(text)\n"
     "rewrite(src, path, 'value = 1', 'value = 3')\n"),
])
def test_called_local_source_edit_helper_keeps_guard_and_transform_origins(tmp_path, monkeypatch, helper):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 1\n')
    body = "path = 'module.py'\nsrc = open(path).read()\n" + helper
    exec(compile(body, '<helper-editor>', 'exec'), {})
    assert path.read_text() == 'value = 3\n'
    result = candidates(body)
    assert result['candidates'] == []
    assert result['issues'] == [{'source': 'script', 'reason': 'editor_supplies_validation_code'}]


@pytest.mark.parametrize('check', [
    "assert 'value = 2' in open(path).read()\n",
    "assert 'value = 2' in src\n",
    "import subprocess\nsubprocess.run([interpreter, '-c', 'assert 2 + 2 == 4'], check=True)\n",
])
def test_called_local_validation_helper_after_write_uses_call_order(tmp_path, monkeypatch, check):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 1\n')
    body = ("path = 'module.py'\nsrc = open(path).read()\n"
            "def rewrite(old, new):\n    global src\n    assert old in src\n"
            "    src = src.replace(old, new)\n"
            "def verify():\n" + ''.join('    ' + line for line in check.splitlines(keepends=True))
            + "rewrite('value = 1', 'value = 2')\nopen(path, 'w').write(src)\nverify()\n")
    exec(compile(body, '<helper-edit-and-check>', 'exec'), {'interpreter': sys.executable})
    assert path.read_text() == 'value = 2\n'
    assert [row['kind'] for row in candidates(body)['candidates']] == ['direct_script']


def test_local_helper_project_behavior_assert_is_not_an_edit_guard(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / 'helper_admission_probe.py').write_text('def operation():\n    return 7\n')
    (tmp_path / 'module.py').write_text('value = 1\n')
    body = ("import helper_admission_probe\npath = 'module.py'\nsrc = open(path).read()\n"
            "def rewrite(old, new):\n    global src\n    assert old in src\n"
            "    assert helper_admission_probe.operation() == 7\n"
            "    src = src.replace(old, new)\n"
            "rewrite('value = 1', 'value = 2')\nopen(path, 'w').write(src)\n")
    exec(compile(body, '<helper-behavior-check>', 'exec'), {})
    assert [row['kind'] for row in candidates(body)['candidates']] == ['direct_script']


@pytest.mark.parametrize('post_check', [False, True])
def test_source_range_found_by_builtin_iterator_is_editor_until_postwrite_check(tmp_path, monkeypatch, post_check):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.go'
    path.write_text('func old() {}\nfunc keep() {}\n')
    body = (
        "lines = open('module.go').read().split('\\n')\n"
        "start = next(i for i, line in enumerate(lines) if line.startswith('func old('))\n"
        "stop = next(i for i, line in enumerate(lines) if i > start and line.startswith('func keep('))\n"
        "lines[start:stop] = ['func changed() {}']\n"
        "open('module.go', 'w').write('\\n'.join(lines))\n"
    )
    if post_check:
        body += "assert 'func changed()' in open('module.go').read()\n"
    exec(compile(body, '<range-edit>', 'exec'), {})
    assert path.read_text() == 'func changed() {}\nfunc keep() {}\n'
    assert bool(candidates(body)['candidates']) == post_check


@pytest.mark.parametrize('setup,expression', [
    ('from iterator_admission_probe import next\n', 'next(iter([1]))'),
    ('import iterator_admission_probe as api\n', 'api.next(iter([1]))'),
])
def test_project_iterator_call_after_edit_remains_validation(tmp_path, monkeypatch, setup, expression):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / 'iterator_admission_probe.py').write_text('from builtins import next\n')
    (tmp_path / 'module.py').write_text('value = 1\n')
    body = setup + ("src = open('module.py').read().replace('1', '2')\n"
                    "open('module.py', 'w').write(src)\n") + expression + '\n'
    exec(compile(body, '<project-iterator>', 'exec'), {})
    assert candidates(body)['candidates']


@pytest.mark.parametrize('operation', [
    'sorted(lines, key=check)', 'min(lines, key=check)', 'max(lines, key=check)',
    'next(iter(lambda: check(lines[0]), None))',
])
def test_implicit_callback_after_edit_keeps_project_validation(tmp_path, monkeypatch, operation):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'module.py').write_text('value = 1\n')
    body = ("lines = open('module.py').read().splitlines()\n"
            "open('module.py', 'w').write('value = 2\\n')\n"
            "def check(line):\n    assert line == 'value = 2'\n    return line\n" + operation + '\n')
    with pytest.raises(AssertionError):
        exec(compile(body, '<implicit-validation>', 'exec'), {})
    assert (tmp_path / 'module.py').read_text() == 'value = 2\n'
    assert candidates(body)['candidates']
