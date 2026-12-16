"""Carrier selection uses changed code and invocation roles, not gap labels."""
import pytest

from eviweave.validation_materials import changed_ranges, validation_candidates


def source(identity, path, raw, *, initial=None, kind='collected_version', creator=None,
           authored=True, writes_code=False, consumed_actions=(), runner_actions=()):
    return {'id': identity, 'path': path, 'raw': raw.encode(),
            'initial': None if initial is None else initial.encode(), 'kind': kind,
            'creator': creator, 'authored': authored, 'writes_code': writes_code,
            'consumed_actions': list(consumed_actions), 'runner_actions': list(runner_actions)}


def test_rewritten_file_does_not_make_unchanged_stock_test_authored():
    initial = 'def test_stock():\n    assert stock()\n\ndef test_changed():\n    assert old()\n'
    raw = initial.replace('assert old()', 'assert new()')
    data = source('changed', '/app/test_api.py', raw, initial=initial)
    result = validation_candidates([data], [], {})
    assert [r['name'] for r in result['candidates']] == ['test_changed']


def test_custom_check_in_directly_executed_temporary_program():
    raw = 'from api import Client\nc = Client()\ncheck("ready", c.ready)\nprint(c.value)\n'
    data = source('tmp', '/tmp/check_api.py', raw, consumed_actions=['s1_c0'])
    actions = [{'id': 's1_c0', 'command': 'python /tmp/check_api.py'}]
    result = validation_candidates([data], actions, {})
    row, = result['candidates']
    assert row['kind'] == 'direct_script'
    assert row['execution_actions'] == ['s1_c0']
    assert row['end'] == len(raw.encode())


def test_authored_conditional_registrations_keep_unknown_frames_through_recovery():
    import hashlib
    from eviweave.validation_programs import recover_validation_programs

    raw = ('grouping(()=>{const value=7;'
           'it("chosen",()=>verify(value));it("other",()=>verify(99));});')
    data = source('written', '/app/cases.test.js', raw, consumed_actions=['s1'])
    selected = validation_candidates([data], [{'id': 's1', 'command': 'node /app/cases.test.js'}], {})
    candidates = selected['candidates']
    assert [row['kind'] for row in candidates] == ['registration_unknown'] * 2
    assert all(row['execution_actions'] == ['s1'] for row in candidates)
    carriers = [{**row, 'id': str(index)} for index, row in enumerate(candidates)]
    recovered = recover_validation_programs(carriers, {'written': {
        'path': data['path'], 'raw': data['raw']}})
    chosen, other = recovered['programs']
    assert chosen['registration_status'] == other['registration_status'] == 'unknown'
    assert chosen['kind'] == other['kind'] == 'registration_unknown'
    assert chosen['unknown_registration_contexts'] == [{
        'source': 'written', 'path': data['path'],
        'sha256': hashlib.sha256(data['raw']).hexdigest(), 'range': [0, len(data['raw']) - 1]}]
    assert 'const value=7;' in chosen['text'] and 'verify(99)' not in chosen['text']


def test_go_run_probe_is_a_program_not_a_formal_test():
    data = source('probe', '/tmp/probe.go',
                  'package main\nfunc main() { check(parse("x")) }\n', consumed_actions=['s2_c0'])
    result = validation_candidates([data], [{'id': 's2_c0', 'command': 'go run /tmp/probe.go'}], {})
    row, = result['candidates']
    assert row['kind'] == 'direct_script'
    assert row['execution_actions'] == ['s2_c0']


def _collection(tmp_path, sources, command):
    from eviweave.artifacts import read_json, write_json
    from eviweave.blobs import BlobStore
    from eviweave.trajectory import TrajectoryGraph
    from test_eviweave_trajectory import recorded

    _, out, result = recorded(tmp_path, sources, command)
    assert result['returncode'] == 0
    original = out / 'inputs/trajectory.json'
    write_json(original, {'steps': [{'step_id': 1, 'message': '', 'reasoning_content': 'selected source context'}]})
    trajectory = TrajectoryGraph(out / 'trajectory.json')
    texts, material_rows, version_sources = [], [], {}
    store = BlobStore(out / 'blobs')
    for identity, material in trajectory.materials.items():
        if material['kind'] not in {'file', 'code_input'}:
            continue
        raw = store.read(material['sha256'])
        try:
            text = raw.decode()
        except UnicodeDecodeError:
            continue
        reference = str(out / 'trajectory.json') + '#/materials/' + identity
        src_row = {'id': reference, 'path': material['path'], 'raw': raw,
                   'origin': {'source': reference}, 'context': reference, 'kind': 'collected_version',
                   'creators': []}
        texts.append(src_row)
        material_rows.append({'source': reference, 'path': material['path'], 'sha256': material['sha256'],
                              'text': text, 'kind': 'file'})
        version_sources[material['path'], material['sha256']] = reference
    call = tmp_path / 'calls/s1'
    material_rows.extend([
        {'source': str(call / 'command.sh'), 'kind': 'command', 'text': command, 'action_id': 's1'},
        {'source': str(call / 'archived_expected.json') + '#/output', 'kind': 'output',
         'text': 'original-output', 'origin': 'original', 'action_id': 's1'},
        {'source': str(call / 'output.bin'), 'kind': 'output', 'text': (call / 'output.bin').read_text(),
         'origin': 'replay', 'action_id': 's1'},
    ])
    manifest = read_json(out / 'manifest.json')
    return {'manifest_path': str(out / 'manifest.json'), 'manifest': manifest,
            'trajectory': trajectory, 'sources': texts, 'materials': material_rows,
            'actions': [{'id': 's1', 'command': command, 'expected': {'output': 'original-output'}}],
            'version_sources': version_sources}


def test_real_import_and_file_argument_are_not_the_interpreter_entry(tmp_path):
    import hashlib

    data = _collection(tmp_path, {'check.py': 'import api\nimport sys\nprint(api.value, open(sys.argv[1]).read())\n',
                                 'api.py': 'value = 1\n', 'input.py': 'value = 2\n'},
                      'python3 -B check.py input.py')
    graph = data['trajectory']
    sources = []
    for row in data['sources']:
        if row['path'] not in {'/app/check.py', '/app/api.py', '/app/input.py'}:
            continue
        uses = graph.by_source[row['path'], hashlib.sha256(row['raw']).hexdigest()]
        sources.append(source(row['id'], row['path'], row['raw'].decode(),
                              consumed_actions=sorted({graph.events[e]['action'] for e in uses})))
    rows = validation_candidates(sources, data['actions'], {})['candidates']
    assert [(next(s['path'] for s in sources if s['id'] == r['source']), r['kind']) for r in rows] == [
        ('/app/check.py', 'direct_script')]


def test_go_run_arguments_after_program_are_not_compilation_units():
    program = source('program', '/tmp/main.go', 'package main\nfunc main() {}\n', consumed_actions=['s1'])
    argument = source('input', '/tmp/input.go', 'package input\n', consumed_actions=['s1'])
    rows = validation_candidates([program, argument],
                                 [{'id': 's1', 'command': 'go run /tmp/main.go --input /tmp/input.go'}], {})['candidates']
    assert [r['source'] for r in rows] == ['program']


def test_inline_body_is_bound_to_its_own_invocation():
    body = 'print(api())\n'
    data = source('inline', '<inline>.py', body, kind='inline_script', creator='s1', consumed_actions=['s1'])
    actions = [{'id': 's1', 'command': 'python check.py'}]
    assert validation_candidates([data], actions, {})['candidates'] == []


def test_analyzed_test_definition_stays_input_until_independently_executed():
    data = source('input', '/tmp/probe.py', 'def test_example():\n    assert operation()\n',
                  consumed_actions=['s1'])
    actions = [{'id': 's1', 'command': 'python -m bandit /tmp/probe.py'}]
    rows = validation_candidates([data], actions, {'input': ['s1']})['candidates']
    assert [row['kind'] for row in rows] == ['validation_input']
    data['consumed_actions'].append('s2')
    actions.append({'id': 's2', 'command': 'python /tmp/probe.py'})
    assert {row['kind'] for row in validation_candidates([data], actions, {'input': ['s1']})['candidates']} == {
        'formal_test', 'validation_input'}


def test_real_repository_analyzer_binds_file_and_directory_inputs_not_imports(tmp_path):
    import shlex
    import sys
    from pathlib import Path
    from eviweave.validation_materials import _validation_inputs

    main = '''import ast
import sys
from pathlib import Path
from bandit import helper
target = Path(sys.argv[-1])
for path in sorted(target.rglob("*.py")) if target.is_dir() else [target]:
    ast.parse(path.read_text())
print(helper.ready)
'''
    pytest_entry = shlex.quote(str(Path(sys.executable).with_name('pytest')))
    data = _collection(tmp_path, {'bandit/__init__.py': '', 'bandit/__main__.py': main,
                                  'bandit/helper.py': 'ready = True\n',
                                  'inputs/probe.py': 'def test_example():\n    assert True\n'},
                      'python3 -m bandit -f json inputs/probe.py; python3 -m bandit inputs; '
                      + shlex.quote(sys.executable) + ' ' + pytest_entry + ' -q inputs/probe.py')
    graph = data['trajectory']
    consumed, consumers, runner_actions = _validation_inputs(graph, data['version_sources'], set(graph.data['initial']))
    by_id = {s['id']: s for s in data['sources']}
    assert {by_id[s]['path'] for s in consumed} == {'/app/inputs/probe.py'}
    identity, = consumed
    assert len(consumers[identity]) == 2
    assert all(graph.events[e]['argv'][1:3] == ['-m', 'bandit'] for e in consumers[identity])
    assert any('compiled_source_relation' in graph.context(execution)['source_basis'].values()
               for execution in consumers[identity])
    assert runner_actions[identity] == ['s1']
    row = by_id[identity]
    candidate = source(identity, row['path'], row['raw'].decode(), consumed_actions=['s1'],
                       runner_actions=runner_actions[identity])
    assert {r['kind'] for r in validation_candidates([candidate], data['actions'], consumed)['candidates']} == {
        'formal_test', 'validation_input'}


def test_real_external_analyzer_does_not_make_product_source_validation_input(tmp_path):
    import shlex
    from eviweave.validation_materials import _validation_inputs

    external = tmp_path / 'external'
    package = external / 'mypy'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('')
    (package / '__main__.py').write_text('from pathlib import Path\nimport sys\nprint(Path(sys.argv[1]).read_text())\n')
    data = _collection(tmp_path, {'httpx/_models.py': 'def operation():\n    return 1\n'},
                      'PYTHONPATH=' + shlex.quote(str(external)) + ' python3 -m mypy httpx/_models.py')
    graph = data['trajectory']
    consumed, consumers, _ = _validation_inputs(graph, data['version_sources'], set(graph.data['initial']))
    assert consumed == consumers == {}


def test_inline_editor_is_not_the_validation_program_it_writes():
    body = 'from pathlib import Path\nPath("test_new.py").write_text("def test_new():\\n    assert api()\\n")\n'
    editor = source('editor', '<inline>.py', body, kind='inline_script',
                    creator='s1_c0', writes_code=True, consumed_actions=['s1_c0'])
    generated = source('test', '/app/test_new.py', 'def test_new():\n    assert api()\n')
    # Avoid shell interpolation while preserving the exact supplied program.
    import shlex
    actions = [{'id': 's1_c0', 'command': 'python -c ' + shlex.quote(body)}]
    result = validation_candidates([editor, generated], actions, {})
    assert {r['source'] for r in result['candidates']} == {'test'}
    assert any(r['reason'] == 'editor_supplies_validation_code' for r in result['issues'])


def test_consumed_checker_program_keeps_input_role_without_running_its_functions():
    data = source('input', '/app/checkers/testdata/input.go',
                  'package p\n// expect diagnostic\nfunc ValidExample() {}\n')
    result = validation_candidates([data], [], {'input': ['s4_c0']})
    row, = result['candidates']
    assert row['kind'] == 'validation_input'
    assert row['execution_actions'] == ['s4_c0']


def test_unmodified_repository_test_can_supply_material_but_not_be_the_agent_anchor():
    data = source('stock', '/app/test_stock.py', 'def test_stock():\n    assert api()\n', authored=False)
    assert validation_candidates([data], [], {})['candidates'] == []


def test_deleted_body_has_a_real_change_at_the_function_boundary():
    before = b'def test_it():\n    inspect()\n    assert result\n'
    after = b'def test_it():\n    assert result\n'
    ranges = changed_ranges(before, after)
    assert ranges and ranges[0][0] == ranges[0][1]
    row, = validation_candidates([
        source('edited', '/app/test_it.py', after.decode(), initial=before.decode())], [], {})['candidates']
    assert row['name'] == 'test_it'


def test_related_step_text_is_lazy_and_does_not_pull_other_reasoning(tmp_path):
    import json
    from eviweave.history import read_context, read_source_bytes, step_contexts
    path = tmp_path / 'trajectory.json'
    path.write_text(json.dumps({'steps': [
        {'step_id': 4, 'message': '', 'reasoning_content': 'selected setup clue'},
        {'step_id': 5, 'message': 'unrelated message', 'reasoning_content': 'not selected'}]}))
    refs = step_contexts(path, ['s4_c0', 's4_c1'])
    assert len(refs) == 1
    assert read_context(refs[0]) == 'selected setup clue'
    assert read_source_bytes(refs[0]) == b'selected setup clue'


def test_source_printed_only_in_output_keeps_read_only_provenance_and_full_coordinates():
    from eviweave.validation_materials import recorded_source_excerpts
    text = 'func (e *Entry) Info() FileInfo {\n    return e.info\n}\n'
    rows = recorded_source_excerpts([
        {'kind': 'output', 'text': text, 'action_id': 's3_c0',
         'origin': 'original', 'source': '/run/s3_c0/archived_expected.json#/output'},
        {'kind': 'output', 'text': '12 passed', 'action_id': 's4_c0',
         'origin': 'replay', 'source': '/run/s4_c0/output.bin'}])
    row, = rows
    assert row['raw'] == text.encode()
    assert row['kind'] == 'recorded_source_excerpt' and not row['authored']
    assert row['origin']['source'].endswith('archived_expected.json#/output')
    assert row['context']['basis'] == 'original_source_excerpt'


def recorded_collection(tmp_path, sources, command):
    """Adapt a real Git/ptrace collection to the public collection boundary."""
    import subprocess
    from pathlib import Path
    from eviweave.artifacts import read_json, write_json
    from eviweave.validation_materials import collection_sources
    from test_eviweave_trajectory import recorded

    root, out, result = recorded(tmp_path, sources, command, timeout=60)
    assert result['returncode'] == 0 and not result['timed_out']
    (out / 'inputs').mkdir()
    (out / 'inputs/model.patch').write_bytes(subprocess.run(
        ['git', '-C', str(root), 'diff', 'HEAD'], check=True, capture_output=True).stdout)
    write_json(out / 'plan.json', {'action_ids': ['s1']})
    (out / 'runtime').mkdir()
    (out / 'runtime/calls').symlink_to(tmp_path / 'calls', target_is_directory=True)
    manifest = read_json(out / 'manifest.json')
    trajectory = read_json(out / 'trajectory.json')
    manifest['source_versions'] = [
        {'path': info['path'], 'sha256': info['sha256']}
        for info in trajectory['materials'].values()
        if info['kind'] == 'file' and Path(info['path']).suffix in {'.py', '.rs'}
        and (info['path'].startswith('/app/') or info['path'].startswith(str(tmp_path / 'generated') + '/'))]
    manifest['unobserved_source_candidates'] = []
    write_json(out / 'manifest.json', manifest)
    return collection_sources(out / 'manifest.json')


def test_real_editor_guards_and_text_operations_exclude_editor_but_keep_its_rust_test(tmp_path):
    import shlex
    editor = '''path = 'implementation.rs'
src = open(path).read()
marker = '// append tests here'
assert marker in src
assert src.count(marker) == 1
idx = src.rfind(marker)
assert idx != -1
addition = '#[test]\\nfn generated() { assert_eq!(operation(), 1); }\\n'
src = src[:idx] + addition + src[idx:]
open(path, 'w').write(src)
'''
    validator = "text = open('implementation.rs').read()\nassert 'fn generated' in text\n"
    data = recorded_collection(tmp_path, {'implementation.rs': 'fn operation() -> i32 { 1 }\n// append tests here\n'},
                               'python3 -B -c ' + shlex.quote(editor) + '; python3 -B -c ' + shlex.quote(validator))
    inline = [s for s in data['sources'] if s['kind'] == 'inline_script']
    assert [(s['raw'], s['writes_code']) for s in inline] == [(editor.encode(), True), (validator.encode(), False)]
    observed = [s for s in data['sources'] if s['kind'] == 'collected_version' and s['path'].startswith('<')]
    assert {(s['raw'], s['writes_code']) for s in observed} == {(editor.encode(), True), (validator.encode(), False)}
    rows = validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])
    by_id = {s['id']: s for s in data['sources']}
    assert [(by_id[r['source']]['path'], r['name'], r['kind']) for r in rows['candidates']] == [
        ('/app/implementation.rs', 'generated', 'formal_test'), ('<inline>.py', '<program>', 'direct_script')]
    assert any(r['source'] == inline[0]['id'] and r['reason'] == 'editor_supplies_validation_code'
               for r in rows['issues'])


def test_real_multifile_edit_guards_do_not_make_editor_a_validation_program(tmp_path):
    import shlex
    editor = '''p = 'first.py'
s = open(p).read()
assert 'value = 1' in s
s = s.replace('value = 1', 'value = 3')
open(p, 'w').write(s)
p = 'second.py'
s = open(p).read()
assert 'value = 2' in s
s = s.replace('value = 2', 'value = 4')
open(p, 'w').write(s)
'''
    validator = 'import first, second\nassert first.value + second.value == 7\n'
    data = recorded_collection(tmp_path, {'first.py': 'value = 1\n', 'second.py': 'value = 2\n'},
                               'python3 -B -c ' + shlex.quote(editor)
                               + '; python3 -B -c ' + shlex.quote(validator))
    rows = validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])
    by_id = {row['id']: row for row in data['sources']}
    assert all(by_id[row['source']]['raw'] != editor.encode() for row in rows['candidates'])
    assert any(by_id[row['source']]['raw'] == validator.encode() for row in rows['candidates'])
    assert any(row['reason'] == 'editor_supplies_validation_code'
               and by_id[row['source']]['raw'] == editor.encode() for row in rows['issues'])


@pytest.mark.parametrize('write_bytes', [False, True])
def test_real_dynamic_inline_source_is_authored_without_patch_or_static_shell_edit(tmp_path, write_bytes):
    import shlex
    from eviweave.invocations import commands
    target = tmp_path / 'generated/test_dynamic.py'
    target.parent.mkdir()
    editor = ('from pathlib import Path\ndirectory = ' + repr(str(target.parent)) + '\n'
              'name = "test_" + "dynamic.py"\npath = Path(directory) / name\n'
              'body = "def test_" + "dynamic():\\n    assert 2 + 2 == 4\\n\\ntest_dynamic()\\n"\n')
    editor += 'Path(path).write_bytes(body.encode())\n' if write_bytes else 'Path(path).write_text(body)\n'
    data = recorded_collection(tmp_path, {}, 'python3 -B -c ' + shlex.quote(editor)
                               + '; python3 -B ' + shlex.quote(str(target)))
    assert not commands(data['actions'])['source_mutations']
    assert not (tmp_path / 'collected/inputs/model.patch').read_bytes()
    generated = next(s for s in data['sources'] if s['path'] == str(target) and b'def test_dynamic' in s['raw'])
    assert generated['authored'] and generated['creators'] == ['s1']
    assert any(r['source'] == generated['id'] and r['name'] == 'test_dynamic'
               for r in validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])['candidates'])


def test_real_direct_script_editor_owns_its_writes_and_new_test(tmp_path):
    import shlex
    editor = "from pathlib import Path\np = Path('new_test.rs')\np.write_text('#[test]\\nfn generated() { assert!(true); }\\n')\n"
    inline = 'from pathlib import Path\nbody = ' + repr(editor) + '\nPath("editor.py").write_text(body)\n'
    data = recorded_collection(tmp_path, {}, 'python3 -B -c ' + shlex.quote(inline) + '; python3 -B editor.py')
    script = next(s for s in data['sources'] if s['path'] == '/app/editor.py' and s['raw'] == editor.encode())
    assert script['authored'] and script['writes_code']
    rows = validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])
    assert all(r['source'] != script['id'] for r in rows['candidates'])
    assert any(r['name'] == 'generated' and r['kind'] == 'formal_test' for r in rows['candidates'])


@pytest.mark.parametrize('own_write', [False, True])
def test_real_pytest_main_runtime_write_does_not_borrow_inline_authorship(tmp_path, own_write):
    import shlex
    import sys
    own = tmp_path / 'generated/test_authored.py'
    runtime = tmp_path / 'generated/test_runtime.py'
    own.parent.mkdir()
    stock = ('from pathlib import Path\ndef test_stock():\n    Path(' + repr(str(runtime))
             + ').write_text("def test_runtime():\\n    assert True\\n")\n    assert True\n')
    inline = 'from pathlib import Path\nimport pytest\n'
    if own_write:
        inline += ('Path(' + repr(str(own)) + ').write_text("def test_authored():\\n    assert True\\n")\n')
    inline += 'raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", "test_stock.py"]))\n'
    data = recorded_collection(tmp_path, {'test_stock.py': stock},
                               'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ' + shlex.quote(sys.executable)
                               + ' -B -c ' + shlex.quote(inline))
    generated = {s['path']: s for s in data['sources'] if s['path'] in {str(own), str(runtime)} and s['raw']}
    if own_write:
        assert generated[str(own)]['authored']
    assert not generated[str(runtime)]['authored']
    wrapper = next(s for s in data['sources'] if s['kind'] == 'inline_script')
    assert wrapper['writes_code']
    rows = validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])['candidates']
    assert any(r['source'] == wrapper['id'] and r['kind'] == 'direct_script' for r in rows)
    assert not any(r['source'] == generated[str(runtime)]['id'] for r in rows)
    graph = data['trajectory']
    producers = {path: {graph.events[m['producer']]['execution'] for m in graph.materials.values()
                        if m['kind'] == 'file' and m['path'] == path and m['producer'] is not None}
                 for path in (str(own), str(runtime))}
    if own_write:
        assert producers[str(own)] == producers[str(runtime)]


@pytest.mark.parametrize('expression', [
    "lambda: Path({target}).write_text('unused')",
    "(Path({target}).write_text('unused') for _ in [1])",
    "[Path({target}).write_text('unused') for _ in []]",
    "Path({target}).write_text('unused') if False else None",
    "False and Path({target}).write_text('unused')",
])
def test_unexecuted_writer_expression_does_not_own_stock_fixture_source(tmp_path, expression):
    import shlex
    import sys
    runtime = tmp_path / 'generated/test_runtime.py'
    runtime.parent.mkdir()
    stock = ('from pathlib import Path\ndef test_stock():\n    Path(' + repr(str(runtime))
             + ').write_text("def test_runtime():\\n    assert True\\n")\n')
    inline = ('from pathlib import Path\nimport pytest\nunused = '
              + expression.format(target=repr(str(runtime)))
              + '\nraise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", "test_stock.py"]))\n')
    data = recorded_collection(tmp_path, {'test_stock.py': stock},
                               'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ' + shlex.quote(sys.executable)
                               + ' -B -c ' + shlex.quote(inline))
    generated = next(s for s in data['sources'] if s['path'] == str(runtime) and s['raw'])
    assert not generated['authored']
    rows = validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])['candidates']
    assert not any(row['source'] == generated['id'] for row in rows)


def test_editor_with_api_checks_test_launch_or_postwrite_file_assertions_stays_eligible():
    import shlex
    bodies = [
        "text = open('api.py').read()\nopen('api.py', 'w').write(text.replace('old', 'new'))\nassert api.operation() == 1\n",
        "text = open('api.py').read()\nopen('api.py', 'w').write(text)\nsubprocess.run(['pytest'], check=True)\n",
        "text = open('api.py').read()\nopen('api.py', 'w').write(text)\nassert open('api.py').read() == text\n",
        "text = open('data.txt').read()\nassert 'ready' in text\nopen('api.py', 'w').write('value = 1')\n",
        "text = open('api.py').read()\nassert 'def expected' in text\nopen('api.py', 'w').write(text)\n",
    ]
    for body in bodies:
        data = source('script', '<inline>.py', body, kind='inline_script', creator='s1',
                      writes_code=True, consumed_actions=['s1'])
        rows = validation_candidates([data], [{'id': 's1', 'command': 'python -c ' + shlex.quote(body)}], {})['candidates']
        assert [r['kind'] for r in rows] == ['direct_script']
