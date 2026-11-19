import hashlib

from eviweave.behavior import BehaviorIndex
from eviweave.behavior_clusters import BehaviorClusterIndex
from eviweave.cluster_binding import ClusterBindings, local_condition_row
from eviweave.comparison import index_views
from eviweave.evidence import SourceGraph
from eviweave.pre_slice import covered
from eviweave.relation_edits import RelationEditIndex, build_relation_edits, describe_relation_edit
from eviweave.relational_alignment import ports


def parsed_materials(texts, narrow=(), narrow_first=False):
    sources, catalog, views = {}, {}, {}
    for source, text in texts.items():
        raw = text.encode()
        graph = SourceGraph({'id': source, 'path': 'test_' + source + '.py', 'raw': raw})
        assert not graph.issues
        sources[source] = graph, BehaviorIndex(graph)
        catalog[source] = {'path': graph.source['path'], 'text': text,
                           'sha256': hashlib.sha256(raw).hexdigest(), 'origin': {'source': source}}
        v = len(views)
        views[v] = {'id': v, 'source': source, 'nodes': set(range(len(graph.nodes))), 'anchors': set(),
                    'ranges': [[0, len(raw)]], 'material_links': []}
    for source, begin, end in narrow:
        graph = sources[source][0]
        views[len(views)] = {'id': len(views), 'source': source,
                            'nodes': {n['id'] for n in graph.nodes if begin <= n['start'] and n['end'] <= end},
                            'anchors': set(), 'ranges': [[begin, end]], 'material_links': []}
    if narrow_first:
        ordered = [*list(views.values())[len(texts):], *list(views.values())[:len(texts)]]
        views = {i: {**row, 'id': i} for i, row in enumerate(ordered)}
    index, records = index_views(sources, list(views.values()))
    clusters = BehaviorClusterIndex(index)
    assignments, members, rows, local = {}, {}, [], []
    by_view = {}
    for record in records:
        by_view.setdefault(record['view'], set()).add(record['key'])
    for record in records:
        member = (record['view'], *record['key'])
        cluster = assignments.setdefault(clusters.signature(record, 'ports'), len(assignments))
        members.setdefault(cluster, []).append(member)
        op = index.operations[record['key']]
        rows.append({'member': member, 'cluster': cluster, 'facts': sorted(clusters.facts(record)),
                     'anchor': record['anchor'], 'flow_anchor': record['flow_anchor'],
                     'operation_range': op['expression_range'], 'ports': ports(op),
                     **{name: record[name] for name in ('inputs', 'outputs', 'consumer_state', 'identity_relations', 'value_relations')},
                     'guards': op['guards'], 'frames': op['frames']})
        item = local_condition_row(index, clusters, record, views[record['view']], by_view[record['view']])
        local.append({**item, 'cluster': cluster, 'anchor': record['anchor'], 'flow_anchor': record['flow_anchor']})
    binding = ClusterBindings(members, [], views, catalog, {}, rows, local)
    return binding


def test_relational_request_shares_sources_but_emits_actual_site_and_joint_support():
    texts = {'a': 'from lib import send\nx = send(1)\nassert x == 1\n',
             'b': 'from lib import send\nx = send(1)\nassert x == 1\n',
             'c': 'from lib import send\nx = send(True)\nassert x.ok\n'}
    binding = parsed_materials(texts)
    eligible = {s: [{'start': 0, 'end': len(texts[s].encode()), 'carrier': s}] for s in ('a', 'b')}
    physical = build_relation_edits(binding, eligible, policies=('first',), site_mode='physical')
    shared = build_relation_edits(binding, eligible, policies=('first',), site_mode='profile')
    assert shared['metrics']['local_requests'] < physical['metrics']['local_requests']
    assert shared['metrics']['eligible_A_operations'] == physical['metrics']['eligible_A_operations']
    assert shared['emitted']
    for emitted in shared['emitted']:
        assert emitted['site']['source'] == emitted['members'][0][1]
        assert emitted['site']['operation'] == emitted['members'][0][2]
        for member in emitted['members']:
            assert tuple(member) in binding.conditions
    requests = {r['id']: r for r in shared['requests']}
    replacements = [r for r in shared['requests'] if r['action'] == 'replace_port_construction']
    assert replacements
    assert any(describe_relation_edit(shared, r)['old'] != describe_relation_edit(shared, r)['new'] for r in replacements)
    assert all(requests[r['request_id']]['site']['source'] is None for r in shared['emitted'])


def test_consumer_edge_is_readable_in_its_actual_selected_donor():
    a = 'from lib import send\nx = send(1)\n'
    b = 'from lib import send\nx = send(1)\nx.finish()\n'
    begin = b.index('send(1)')
    binding = parsed_materials({'a': a, 'b': b}, [('b', begin, begin + len('send(1)'))])
    eligible = {'a': [{'start': 0, 'end': len(a), 'carrier': 'a'}]}
    result = build_relation_edits(binding, eligible, policies=('first',))
    attached = [r for r in result['emitted'] if r['action'] == 'attach_consumer']
    assert attached
    for row in attached:
        donor = row['members'][-1]
        for edge in row['edge_bindings']:
            metadata = binding.conditions[tuple(donor)]
            assert [edge['port'], edge['consumer']] in [list(item) for item in metadata['outputs']]
            original = next(r for r in binding.conditions.values() if r['member'][1:] == tuple(edge['consumer']))
            assert covered(*original['operation_range'], binding.views[donor[0]]['ranges'])


def test_imported_testing_framework_is_not_an_independent_query_root():
    binding = parsed_materials({'a': 'import pytest\nwith pytest.raises(ValueError):\n send(1)\n',
                                'b': 'import pytest\nwith pytest.raises(TypeError):\n send(True)\n'})
    eligible = {'a': [{'start': 0, 'end': 1000, 'carrier': 'a'}]}
    result = build_relation_edits(binding, eligible, policies=('first',))
    assert result['requests']
    for request in result['requests']:
        assert 'pytest.raises' not in repr(request['site']['interface'])


def test_reassigned_framework_alias_remains_a_subject_operation():
    a = 'import pytest\npytest = make_client()\npytest.send(1)\n'
    b = 'import pytest\npytest = make_client()\npytest.send(True)\n'
    binding = parsed_materials({'a': a, 'b': b})
    result = build_relation_edits(binding, {'a': [{'start': 0, 'end': len(a), 'carrier': 'a'}]},
                                  policies=('first',))
    assert any(r['site']['interface'][-1] == 'send' for r in result['requests'])


def test_observed_field_move_keeps_the_exact_local_order_support():
    text = 'from lib import Client\nc=Client()\nc.run()\nassert c.done\n'
    begin = text.index('assert')
    binding = parsed_materials({'a': text}, [('a', begin, len(text))], narrow_first=True)
    result = build_relation_edits(binding, {'a': [{'start': 0, 'end': len(text), 'carrier': 'a'}]},
                                  policies=('first',))
    moves = [row for row in result['emitted'] if row['action'] == 'move_observation']
    assert moves
    requests = {r['id']: r for r in result['requests']}
    for row in moves:
        assert row['views'] == [1]  # view 0 has the observation but lacks run().
        member = tuple(row['members'][0])
        assert binding.local_conditions[member]['consumer_state']
        assert requests[row['request_id']]['delta']['old'] != requests[row['request_id']]['delta']['new']


def test_single_port_edit_preserves_external_role_requirements_and_joint_branch():
    a = 'from lib import send\na=[]\nsend(a,a)\n'
    b = 'from lib import send\na=[]\nb=[]\nsend(a,b)\n'
    binding = parsed_materials({'a': a, 'b': b})
    result = build_relation_edits(binding, {'a': [{'start': 0, 'end': len(a), 'carrier': 'a'}]},
                                  policies=('first',))
    assert any(r['action'] == 'replace_joint_inputs' for r in result['requests'])
    assert any(r['joint_role_requirements'] for r in result['emitted'] if r['action'] == 'replace_port_construction')


def test_shared_move_support_cannot_substitute_unobserved_source_variant():
    a = 'from lib import make, Store\nstore=Store()\nx=make()\nstore.accept(x)\nassert store.reset()\n'
    b = a.replace('assert store.reset()', 'store.reset()')
    binding = parsed_materials({'a': a, 'b': b})
    eligible = {source: [{'start': 0, 'end': len(text), 'carrier': source}] for source, text in [('a', a), ('b', b)]}
    result = build_relation_edits(binding, eligible, site_mode='profile', policies=('complete_small',), representatives=1)
    moves = [row for row in result['emitted'] if row['action'] == 'move_observation']
    assert moves
    assert all(row['members'][0][1] == 'a' for row in moves)


def test_empty_literal_shapes_use_exclusive_parser_end_and_preserve_type():
    text = 'consume({})\nconsume([])\nconsume("")\nconsume(b"")\n'
    binding = parsed_materials({'a': text})
    index = RelationEditIndex(binding, {})
    shapes = {}
    for literal in ('{}', '[]', '""', 'b""'):
        start = text.index(literal)
        shapes[literal] = index.syntax_shape('a', [start, start + len(literal)])
    assert shapes['{}'][0] == 'dictionary'
    assert shapes['[]'][0] == 'list'
    assert shapes['""'][:2] == ['string', 'text']
    assert shapes['b""'][:2] == ['string', 'bytes']
    assert len({str(shape) for shape in shapes.values()}) == 4
    assert all(index.operation(member[1:])['name'] == 'consume' for member in binding.conditions)


def test_slice_carrier_scope_admits_related_helper_but_not_isolated_same_source_view():
    a = ('from lib import compile_program\n'
         'def helper(code):\n return compile_program(code)\n'
         'def test_run():\n return helper("x")\n')
    b = a.replace('compile_program(code)', 'compile_program(code, mode=True)')
    helper_start, test_start = a.index('def helper'), a.index('def test_run')
    binding = parsed_materials({'a': a, 'b': b}, [('a', helper_start, test_start)])
    eligible = {'a': [{'start': test_start, 'end': len(a), 'carrier': 'test_run'}]}
    body = RelationEditIndex(binding, eligible, carrier_scope='body')
    sliced = RelationEditIndex(binding, eligible, carrier_scope='slice')
    helpers = [member for member in binding.conditions if member[1] == 'a' and
               body.operation(member[1:])['name'] == 'compile_program']
    assert {member[0] for member in helpers} == {0, 2}
    assert all(not body.eligible_carriers(member) for member in helpers)
    assert all(sliced.eligible_carriers(member) == (['test_run'] if member[0] == 0 else []) for member in helpers)
    result = build_relation_edits(binding, eligible, policies=('first',), carrier_scope='slice')
    helper_edits = [row for row in result['emitted'] if body.operation(tuple(row['members'][0][1:]))['name'] == 'compile_program']
    assert helper_edits
    assert all(row['members'][0][0] == 0 for row in helper_edits)
    assert result['metrics']['carrier_scope'] == 'slice'
