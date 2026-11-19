from pathlib import Path
import shlex

import pytest

from eviweave.validation_materials import validation_candidates
from eviweave.validation_programs import recover_validation_programs


def source(body):
    return {'id': 'script', 'path': '<inline>.py', 'raw': body.encode(),
            'initial': None, 'kind': 'inline_script', 'creator': 's1',
            'authored': True, 'writes_code': False,
            'consumed_actions': ['s1'], 'runner_actions': []}


def candidates(body):
    return validation_candidates([source(body)],
                                 [{'id': 's1', 'command': 'python -c ' + shlex.quote(body)}], {})


def test_recorded_line_splice_editor_is_requalified_without_dropping_its_source():
    body = (Path(__file__).parent / 'fixtures/source_editor_line_splice.py').read_text()
    data = source(body)
    assert candidates(body)['candidates'] == []
    carrier = {'id': 'old-carrier', 'source': data['id'], 'name': '<program>',
               'kind': 'direct_script', 'start': 0, 'end': len(data['raw']),
               'execution_actions': ['s1']}
    sources = {data['id']: {'path': data['path'], 'raw': data['raw']}}
    result = recover_validation_programs([carrier], sources)
    assert result['programs'] == []
    assert result['excluded'] == [{'carrier': 'old-carrier', 'source': 'script',
                                   'reason': 'source_editor_not_validation'}]
    assert sources['script']['raw'] == body.encode()


@pytest.mark.parametrize('scan', [
    'i=0\nwhile i < len(lines):\n    out.append(lines[i])\n    i += 1\n',
    'for line in lines:\n    out.extend([line])\n',
])
def test_line_builder_edits_a_real_file_and_is_not_a_validation(tmp_path, monkeypatch, scan):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 1\n')
    body = ("path='module.py'\nlines=open(path).read().splitlines(True)\nout=[]\n" + scan
            + "text=''.join(out)\nassert 'value = 1' in text\n"
            + "open(path,'w').write(text.replace('value = 1','value = 2'))\n")
    exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == 'value = 2\n'
    assert candidates(body)['candidates'] == []


@pytest.mark.parametrize('validation', [
    'assert api.operation() == 1\n',
    "subprocess.run(['pytest'], check=True)\n",
    "assert 'value = 2' in open(path).read()\n",
])
def test_line_editor_with_execution_or_postwrite_validation_stays_eligible(validation):
    body = ("path='module.py'\nlines=open(path).read().splitlines(True)\nout=[]\n"
            "for line in lines:\n    out.append(line)\n"
            "text=''.join(out)\nassert 'value = 1' in text\n"
            "open(path,'w').write(text.replace('value = 1','value = 2'))\n" + validation)
    assert [row['kind'] for row in candidates(body)['candidates']] == ['direct_script']


def test_marker_index_guard_only_edits_the_source_section():
    body = ("src=open('test_edge.py').read()\nstart=src.find('# first')\nend=src.find('# second')\n"
            "if start != -1 and end != -1:\n    src=src[:start]+src[end:]\n"
            "    open('test_edge.py','w').write(src)\n    print('trimmed')\n"
            "else:\n    print('markers not found', start, end)\n")
    assert candidates(body)['candidates'] == []


def test_declared_behavior_test_is_preserved_in_source_with_an_editor_loop():
    body = ("path='module.py'\nlines=open(path).read().splitlines(True)\nout=[]\n"
            "for line in lines:\n    out.append(line)\n"
            "open(path,'w').write(''.join(out))\n"
            "def test_behavior():\n    assert api.operation() == 1\n")
    rows = candidates(body)['candidates']
    assert [(row['kind'], row['name']) for row in rows] == [('formal_test', 'test_behavior')]


def test_readlines_in_place_replacement_and_writelines_is_an_editor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 1\n')
    body = ("path='module.py'\nwith open(path) as stream:\n    lines=stream.readlines()\n"
            "for i,line in enumerate(lines):\n    if 'value = 1' in line:\n"
            "        print('found',i)\n        lines[i]=line.replace('1','2')\n        break\n"
            "with open(path,'w') as stream:\n    stream.writelines(lines)\nprint('done')\n")
    exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == 'value = 2\n'
    assert candidates(body)['candidates'] == []


def test_filtered_readlines_is_an_edit_but_postwrite_check_is_validation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('# remove\nvalue = 2\n')
    body = ("path='module.py'\nwith open(path) as stream:\n    lines=stream.readlines()\n"
            "out=[line for line in lines if not line.startswith('#')]\n"
            "with open(path,'w') as stream:\n    stream.writelines(out)\n")
    exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == 'value = 2\n'
    assert candidates(body)['candidates'] == []
    assert candidates(body + "assert open(path).read() == 'value = 2\\n'\n")['candidates']


def test_readlines_without_edit_still_counts_as_an_observation():
    body = "with open('result.txt') as stream:\n    lines=stream.readlines()\nprint(lines)\n"
    assert candidates(body)['candidates']


def test_source_scan_failure_exit_is_an_edit_guard(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 1\n')
    body = ("path='module.py'\nlines=open(path).readlines()\n"
            "for i,line in enumerate(lines):\n    if 'value' in line:\n"
            "        lines[i]='value = 2\\n'\n        break\n"
            "else:\n    raise SystemExit('source marker missing')\n"
            "open(path,'w').writelines(lines)\n")
    exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == 'value = 2\n'
    assert candidates(body)['candidates'] == []
    path.write_text('# no marker\n')
    with pytest.raises(SystemExit, match='source marker missing'):
        exec(compile(body, '<editor>', 'exec'), {})
    assert path.read_text() == '# no marker\n'


def test_failure_exit_after_source_write_remains_a_validation_candidate():
    body = ("path='module.py'\nsrc=open(path).read()\n"
            "open(path,'w').write(src.replace('1','2'))\n"
            "if '2' not in open(path).read():\n    raise AssertionError('write failed')\n")
    assert candidates(body)['candidates']


def test_shadowed_editor_builtin_with_validation_is_not_excluded(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'module.py'
    path.write_text('value = 1\n')
    body = ("import builtins\npath='module.py'\n"
            "def enumerate(lines):\n    assert sum([1,2]) == 3\n"
            "    print('validated')\n    return builtins.enumerate(lines)\n"
            "lines=open(path).readlines()\nfor i,line in enumerate(lines):\n"
            "    lines[i]=line.replace('1','2')\nopen(path,'w').writelines(lines)\n")
    exec(compile(body, '<mixed-script>', 'exec'), {})
    assert 'validated' in capsys.readouterr().out
    assert path.read_text() == 'value = 2\n'
    assert candidates(body)['candidates']


def test_shadowed_failure_constructor_is_not_treated_as_editor_exit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'module.py').write_text('value = 1\n')
    body = ("def SystemExit(message):\n    assert sum([1,2]) == 4\n    return RuntimeError(message)\n"
            "path='module.py'\nlines=open(path).readlines()\n"
            "if 'missing' not in lines:\n    raise SystemExit('marker')\n"
            "lines[0]='value = 2\\n'\nopen(path,'w').writelines(lines)\n")
    with pytest.raises(AssertionError):
        exec(compile(body, '<mixed-script>', 'exec'), {})
    assert candidates(body)['candidates']
