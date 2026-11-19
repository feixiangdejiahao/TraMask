"""Shared material views preserve real historical execution and source states."""
from pathlib import Path
import json

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.material_slice_pool import MaterialSlicePool, read_projections
from eviweave.slice_behavior import read_behavior_graph
from eviweave.trajectory import TrajectoryGraph
from test_eviweave_trajectory import recorded


def collection(tmp_path, sources, command):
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
        source = {'id': reference, 'path': material['path'], 'raw': raw,
                  'origin': {'source': reference}, 'context': reference, 'kind': 'collected_version',
                  'creators': []}
        texts.append(source)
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
    data = {'manifest_path': str(out / 'manifest.json'), 'manifest': manifest,
            'trajectory': trajectory, 'sources': texts, 'materials': material_rows,
            'actions': [{'id': 's1', 'command': command, 'expected': {'output': 'original-output'}}],
            'version_sources': version_sources}
    return data


def find_source(data, path, needle):
    return next(source for source in data['sources'] if source['path'] == path and needle in source['raw'])


def visible_text(data, view):
    store = BlobStore(Path(data['manifest_path']).parent / 'blobs')
    parts = []
    for file in view['files']:
        identity = file['origin']['source'].split('#/materials/')[1]
        raw = store.read(data['trajectory'].materials[identity]['sha256'])
        parts.extend(raw[a:b].decode() for a, b in file['ranges'])
    return '\n'.join(parts)


def test_same_test_ports_share_view_and_graph_and_keep_actual_output(tmp_path):
    code = '''from impl import operation
def test_pair():
    first=operation(3)
    second=operation(7)
    assert first == 4
    assert second == 8
test_pair()
print("validated")
'''
    data = collection(tmp_path, {'impl.py': 'def operation(x):\n return x+1\n', 'check.py': code},
                      'python3 -B check.py')
    source = find_source(data, '/app/check.py', b'operation(3)')
    spans = [(code.index(token), code.index(token) + len(token)) for token in ['operation(3)', 'operation(7)']]
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    rows = pool.slice(source['id'], spans)
    assert len(rows) == 1
    assert len(rows[0]['projections']) == 2
    view = pool.by_view[rows[0]['view']]
    assert 'assert first == 4' in visible_text(data, view)
    assert 'assert second == 8' in visible_text(data, view)
    assert len(view['files']) == 2
    assert any('archived_expected.json#/output' in item['source'] for item in view['attachments'])
    assert any('output.bin' in item['source'] for item in view['attachments'])
    assert view['trajectory_criterion_ref'].startswith('episodes.json.gz#/')
    assert pool.slicer.trajectory is data['trajectory']
    sources, views = pool.comparison_inputs()
    assert len(sources) == 2
    assert len({view['id'] for view in views}) == 1
    assert sum(len(view['anchors']) for view in views) == 2
    from eviweave.comparison import BehaviorComparison
    baseline = BehaviorComparison(sources, views).partition(modes=('ports',))
    assert 'ports' in baseline['memberships']
    pool.save()
    assert len(list((tmp_path / 'pool/graphs').glob('*.json.gz'))) == 2
    graph_times = {path: path.stat().st_mtime_ns for path in (tmp_path / 'pool/graphs').glob('*.json.gz')}
    pool.save()
    assert graph_times == {path: path.stat().st_mtime_ns for path in graph_times}
    assert pool.comparison_inputs() == (sources, views)
    saved = read_behavior_graph(tmp_path / 'pool/views.json.gz')
    assert saved[0]['files'] == view['files']
    for reference, index in pool.projection_indices.items():
        saved_graph = read_behavior_graph(tmp_path / 'pool' / reference)
        assert saved_graph['behavior']['relations']['edges'] == index.relations.edges
    assert all(entry['status'] == 'mapped' for entry in pool.entries)


def test_deleted_test_uses_old_helper_not_final_repository(tmp_path):
    script = 'from impl import operation\nassert operation(3)==4\n'
    data = collection(tmp_path, {'impl.py': 'def operation(x):\n return x+1\n', 'gone.py': script},
                      "python3 -B gone.py; printf 'def operation(x):\\n return x+2\\n' >impl.py; rm gone.py")
    source = find_source(data, '/app/gone.py', b'operation(3)')
    at = script.index('operation(3)')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    rows = pool.slice(source['id'], [(at, at+len('operation(3)'))])
    assert rows
    text = visible_text(data, pool.by_view[rows[0]['view']])
    assert 'return x+1' in text
    assert 'return x+2' not in text


def test_explicit_validation_input_does_not_execute_its_internal_program(tmp_path):
    data = collection(tmp_path, {'consumer.py': 'from pathlib import Path\nprint(Path("input.go").read_text())\n',
                                 'input.go': 'package p\n// expected diagnostic\nfunc Example() {}\n'},
                      'python3 -B consumer.py')
    source = find_source(data, '/app/input.go', b'expected diagnostic')
    event = next(event for event in data['trajectory'].events.values()
                 if event['kind'] == 'read' and data['trajectory'].materials[event['material']]['path'] == '/app/input.go')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    rows = pool.slice(source['id'], [(0, len(source['raw']))], source_input=True,
                      consumer_execution=event['execution'])
    assert len(rows) == 1
    projection = pool.projections[rows[0]['projections'][0]]
    assert projection['mode'] == 'source_input'
    assert 'operation' not in projection
    assert not pool.graphs
    assert pool.views[0]['execution_context_ref']
    pool.save()
    assert read_projections(pool.out) == json.loads(json.dumps(pool.projections))


def test_read_only_code_gets_static_read_snapshot_not_execution_claim(tmp_path):
    code = 'from impl import operation\nassert operation(3)==4\n'
    data = collection(tmp_path, {'impl.py': 'def operation(x):\n return x+1\n', 'check.py': code},
                      "cat check.py; printf 'def operation(x):\\n return x+2\\n' >impl.py")
    source = find_source(data, '/app/check.py', b'operation(3)')
    at = code.index('operation(3)')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    rows = pool.slice(source['id'], [(at, at+len('operation(3)'))])
    assert rows
    view = pool.by_view[rows[0]['view']]
    assert view['mode'] == 'static_program'
    assert view['execution'] is None
    assert view['reader_execution'] is not None
    assert view['context']['basis'] == 'static_dependencies_in_read_snapshot'
    assert 'return x+1' in visible_text(data, view)
    assert 'return x+2' not in visible_text(data, view)


def test_harness_is_sliced_in_input_consumer_snapshot_without_a_source_read(tmp_path):
    code = 'from pathlib import Path\nprint(Path("input.go").read_text())\n'
    prepare = ('import marshal;from pathlib import Path;'
               'Path("code.bin").write_bytes(marshal.dumps(compile(Path("checker.py").read_text(),"checker.py","exec")))')
    consume = 'import marshal;exec(marshal.load(open("code.bin","rb")))'
    import shlex
    data = collection(tmp_path, {'checker.py': code, 'input.go': 'package p\n'},
                      'python3 -B -c ' + shlex.quote(prepare) + '; python3 -B -c ' + shlex.quote(consume))
    trajectory = data['trajectory']
    event = next(event for event in trajectory.events.values() if event['kind'] == 'read'
                 and trajectory.materials[event['material']]['path'] == '/app/input.go')
    execution = event['execution']
    assert not any(event['kind'] == 'read' and event['execution'] == execution
                   and trajectory.materials[event['material']]['path'] == '/app/checker.py'
                   for event in trajectory.events.values())
    source = find_source(data, '/app/checker.py', b'input.go')
    start = code.index('Path("input.go").read_text()')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    rows = pool.slice(source['id'], [(start, start+len('Path("input.go").read_text()'))],
                      consumer_execution=execution)
    assert rows
    view = pool.by_view[rows[0]['view']]
    assert view['execution'] is None
    assert view['reader_execution'] == execution
    assert view['context']['basis'] == 'static_harness_in_input_consumer_context'
    assert pool.projections


def test_command_literal_maps_roots_to_observed_stdin_graph(tmp_path):
    body = 'value = abs(-3)\nassert value == 3\n'
    data = collection(tmp_path, {}, "python3 -B <<'PY'\n" + body + 'PY\n')
    command = next(m for m in data['materials'] if m['kind'] == 'command')
    source = {'id': command['source'] + ':inline:0', 'path': '<inline>.py', 'raw': body.encode(),
              'origin': {'source': command['source'], 'inline': 0}, 'context': {'action': 's1'},
              'kind': 'inline_script', 'creators': ['s1']}
    data['sources'].append(source)
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    at = body.index('abs(-3)')
    rows = pool.slice(source['id'], [(at, at+len('abs(-3)'))])
    assert rows and rows[0]['projections']
    projection = pool.projections[rows[0]['projections'][0]]
    assert projection['operation']['name'] == 'abs'
    assert projection['material_source'] != source['id']


def test_recorded_source_excerpt_is_static_material_not_a_manifest_entry(tmp_path):
    code = 'def f(r):\n r.consume()\n'
    import shlex
    data = collection(tmp_path, {}, 'printf %s ' + shlex.quote(code))
    command = next(m for m in data['materials'] if m['kind'] == 'command')
    output = str(Path(command['source']).parent / 'output.bin')
    source = {'id': output + ':code', 'path': '<recorded>.py', 'raw': code.encode(),
              'origin': {'source': output}, 'context': {'action': 's1', 'origin': 'replay'},
              'kind': 'recorded_source_excerpt', 'creators': ['s1']}
    data['sources'].append(source)
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    at = code.index('r.consume()')
    rows = pool.slice(source['id'], [(at, at+len('r.consume()'))])
    assert rows and rows[0]['projections']
    view = pool.by_view[rows[0]['view']]
    assert view['mode'] == 'static_program' and view['execution'] is None
    assert view['files'][0]['origin']['source'] == output


def test_read_snapshot_slice_order_does_not_change_views(tmp_path):
    code = 'from impl import operation\ndef first(): return operation(1)\ndef second(): return operation(2)\n'
    data = collection(tmp_path, {'probe.py': code, 'impl.py': 'def operation(x): return x+1\n'},
                      'cat probe.py')
    source = find_source(data, '/app/probe.py', b'def first')
    spans = [(code.index(token), code.index(token) + len(token)) for token in ('operation(1)', 'operation(2)')]
    pool = MaterialSlicePool(data, tmp_path / 'shared')
    for number, span in enumerate(spans):
        actual = pool.slice(source['id'], [span])
        separate = MaterialSlicePool(data, tmp_path / str(number))
        expected = separate.slice(source['id'], [span])
        assert {r['view'] for r in actual} == {r['view'] for r in expected}
        assert {pool.projections[p]['exact_signature'] for r in actual for p in r['projections']} == {
            separate.projections[p]['exact_signature'] for r in expected for p in r['projections']}


def test_unexecuted_material_slice_order_preserves_creation_views(tmp_path):
    code = 'from impl import operation\ndef first(): return operation(1)\ndef second(): return operation(2)\n'
    data = collection(tmp_path, {'impl.py': 'def operation(x): return x+1\n'},
                      "cat >probe.py <<'PY'\n" + code + 'PY\nrm probe.py\n')
    source = find_source(data, '/app/probe.py', b'def first')
    pool = MaterialSlicePool(data, tmp_path / 'shared')
    for number, token in enumerate(('operation(1)', 'operation(2)')):
        span = code.index(token), code.index(token) + len(token)
        actual = pool.slice(source['id'], [span])
        separate = MaterialSlicePool(data, tmp_path / str(number))
        expected = separate.slice(source['id'], [span])
        assert {r['view'] for r in actual} == {r['view'] for r in expected}


def test_input_view_keeps_its_actual_consumer_command_and_observation(tmp_path):
    data = collection(tmp_path, {'sample.py': 'def target(): return dangerous()\n',
                                 'checker.py': 'from pathlib import Path\nprint(Path("sample.py").read_text())\n'},
                      'python3 -B checker.py')
    source = find_source(data, '/app/sample.py', b'def target')
    trajectory = data['trajectory']
    event = next(event for event in trajectory.events.values() if event['kind'] == 'read'
                 and trajectory.materials[event['material']]['path'] == '/app/sample.py')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    row, = pool.slice(source['id'], [(0, len(source['raw']))], source_input=True,
                      consumer_execution=event['execution'])
    view = pool.by_view[row['view']]
    assert view['execution'] == event['execution']
    assert any(a['source'].endswith('/command.sh') for a in view['attachments'])
    assert any(a['source'].endswith('/output.bin') for a in view['attachments'])
    assert all(pool.projections[p]['mode'] == 'source_input' for p in row['projections'])


def test_exact_call_entry_keeps_nested_producer_as_context(tmp_path):
    code = 'def factory(): return 3\ndef consume(x): return x+1\nresult=consume(factory())\nassert result == 4\n'
    data = collection(tmp_path, {'probe.py': code}, 'python3 -B probe.py')
    source = find_source(data, '/app/probe.py', b'def factory')
    token = 'consume(factory())'
    span = code.index(token), code.index(token) + len(token)
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    rows = pool.slice(source['id'], [span])
    roots = [pool.projections[p] for row in rows for p in row['projections']]
    assert [p['operation']['name'] for p in roots] == ['consume']
    assert 'factory' in roots[0]['operation']['ports'][0]['producer_names']
    assert 'def factory' in visible_text(data, pool.by_view[rows[0]['view']])


def test_multi_root_domain_is_stored_once_and_read_back_without_information_loss(tmp_path):
    calls = ['operation(' + str(n) + ')' for n in range(12)]
    code = ('from impl import operation\ndef test_many():\n' +
            ''.join('    value' + str(n) + '=' + call + '\n    assert value' + str(n) + '==' + str(n+1) + '\n'
                    for n, call in enumerate(calls)) + 'test_many()\n')
    data = collection(tmp_path, {'impl.py': 'def operation(x):\n return x+1\n', 'check.py': code},
                      'python3 -B check.py')
    source = find_source(data, '/app/check.py', b'operation(0)')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    spans = [(code.index(call), code.index(call)+len(call)) for call in calls]
    rows = pool.slice(source['id'], spans)
    assert len(rows) == 1
    assert len(pool.projections) == 12
    runtime = list(pool.projections.values())
    assert all(row['nodes'] is runtime[0]['nodes'] for row in runtime)
    assert all(row['identity'] is runtime[0]['identity'] for row in runtime)
    pool.save()
    stored = read_behavior_graph(pool.out / 'projections.json.gz')
    domains = read_behavior_graph(pool.out / 'projection_domains.json.gz')
    assert len(domains) == 1
    assert all('nodes' not in row and 'identity' not in row for row in stored.values())
    assert len({row['domain_ref'] for row in stored.values()}) == 1
    compact_bytes = len(json.dumps(stored)) + len(json.dumps(domains))
    assert compact_bytes < len(json.dumps(pool.projections)) / 2
    expanded = read_projections(pool.out)
    assert expanded == json.loads(json.dumps(pool.projections))
    expanded_rows = list(expanded.values())
    assert all(row['nodes'] is expanded_rows[0]['nodes'] for row in expanded_rows)
    assert all(row['identity'] is expanded_rows[0]['identity'] for row in expanded_rows)
    # Saving does not replace the public, full runtime projection rows.
    assert all(row['nodes'] is runtime[0]['nodes'] for row in pool.projections.values())
