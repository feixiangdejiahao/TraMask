from eviweave.behavior_projection import ProjectionIndex
from eviweave.directed_index import queries_from_sources
from eviweave.evidence import SourceGraph
from eviweave.material_search import _query_ranges
from eviweave.slice_behavior import indexes


def test_assigned_input_program_supplies_retrieval_hint():
    raw = b'program = "errtype(e)"\nresult = Compile(program)\nassert result is not None\n'
    source = {'id': 'probe', 'path': 'probe.py', 'raw': raw}
    graph = SourceGraph(source)
    behavior, _ = indexes(graph)
    operation = next(op for op in behavior.operations if op['name'] == 'Compile')
    selected = graph.slice(operation['statement'])
    projection = ProjectionIndex(graph).project(selected['nodes'], operation['id'])
    projection['material_source'] = source['id']
    request = queries_from_sources([source], _query_ranges([projection]))
    assert 'Compile' in request['names']
    assert 'errtype' in request['names']


def test_tsx_input_operations_retrieve_and_attribute_a_different_renderer_program(tmp_path):
    from eviweave.anchors import parse_source
    from eviweave.directed_index import search_materials
    from eviweave.material_packages import build_packages
    from eviweave.material_search import _entry_points
    from eviweave.material_slice_pool import MaterialSlicePool, read_projections
    from test_eviweave_material_slice_pool import collection, find_source, visible_text

    agent = '''import {Pane, Label, renderSync} from './ui.js';
const tests = [[<Pane direction="column" width={20}><Pane columns="5 5" width={10}><Label>A</Label></Pane><Label>after</Label></Pane>, 20]];
for (const [node, columns] of tests) {
  const output = renderSync(node, {columns});
  console.log(output);
}
'''
    donor = '''import {Pane, Label, renderAsync} from './ui.js';
const tests = [[<Pane columns="10 10" width={20}><Pane columns="1fr 1fr"><Label>AB</Label><Label>CD</Label></Pane><Label>B</Label></Pane>, 20]];
for (const [node, columns] of tests) {
  const output = await renderAsync(node, {columns});
  console.log(output);
}
'''
    data = collection(tmp_path, {'probe.tsx': agent, 'alternative.tsx': donor},
                      'cat probe.tsx alternative.tsx')
    source = find_source(data, '/app/probe.tsx', b'renderSync')
    supplement = find_source(data, '/app/alternative.tsx', b'renderAsync')
    # The Patch can name a leaf component while the changed input features
    # belong to its enclosing JSX constructors.
    rules = {'calls': {'Label'}, 'fields': set(), 'tokens': set(), 'protected': set()}
    spans, basis = _entry_points(source, {'start': 0, 'end': len(source['raw'])}, rules,
                                 parse_source(source['path'], source['raw']))
    assert basis == 'patch_use'
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    seed_row, = pool.slice(source['id'], spans)
    projections = [pool.projections[p] for p in seed_row['projections']]
    assert len(projections) == 4
    assert all(p['operation']['kind'] == 'jsx_element' for p in projections)
    assert 'renderSync(node, {columns})' in visible_text(data, pool.by_view[seed_row['view']])
    request = queries_from_sources(data['sources'], _query_ranges(projections))
    assert {'Pane', './ui.js.Pane'} <= request['names']
    assert {'direction', 'width', 'columns'} <= request['fields']
    seed = {'carrier': 0, **seed_row, 'query': {k: sorted(v) for k, v in request.items()}}
    directed = search_materials(data['sources'], request)
    eager = search_materials(data['sources'], request, mode='eager')
    assert directed['hits'] == eager['hits']
    nested = next(hit for hit in directed['hits'] if hit['source'] == supplement['id']
                  and hit['kind'] == 'jsx_element' and hit['name'] == 'Pane'
                  and supplement['raw'][hit['start']:hit['end']].startswith(b'<Pane columns="1fr'))
    assert nested['target'] == './ui.js.Pane'
    matches = [{**row, 'hit': nested} for row in pool.slice(
        supplement['id'], [(nested['start'], nested['end'])])]
    packages = build_packages([seed], matches, pool.projections)['packages']
    paired, = [package for package in packages if package['kind'] == 'pair']
    relation = next(relation for relation in paired['relations']
                    if relation['basis'] == 'jsx_element_syntax_candidate'
                    and any(address.endswith(':width') for address in relation['difference']['changed']))
    assert relation['unknowns'] == ['component_identity_and_rendering_not_established']
    left = pool.projections[relation['left']]['operation']
    right = pool.projections[relation['right']]['operation']
    assert any(port['role'].endswith(':width') for port in left['ports'])
    assert all(not port['role'].endswith(':width') for port in right['ports'])
    assert len([port for port in right['ports'] if port['role'].startswith('child:')]) == 2
    assert right['range'] == [nested['start'], nested['end']]
    donor_view = next(pool.by_view[ref.removeprefix('view:')] for ref in paired['materials']
                      if pool.by_view[ref.removeprefix('view:')]['source'] == supplement['id'])
    assert donor_view['reader_execution'] is not None
    assert 'renderAsync(node, {columns})' in visible_text(data, donor_view)
    pool.save()
    assert read_projections(pool.out)[relation['right']]['material_source'] == supplement['id']


def test_jsx_ancestor_roots_stop_at_callbacks_and_independent_input_trees(tmp_path):
    from eviweave.material_slice_pool import MaterialSlicePool
    from test_eviweave_material_slice_pool import collection, find_source

    code = '''const input = <Frame build={() => <Leaf marker="callback" />}><Leaf marker="direct" /></Frame>;
const other = <Frame><Leaf marker="separate" /></Frame>;
'''
    data = collection(tmp_path, {'probe.tsx': code}, 'cat probe.tsx')
    source = find_source(data, '/app/probe.tsx', b'callback')
    pool = MaterialSlicePool(data, tmp_path / 'pool')
    for marker, expected in [('direct', ['Frame', 'Leaf']), ('callback', ['Leaf'])]:
        token = '<Leaf marker="' + marker + '" />'
        start = code.index(token)
        rows = pool.slice(source['id'], [(start, start + len(token))])
        operations = [pool.projections[p]['operation'] for row in rows for p in row['projections']]
        assert sorted(operation['name'] for operation in operations) == expected
        assert all(operation['range'][0] < code.index('const other') for operation in operations)


def test_complete_search_keeps_deleted_agent_test_and_repository_alternative(tmp_path, monkeypatch):
    import base64
    import hashlib
    import subprocess
    import sys
    import weakref
    from pathlib import Path
    from eviweave.artifacts import read_json, write_json
    from eviweave.material_search import collect_material_slices, run_material_search
    from eviweave import material_search
    from eviweave.material_slice_pool import read_projections
    from eviweave.material_packages import build_packages
    from eviweave.material_package_io import read_material_packages
    from eviweave.slice_behavior import read_behavior_graph, write_behavior_graph
    from eviweave.anchors import edited_version_lines
    from test_eviweave_joint_pipeline import run_pipeline

    command = '''cat >impl.py <<'PY'
def operation(x): return x+2
PY
cat >gone.py <<'PY'
from impl import operation
def test_agent():
    assert operation(3) == 5
test_agent()
PY
python3 -B gone.py
rm gone.py
'''
    collected, _, _ = run_pipeline(
        tmp_path, {'impl.py': 'def operation(x): return x+1\n',
                   'test_repo.py': 'from impl import operation\ndef test_stock():\n assert operation(4) == 5\n'},
        command, 'Preserve `operation()` behavior.')
    write_json(collected / 'inputs/trajectory.json', {'steps': [{'step_id': 1, 'message': 'Check operation'}]})
    root = tmp_path / 'repo'
    base = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD']).decode().strip()
    plan = read_json(collected / 'plan.json')
    plan['case'] = {'id': 'synthetic', 'base_commit': base}
    write_json(collected / 'plan.json', plan)
    patch = (collected / 'inputs/model.patch').read_bytes()
    before_changes, _ = edited_version_lines(patch.decode())
    pack = tmp_path / 'before_sources.json.gz'
    write_behavior_graph(pack, {'case': 'synthetic', 'base_commit': base,
                               'patch_sha256': hashlib.sha256(patch).hexdigest(), 'missing': [],
                               'files': [{'path': path, 'raw_base64': base64.b64encode(subprocess.check_output(
                                   ['git', '-C', str(root), 'show', base + ':' + path])).decode()}
                                         for path in before_changes]})
    prefix = tmp_path / 'index-only'
    prefix_summary = collect_material_slices(collected / 'manifest.json', prefix,
                                            patch_base_sources=pack, stop_after_index=True)
    assert prefix_summary['phase'] == 'index'
    assert read_json(prefix / 'stage.json') == {'stage': 'index_saved'}
    assert not (prefix / 'comparison_checkpoint.json.gz').exists()

    def no_new_index(*args):
        raise AssertionError('The complete search must reuse the explicit, identical saved index')

    monkeypatch.setattr(material_search, '_index_worker', no_new_index)
    destination = tmp_path / 'material-search'
    pools = []
    pool_class = material_search.MaterialSlicePool

    def observed_pool(*args):
        pool = pool_class(*args)
        pools.append(weakref.ref(pool))
        return pool

    def compare_after_f_release(*args, **kwargs):
        assert all(pool() is None for pool in pools)
        assert (destination / 'comparison_checkpoint.json.gz').exists()
        assert (destination / 'slice_summary.json').exists()
        return build_packages(*args, **kwargs)

    monkeypatch.setattr(material_search, 'MaterialSlicePool', observed_pool)
    monkeypatch.setattr(material_search, 'build_packages', compare_after_f_release)
    summary = run_material_search(collected / 'manifest.json', destination,
                                  patch_base_sources=pack, index_source=prefix)
    assert (destination / 'indices').is_symlink()
    assert summary['index_reuse'] == str(prefix.resolve())
    assert read_json(destination / 'index_summary.json')['phase'] == 'index'
    assert read_behavior_graph(prefix / 'requests.json.gz') == read_behavior_graph(destination / 'requests.json.gz')
    for mode in ('eager', 'directed'):
        assert read_behavior_graph(prefix / 'indices' / (mode + '.json.gz'))['hits'] == read_behavior_graph(
            destination / 'indices' / (mode + '.json.gz'))['hits']
    carriers = read_json(destination / 'carriers.json')
    assert any(c['name'] == 'test_agent' for c in carriers)
    assert summary['index_hit_sets_equal']
    assert summary['packages']['pair_packages'] > 0
    views = read_behavior_graph(destination / 'views.json.gz')
    result = read_material_packages(destination / 'packages.json.gz')
    packages = result['packages']
    paths = {v['id']: {f['path'] for f in v['files']} for v in views}
    assert any(p['kind'] == 'pair' and '/app/test_repo.py' in set().union(
        *(paths[ref.removeprefix('view:')] for ref in p['materials'])) for p in packages)
    checkpoint = read_behavior_graph(destination / 'comparison_checkpoint.json.gz')
    directed = read_behavior_graph(destination / 'indices/directed.json.gz')
    expanded = [{**group['row'], 'hit': directed['hits'][i]}
                for group in checkpoint['match_groups'] for i in group['hit_ids']]
    assert len(expanded) == summary['supplement_groups']
    assert len(checkpoint['match_groups']) == summary['supplement_slice_groups']
    reference = build_packages(checkpoint['seeds'], expanded, read_projections(destination),
                               expansions=directed['expansions'])

    def members(output):
        sections = {'packages': output['packages'], 'representatives': output['representatives'],
                    'variants_full': output['variant_packages']['full'],
                    'variants_repr': output['variant_packages']['representative']}
        return sorted((section, row['id'], tuple(row['materials']))
                      for section, rows in sections.items() for row in rows)

    assert members(result) == members(reference)
    independent = tmp_path / 'comparison-only'
    subprocess.run([sys.executable, str(Path(__file__).parents[1] / 'scripts/recompute_sio_material_packages.py'),
                    '--checkpoint-dir', str(destination), '--out', str(independent)], check=True, capture_output=True)
    assert members(read_material_packages(independent / 'packages.json.gz')) == members(result)
    assert (independent / 'graphs').is_symlink()
    assert read_json(independent / 'comparison_source.json')['f_checkpoint'] == str(destination / 'comparison_checkpoint.json.gz')
    recomputed_summary = read_json(independent / 'summary.json')
    linked_bytes = sum(sum(file.stat().st_size for file in (destination / name).rglob('*') if file.is_file())
                       if (destination / name).is_dir() else (destination / name).stat().st_size
                       for name in checkpoint['f_files'])
    assert recomputed_summary['storage']['linked_f_bytes'] == linked_bytes
    assert recomputed_summary['comparison_input_file_bytes'] == summary['comparison_input_file_bytes']
    assert recomputed_summary['stored_bytes'] == recomputed_summary['storage']['new_output_bytes']

    import pytest
    different = read_behavior_graph(prefix / 'requests.json.gz')
    different['queries']['names'].append('different_retrieval_request')
    write_behavior_graph(prefix / 'requests.json.gz', different)
    with pytest.raises(AssertionError, match='exactly the same retrieval queries'):
        collect_material_slices(collected / 'manifest.json', tmp_path / 'different-index',
                                patch_base_sources=pack, stop_after_index=True, index_source=prefix)


def test_changed_function_is_a_cue_but_its_utility_calls_are_not_modified_apis():
    from eviweave.anchors import parse_source
    from eviweave.material_search import _declaration_rules
    raw = b'class Store:\n def send(self, values):\n  self.ready = True\n  return len(values) + 1\n'
    rules = _declaration_rules({'api.py': {3, 4}}, [('api.py', raw, parse_source('api.py', raw))])
    assert {'send', 'Store'} <= rules['calls']
    assert 'ready' in rules['fields']
    assert 'len' not in rules['calls']


def test_changed_dunder_keeps_its_builtin_protocol_cue():
    from eviweave.anchors import parse_source
    from eviweave.material_search import _declaration_rules
    raw = b'class Store:\n def __len__(self):\n  return self.count\n'
    rules = _declaration_rules({'api.py': {3}}, [('api.py', raw, parse_source('api.py', raw))])
    assert 'len' in rules['calls']
