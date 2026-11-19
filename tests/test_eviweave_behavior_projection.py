"""S/I/O projections use real parser/data-flow facts and keep source material."""
import json

import pytest

from eviweave.behavior_projection import (
    ProjectionIndex, carrier_connections, cluster_packages, operations_for_view,
    project_input, project_view, same_operation_difference, select_representatives,
)
from eviweave.evidence import SourceGraph


def source(code, suffix='.py', name='example'):
    graph = SourceGraph({'id': name, 'path': name + suffix, 'raw': code.encode()})
    assert not graph.issues
    return graph


def project(graph, name, *, selected=None, view_id='view', context=None):
    if selected is None:
        selected = [n['id'] for n in graph.nodes]
    operation = next(op for op in operations_for_view(graph, selected)
                     if op['kind'] == 'call' and op['name'] == name)
    return project_view(graph, selected, operation['id'], view_id=view_id, context=context)


def test_setup_input_overlap_and_assertion_operands_are_kept():
    graph = source('''def test(body):
    response = Response(body)
    response.consume()
    assert response.closed == True
''')
    row = project(graph, 'consume')
    constructor = next(n['id'] for n in graph.nodes if graph.text(n['ast']).startswith('response ='))
    assert constructor in row['roles']['setup']
    assert constructor in row['roles']['input']
    observation = row['observations'][0]
    read = lambda span: graph.raw[span[0]:span[1]].decode()
    assert [read(span) for span in observation['q']] == ['response.closed']
    assert observation['p'] == '=='
    assert [read(span) for span in observation['e']] == ['True']
    assert observation['position'] == 'source_after_root'
    assert row['query_terms']['constructors'] == ['Response']
    assert 'closed' in row['query_terms']['fields']
    assert 'consume' not in row['query_terms']['fields']
    assert 'assert' not in row['query_terms']['operations']
    assert len(row['nodes']) == len(graph.nodes)
    json.dumps(row)


def test_jsx_properties_and_children_are_static_construction_ports():
    graph = source('''import * as UI from './ui.js';
const input = <UI.Frame enabled limit={size} {...props}><UI.Leaf label="A" />{extra}</UI.Frame>;
render(input);
''', suffix='.tsx')
    index = ProjectionIndex(graph)
    frame = next(op for op in index.operations.values()
                 if op['kind'] == 'jsx_element' and op['name'] == 'Frame')
    leaf = next(op for op in index.operations.values()
                if op['kind'] == 'jsx_element' and op['name'] == 'Leaf')
    assert [p['role'] for p in leaf['arguments']] == ['property:0:label']
    row = index.project(range(len(graph.nodes)), frame['id'])
    assert [p['role'] for p in row['operation']['ports']] == [
        'property:0:enabled', 'property:1:limit', 'spread:2', 'child:0', 'child:1']
    assert 'jsx_component_identity_and_rendering_not_established' in row['unknowns']
    assert 'expanded_jsx_properties' in row['unknowns']
    assert any(edge['from'] == leaf['id'] and edge['to'] == frame['id']
               and edge['kind'] == 'operand_value' for edge in index.relations.edges)
    assert len([op for op in index.operations.values()
                if op['kind'] == 'member_read' and op['name'] == 'Frame']) == 1


def test_jsx_duplicate_properties_spread_order_and_fragment_survive_projection():
    graph = source('''const input = <><Frame {...first} value="before" {...second} value="after" /><Leaf /></>;
render(input);
''', suffix='.tsx')
    index = ProjectionIndex(graph)
    frame = next(op for op in index.operations.values() if op['name'] == 'Frame')
    row = index.project(range(len(graph.nodes)), frame['id'])
    assert [(port['role'], port['text']) for port in row['operation']['ports']] == [
        ('spread:0', '...first'), ('property:1:value', '"before"'),
        ('spread:2', '...second'), ('property:3:value', '"after"')]
    assert {'input:property:1:value', 'input:property:3:value', 'input:spread:0',
            'input:spread:2'} <= row['facts'].keys()
    fragment = next(op for op in index.operations.values() if op['name'] == '<fragment>')
    assert fragment['callee'] is None
    fragment_row = index.project(range(len(graph.nodes)), fragment['id'])
    assert [port['role'] for port in fragment_row['operation']['ports']] == ['child:0', 'child:1']


def test_jsx_expression_child_keeps_its_producer_connection():
    graph = source('const input = <Pane value={makeValue()}>{makeChild()}</Pane>;\n', suffix='.tsx')
    index = ProjectionIndex(graph)
    parent = next(op for op in index.operations.values() if op['kind'] == 'jsx_element')
    row = index.project(range(len(graph.nodes)), parent['id'])
    child = next(port for port in row['operation']['ports'] if port['role'] == 'child:0')
    attribute = next(port for port in row['operation']['ports'] if port['role'].startswith('property:'))
    assert child['text'] == 'makeChild()'
    assert child['producer_names'] == ['makeChild']
    assert attribute['producer_names'] == ['makeValue']
    child_operation = next(op for op in index.operations.values() if op['name'] == 'makeChild')
    assert child_operation['id'] in child['producer_operations']
    assert any(edge['from'] == child_operation['id'] and edge['to'] == parent['id']
               and edge['kind'] == 'operand_value' and edge['evidence']['port'] == 'child:0'
               for edge in index.relations.edges)


def test_jsx_comments_do_not_replace_attribute_or_child_values():
    graph = source('''const size = 10;
const input = <Pane width /* name trivia */ ={size} height={/* value trivia */ makeSize()}>
  {/* comment child */}{/* child trivia */ makeChild()}
</Pane>;
''', suffix='.tsx')
    index = ProjectionIndex(graph)
    root = next(op for op in index.operations.values() if op['kind'] == 'jsx_element')
    row = index.project(range(len(graph.nodes)), root['id'])
    width = next(port for port in row['operation']['ports'] if port['role'].endswith(':width'))
    height = next(port for port in row['operation']['ports'] if port['role'].endswith(':height'))
    child = next(port for port in row['operation']['ports'] if port['text'] == 'makeChild()')
    assert width['text'] == 'size' and width['visible_definitions']
    assert height['text'] == 'makeSize()' and height['producer_names'] == ['makeSize']
    assert child['producer_names'] == ['makeChild']
    assert not any('comment child' in port['text'] for port in row['operation']['ports'])
    assert graph.raw[slice(*row['operation']['range'])].startswith(b'<Pane width /* name trivia */')


def test_same_graph_slice_shares_behavior_and_keeps_execution_contexts_distinct():
    graph = source('''def test(body):
    response = Response(body)
    response.consume()
    assert response.closed == True
''')
    selected = [n['id'] for n in graph.nodes]
    index = ProjectionIndex(graph)
    root = next(op['id'] for op in index.behavior.operations if op['name'] == 'consume')
    first = index.project(selected, root, view_id='first', context='execution-one')
    first.update(graph='graphs/0.json.gz', material_source='historical-source-one')
    second = index.project(reversed(selected), root, view_id='second', context='execution-two')
    expected = ProjectionIndex(graph).project(selected, root, view_id='second', context='execution-two')
    assert second == expected
    assert first['id'] == 'first' and first['context'] == 'execution-one'
    assert second['id'] == 'second' and second['context'] == 'execution-two'
    assert 'material_source' not in second and 'graph' not in second
    for field in ('operation', 'roles', 'facts', 'shape_facts', 'observations'):
        assert first[field] is second[field]


def test_missing_view_node_does_not_leak_consumer_into_internal_facts():
    graph = source('r = Response()\nr.consume()\nassert r.closed\nr.close()\n')
    close_node = next(n['id'] for n in graph.nodes if graph.text(n['ast']) == 'r.close()')
    selected = [n['id'] for n in graph.nodes if n['id'] != close_node]
    index = ProjectionIndex(graph)
    root = next(op['id'] for op in operations_for_view(graph, selected)
                if op['kind'] == 'call' and op['name'] == 'consume')
    row = index.project(selected, root)
    assert 'close' not in row['query_terms']['operations']
    assert close_node not in set().union(*(set(x) for x in row['roles'].values()))
    visible = {op['id'] for op in operations_for_view(graph, selected)}
    visible.update(d['id'] for d in index.behavior.definitions if d['statement'] in selected)
    close = {op['id'] for op in index.behavior.operations if op['statement'] == close_node}
    assert all(not (edge['from'] in close or edge['to'] in close)
               for number in row['relation_ids'] for edge in [index.relations.edges[number]])
    assert all(edge['from'] in visible or edge['to'] in visible
               for number in row['external_relation_ids'] for edge in [index.relations.edges[number]])


def test_exception_and_success_observations_have_different_phase():
    success = project(source('def f(r):\n r.consume()\n assert r.closed\n', name='success'), 'consume')
    error = project(source('def f(r):\n try:\n  r.consume()\n except ValueError:\n  assert r.closed\n',
                           name='error'), 'consume')
    observation = error['observations'][0]
    assert any(frame[0:2] == ['try', 'except_clause'] for frame in observation['phase'])
    assert observation['activation'] == 'not_established'
    difference = same_operation_difference(success, error)
    assert 'phase' in difference['changed']
    assert any(address.startswith('observation:') for address in difference['changed'])
    assert len(difference['bundle']) == len(difference['changed'])


def test_alpha_mapping_is_shared_between_ports_and_observation():
    a = project(source('def f(a,b):\n consume(a,b)\n assert a == b\n', name='a'), 'consume')
    b = project(source('def f(x,y):\n consume(x,y)\n assert x == y\n', name='b'), 'consume')
    c = project(source('def f(x,y):\n consume(x,y)\n assert y == x\n', name='c'), 'consume')
    assert a['exact_signature'] == b['exact_signature']
    assert not same_operation_difference(a, b)['changed']
    assert same_operation_difference(a, c)['changed']


def test_rebinding_to_a_new_value_does_not_relate_old_operation_to_new_observation():
    row = project(source('a=[]\na.append(1)\na=[]\nassert not a\n'), 'append')
    assert not row['observations']


def test_captured_cells_are_distinct_from_fresh_separate_cells():
    shared = source('''def build():
    state=[]
    def writer():
        state.append(1)
    def reader():
        return state[0]
    return clone([writer,reader])
''')
    row = project(shared, 'clone')
    captures = [r for r in row['identity'] if r['captured']]
    by_cell = {}
    for read in captures:
        by_cell.setdefault(read['cell'], set()).add(read['operation'])
    assert any(len(operations) >= 2 for operations in by_cell.values())
    assert any('lexical_cell_value_at_invocation' in r['unknowns'] for r in captures)


def test_custom_check_helper_is_an_observation_candidate_from_its_body():
    row = project(source('''def check(name,cond):
    if not cond:
        raise AssertionError(name)
response=Response()
response.consume()
check("closed", response.closed)
'''), 'consume')
    assert any(o['kind'] == 'callee_observation_candidate' for o in row['observations'])


@pytest.mark.parametrize('suffix,code,operation', [
    ('.py', 'def f(r):\n r.consume()\n assert r.closed\n', 'consume'),
    ('.ts', 'function f(r: Response) { r.consume(); expect(r.closed).toBe(true); }', 'consume'),
    ('.js', 'function f(r) { r.consume(); assert.equal(r.closed, true); }', 'consume'),
    ('.go', 'package p\nfunc f(t T,r R) { r.Consume(); require.Equal(t,true,r.Closed) }', 'Consume'),
    ('.rs', 'fn f(r: Response) { r.consume(); assert!(r.closed); }', 'consume'),
])
def test_projection_retains_real_parser_nodes_across_languages(suffix, code, operation):
    graph = source(code, suffix)
    row = project(graph, operation)
    assert {n['id'] for n in row['nodes']} == {n['id'] for n in graph.nodes}
    assert row['observations']
    assert row['signature']
    json.dumps(row)


@pytest.mark.parametrize('expression,operation,observed,expected', [
    ('println!()', 'println', [], []),
    ('println!(  )', 'println', [], []),
    ('println!("value",)', 'println', ['"value"'], []),
    ('assert_eq!(1, 1,)', 'assert_eq', ['1'], ['1']),
])
def test_rust_macro_observation_keeps_the_call_without_inventing_empty_arguments(
        expression, operation, observed, expected):
    graph = source('fn main() { ' + expression + '; }', '.rs')
    row = project(graph, operation)
    observation, = row['observations']
    text = lambda span: graph.raw[span[0]:span[1]].decode()
    assert text(row['operation']['range']) == expression
    assert [text(span) for span in observation['q']] == observed
    assert [text(span) for span in observation['e']] == expected
    assert all(start < end for start, end in observation['q'] + observation['e'])
    json.dumps(row)


def test_source_input_is_material_and_supports_nontext_bytes():
    row = project_input({'id': 'input', 'path': 'testdata/program.go', 'raw': b'package p\n',
                         'context': 'checker-run', 'origin': 'manifest#/input/0'})
    assert row['mode'] == 'source_input'
    assert row['execution'] == 'not_established'
    assert 'operation' not in row
    assert row['ranges'] == [[0, 10]]
    binary = project_input({'id': 'binary', 'path': 'fixture.bin', 'raw': b'\xff\x00',
                            'context': None, 'origin': 'blob'})
    assert binary['ranges'] == [[0, 2]]


def test_different_apis_connect_on_a_real_result_but_not_same_type_spelling():
    graph = source('r=build()\nx=r.read()\n')
    left = project(graph, 'build', view_id='a', context='run')
    right = project(graph, 'read', view_id='b', context='run')
    connections = carrier_connections(left, right)
    assert connections[0]['kind'] == 'result_to_port'
    assert connections[0]['port'] == 'receiver'
    assert connections[0]['execution'] == 'not_established'
    another = project(source('r=build()\nx=r.read()\n', name='another'), 'read', context='run')
    assert not carrier_connections(left, another)
    later = project(graph, 'read', context='later')
    assert not carrier_connections(left, later)
    with pytest.raises(AssertionError):
        same_operation_difference(left, right)


def test_multi_factor_differences_are_returned_in_one_bundle():
    a = project(source('r=Client(mode="buffered")\nr.consume(1)\nassert r.closed == False\n', name='a'), 'consume')
    b = project(source('r=Client(mode="live")\nr.consume(2)\nassert r.closed == True\n', name='b'), 'consume')
    difference = same_operation_difference(a, b)
    assert any(k.startswith('setup:') for k in difference['changed'])
    assert any(k.startswith('input:') for k in difference['changed'])
    assert any(k.startswith('observation:') for k in difference['changed'])
    assert difference['bundle']


def test_clustering_preserves_packages_and_does_not_cross_join_member_facts():
    graph = source('r=Client()\nr.consume(1)\n')
    a = project(graph, 'consume', view_id='a')
    b = {**a, 'id': 'b'}
    packages = [
        {'id': 'p1', 'materials': ['agent', 'donor1'], 'projections': ['a'], 'facts': ['setup']},
        {'id': 'p2', 'materials': ['agent', 'donor2'], 'projections': ['b'], 'facts': ['input']},
        {'id': 'p3', 'materials': ['agent', 'donor3'], 'projections': ['a'], 'facts': ['setup']},
    ]
    clusters = cluster_packages(packages, {'a': a, 'b': b})
    saved = {p['id']: p['materials'] for c in clusters for p in c['packages']}
    assert saved == {p['id']: p['materials'] for p in packages}
    assert all(not select_representatives(c, ['setup', 'input']) for c in clusters)
    setup = next(c for c in clusters if c['packages'][0]['facts'] == ['setup'])
    assert {p['id'] for p in select_representatives(setup)} == {'p1', 'p3'}


def test_guard_outside_view_is_explicitly_external():
    graph = source('def f(flag,r):\n if flag:\n  r.consume()\n')
    operation = next(op for op in operations_for_view(graph, range(len(graph.nodes)))
                     if op['name'] == 'consume' and op['kind'] == 'call')
    row = project_view(graph, [operation['statement']], operation['id'])
    assert row['external_conditions']
    assert not any(key.startswith('guard:') for key in row['facts'])


def test_parameter_values_share_cluster_without_losing_their_variants():
    a = project(source('r=Client()\nr.consume(1)\n', name='a'), 'consume', view_id='a')
    b = project(source('r=Client()\nr.consume(2)\n', name='b'), 'consume', view_id='b')
    assert a['signature'] == b['signature']
    assert a['exact_signature'] != b['exact_signature']
    packages = [
        {'id': 'one', 'materials': ['source-one'], 'projections': ['a'],
         'facts': ['shape:' + a['signature'], 'exact:' + a['exact_signature']]},
        {'id': 'two', 'materials': ['source-two'], 'projections': ['b'],
         'facts': ['shape:' + b['signature'], 'exact:' + b['exact_signature']]},
    ]
    clusters = cluster_packages(packages, {'a': a, 'b': b})
    assert len(clusters) == 1
    assert len({p['variant'] for p in clusters[0]['packages']}) == 2
    assert {p['id'] for p in select_representatives(clusters[0])} == {'one', 'two'}
    assert {tuple(p['materials']) for p in clusters[0]['packages']} == {('source-one',), ('source-two',)}


def test_framework_registration_and_assertion_calls_are_not_query_operations():
    graph = source('test("consumes", () => { r.consume(); expect(r.closed).toBe(true); });', '.ts')
    row = project(graph, 'consume')
    assert row['query_terms']['operations'] == ['consume']
    assert row['query_terms']['fields'] == ['closed']


def test_roots_share_only_the_same_exact_visible_identity_domain():
    graph = source('r=Client()\na=r.consume(1)\nb=r.consume(2)\nassert a != b\n')
    nodes = [n['id'] for n in graph.nodes]
    roots = [op for op in operations_for_view(graph, nodes)
             if op['kind'] == 'call' and op['name'] == 'consume']
    index = ProjectionIndex(graph)
    first = index.project(nodes, roots[0]['id'])
    second = index.project(reversed(nodes), roots[1]['id'])
    assert first['nodes'] is second['nodes']
    assert first['identity'] is second['identity']
    assert len(index.domains) == 1
    independently_built = project_view(graph, nodes, roots[1]['id'])
    assert second == independently_built
    restricted = index.project([roots[1]['statement']], roots[1]['id'])
    assert len(index.domains) == 2
    assert restricted['nodes'] is not first['nodes']
    assert restricted['identity'] is not first['identity']
    assert {row['operation'] for row in restricted['identity']} <= {
        op['id'] for op in operations_for_view(graph, [roots[1]['statement']])}
