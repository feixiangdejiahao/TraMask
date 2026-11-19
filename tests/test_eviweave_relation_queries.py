"""Real parser checks for factored port relations and historical support."""
import json

import pytest

from eviweave.comparison import BehaviorComparison
from eviweave.evidence import SourceGraph
from eviweave.relation_queries import (
    align_members, align_query_members, build_relation_queries, select_members, select_query_members,
)
from eviweave.slice_behavior import indexes


def build(texts, anchors=(), path='test.py', paths=None):
    sources, views = {}, []
    for number, text in enumerate(texts):
        source = str(number)
        graph = SourceGraph({'id': source, 'path': path if paths is None else paths[number],
                             'raw': text.encode()})
        assert not graph.issues
        behavior = indexes(graph)[0]
        sources[source] = graph, behavior
        views.append({'id': number, 'source': source, 'context': ['execution', number],
                      'nodes': set(range(len(graph.nodes))),
                      'anchors': {(source, op['id']) for op in behavior.operations
                                  if (number, op['name']) in anchors}})
    comparison = BehaviorComparison(sources, views)
    return comparison, build_relation_queries(comparison)


def api_for(result, member):
    return result['classes'][result['profiles'][member['profile']]['class']]['api']


def test_go_import_namespaces_distinguish_same_names_and_keep_aliases():
    comparison, result = build([
        'package p\nimport req "github.com/stretchr/testify/require"\n'
        'func f(t T,s string) { req.Contains(t,s,"x") }\n',
        'package p\nimport r "github.com/stretchr/testify/require"\n'
        'func f(t T,s string) { r.Contains(t,s,"x") }\n',
        'package p\nimport "strings"\nfunc f(s string) { strings.Contains(s,"x") }\n',
    ], {(0, 'Contains')}, path='check.go')
    query = next(q for q in result['queries'] if q['kind'] == 'root'
                 and q['relation']['api_status'] == 'resolved')
    selected = select_query_members(result, query, 'right')
    assert {result['members'][m]['view'] for m in selected} == {0, 1}


def test_go_local_receiver_does_not_inherit_an_import_namespace():
    _, result = build([
        'package p\nimport "strings"\nfunc f(strings S) { strings.Contains("x") }\n',
    ], path='check.go')
    calls = [api_for(result, m) for m in result['members']
             if api_for(result, m)['spelling'] == 'strings.Contains']
    assert calls and all(api['status'] == 'nominal' for api in calls)


def test_import_aliases_align_but_same_named_different_apis_stay_separate():
    comparison, result = build([
        'from json import loads as parse\nparse("{}")\n',
        'import json as j\nj.loads("[]")\n',
        'from yaml import loads\nloads("[]")\n',
    ], {(0, 'parse')})
    queries = [query for query in result['queries'] if query['kind'] == 'root']
    assert len(queries) == 1
    right = select_query_members(result, queries[0], 'right')
    assert {result['members'][identity]['view'] for identity in right} == {0, 1}
    left = select_query_members(result, queries[0], 'left')[0]
    donor = next(identity for identity in right if result['members'][identity]['view'] == 1)
    assert align_members(comparison, result, left, donor)['api_correspondence'] == 'source_backed'
    json.dumps(result)


def test_receiver_producer_provenance_survives_variable_renaming():
    _, result = build([
        'from api import Box\nx=Box()\nx.read()\n',
        'from api import Box\nrenamed=Box()\nrenamed.read()\n',
        'from other import Box\nx=Box()\nx.read()\n',
    ], {(0, 'read')})
    readers = {row['view']: api_for(result, row) for row in result['members']
               if api_for(result, row)['spelling'].endswith('.read')}
    assert readers[0]['key'] == readers[1]['key']
    assert readers[0]['key'] != readers[2]['key']
    assert readers[0]['status'] == 'provenance'
    query = next(query for query in result['queries']
                 if query['kind'] == 'root' and query['relation']['api'] == readers[0]['lookup'])
    assert 'receiver_dispatch_not_established' in query['unknowns']


def test_historical_edge_migrates_across_materials_without_forging_history():
    comparison, result = build([
        'from api import make\nx=make()\n',
        'from api import make, consume\ny=make()\nconsume(y)\n',
    ], {(0, 'make')})
    query = next(query for query in result['queries']
                 if query['kind'] == 'relation_transfer' and query['relation']['direction'] == 'output')
    left, right = [select_query_members(result, query, side) for side in ('left', 'right')]
    assert {result['members'][identity]['view'] for identity in left} == {0}
    assert {result['members'][identity]['view'] for identity in right} == {1}
    for edge in result['historical_edges'].values():
        assert edge['producer'][0] == edge['consumer'][0] == edge['source']
        assert edge['views'] == [1]
        assert edge['root_graph_edges']
    assert 'cross_material_connection_not_established' in query['unknowns']
    aligned = align_query_members(comparison, result, query, left[0], right[0])
    transfer = aligned['transfers'][0]
    historical_anchor = result['members'][transfer['historical_anchor']]
    assert api_for(result, historical_anchor)['spelling'] == 'make'
    assert transfer['alignment']['api_correspondence'] == 'source_backed'
    assert transfer['other_endpoint'] == right[0]
    assert result['metrics']['concrete_pairs_materialized'] == 0


def test_captured_cross_scope_edge_is_retained_with_original_uncertainty():
    comparison, result = build([
        'from api import make, consume\nx=make()\ndef later():\n consume(x)\n',
    ], {(0, 'make')})
    edge = next(edge for edge in result['historical_edges'].values()
                if edge['consumer_api']['spelling'] == 'consume')
    producer, consumer = [comparison.index.operations[tuple(edge[endpoint])]
                          for endpoint in ('producer', 'consumer')]
    assert producer['scope'] != consumer['scope']
    support = [result['graph_edges'][identity] for identity in edge['root_graph_edges']]
    assert any(row['certainty'] != 'static_dependency' or row['unknowns'] for row in support)


def test_joint_fact_support_intersects_inside_each_original_profile():
    _, result = build([
        'from api import send\nsend(1,2)\n',
        'from api import send\nsend(3,4)\n',
    ], {(0, 'send')})
    roots = [row for row in result['members'] if api_for(result, row)['spelling'] == 'send']
    first, second = [result['profiles'][row['profile']] for row in roots]
    a = next(row for row in first['facets'] if row['address'] == ['port', 'positional:0'])
    b = next(row for row in second['facets'] if row['address'] == ['port', 'positional:1'])
    domains = [row['profile'] for row in roots]
    assert select_members(result, domains, [[a['address'], a['exact']]])
    assert select_members(result, domains, [[b['address'], b['exact']]])
    assert not select_members(result, domains, [[a['address'], a['exact']], [b['address'], b['exact']]])


def test_unresolved_nominal_domains_are_candidates_without_api_identity():
    comparison, result = build(['send(1)\n', 'send(2)\n'], {(0, 'send')})
    members = result['members']
    assert api_for(result, members[0])['key'] != api_for(result, members[1])['key']
    query = next(query for query in result['queries'] if query['kind'] == 'root')
    assert 'api_correspondence_not_established' in query['unknowns']
    assert align_members(comparison, result, 0, 1)['api_correspondence'] == 'not_established'


def test_edges_name_the_actual_input_port_instead_of_slice_wide_producers():
    _, result = build([
        'from api import make, other, consume\nx=make()\ny=other()\nconsume(y,x)\n',
    ], {(0, 'make')})
    edges = [edge for edge in result['historical_edges'].values()
             if edge['consumer_api']['spelling'] == 'consume']
    assert {(edge['producer_api']['spelling'], edge['port']) for edge in edges} == {
        ('other', 'positional:0'), ('make', 'positional:1')}


def test_root_neighborhood_keeps_same_named_producer_api_identities():
    comparison, result = build([
        'from json import loads\nfrom api import send\nsend(loads("{}"))\n',
        'from yaml import loads\nfrom api import send\nsend(loads("{}"))\n',
    ], {(0, 'send')})
    roots = [row for row in result['members'] if api_for(result, row)['spelling'] == 'send']
    profiles = [result['profiles'][row['profile']] for row in roots]
    assert profiles[0]['class'] != profiles[1]['class']
    endpoint_facts = [next(facet for facet in profile['facets']
                           if facet['address'] == ['endpoint_api', 'inputs', 'positional:0'])
                      for profile in profiles]
    assert endpoint_facts[0]['shape'] != endpoint_facts[1]['shape']
    identities = [identity for identity, row in enumerate(result['members']) if row in roots]
    assert align_members(comparison, result, *identities)['endpoint_api_difference']


def test_nominal_and_resolved_roots_retain_unproved_correspondence_both_ways():
    for anchor in [0, 1]:
        _, result = build(['send(1)\n', 'from api import send\nsend(2)\n'], {(anchor, 'send')})
        candidates = [query for query in result['queries'] if query['kind'] == 'root'
                      and 'api_correspondence_not_established' in query['unknowns']]
        assert any(1 - anchor in {result['members'][identity]['view']
                                  for identity in select_query_members(result, query, 'right')}
                   for query in candidates)


def test_nominal_seed_can_borrow_edge_at_a_resolved_historical_anchor():
    comparison, result = build([
        'make()\n', 'from api import make, consume\nx=make()\nconsume(x)\n',
    ], {(0, 'make')})
    query = next(query for query in result['queries'] if query['kind'] == 'relation_transfer')
    left, right = [select_query_members(result, query, side)[0] for side in ('left', 'right')]
    transfer = align_query_members(comparison, result, query, left, right)['transfers'][0]
    assert transfer['alignment']['api_correspondence'] == 'not_established'
    assert 'api_correspondence_not_established' in transfer['unknowns']


def test_shadowing_an_import_does_not_resolve_the_parameter_as_that_api():
    _, result = build(['import json as j\ndef f(j):\n return j.loads("x")\n'])
    reader = next(row for row in result['members'] if api_for(result, row)['spelling'] == 'j.loads')
    assert api_for(result, reader)['status'] == 'nominal'


def test_wrapped_dependency_keeps_ancestor_path_without_claiming_value_flow():
    _, result = build([
        'from api import make, consume\nx=make()\nwrapped=[x]\nconsume(wrapped)\n',
    ], {(0, 'make')})
    edge = next(edge for edge in result['historical_edges'].values()
                if edge['consumer_api']['spelling'] == 'consume')
    path = [result['graph_edges'][identity] for identity in edge['root_graph_edges']]
    assert 'construction_input' in {row['kind'] for row in path}
    assert edge['kind'] == 'static_dependency_to_port'
    assert 'dependency_does_not_establish_value_identity' in edge['unknowns']


def test_two_producers_in_one_port_have_separate_support_paths():
    _, result = build([
        'from api import make, other, consume\nconsume(make()+other())\n',
    ], {(0, 'make')})
    edges = [edge for edge in result['historical_edges'].values()
             if edge['consumer_api']['spelling'] == 'consume']
    assert len(edges) == 2
    assert all(edge['port'] == 'positional:0' for edge in edges)
    supports = [set(edge['root_graph_edges']) for edge in edges]
    assert not supports[0] & supports[1]
    for edge in edges:
        assert all(row['from'] == edge['producer'][1]
                   for row in [result['graph_edges'][identity] for identity in edge['root_graph_edges']])


def test_separate_context_views_cannot_jointly_witness_a_historical_edge():
    text = 'from api import make, consume\nx=make()\nconsume(x)\n'
    graph = SourceGraph({'id': 's', 'path': 'test.py', 'raw': text.encode()})
    behavior = indexes(graph)[0]
    ops = {op['name']: op for op in behavior.operations if op['kind'] == 'call'}
    views = [{'id': number, 'source': 's', 'context': ['execution', number],
              'nodes': {ops[name]['statement']},
              'anchors': {('s', ops[name]['id'])} if number == 0 else set()}
             for number, name in enumerate(['make', 'consume'])]
    result = build_relation_queries(BehaviorComparison({'s': (graph, behavior)}, views))
    assert not result['historical_edges']


def test_same_named_endpoints_in_different_views_keep_their_actual_joint_support():
    text = ('from api import send\nimport json\nimport yaml\n'
            'first=json.loads("{}")\nsecond=yaml.loads("{}")\nsend(first or second)\n')
    graph = SourceGraph({'id': 's', 'path': 'test.py', 'raw': text.encode()})
    behavior = indexes(graph)[0]
    send = next(op for op in behavior.operations if op['name'] == 'send')
    loads = [op for op in behavior.operations if op['kind'] == 'call' and op['name'] == 'loads']
    views = [{'id': number, 'source': 's', 'context': ['execution', number],
              'nodes': {send['statement'], producer['statement']},
              'anchors': {('s', send['id'])} if number == 0 else set()}
             for number, producer in enumerate(loads)]
    comparison = BehaviorComparison({'s': (graph, behavior)}, views)
    roots = [record for record in comparison.records if record['key'] == ('s', send['id'])]
    assert roots[0]['roles'] == roots[1]['roles']  # The old cache key collided.
    result = build_relation_queries(comparison)
    members = [row for row in result['members'] if row['key'] == ['s', send['id']]]
    profiles = [result['profiles'][row['profile']] for row in members]
    assert profiles[0]['class'] != profiles[1]['class']
    for member, producer in zip(members, loads):
        support = [row for row in result['endpoint_supports'][member['endpoint_support']]
                   if row['direction'] == 'inputs']
        assert [row['key'] for row in support] == [['s', producer['id']]]


def test_lexical_candidates_require_unique_reaching_declaration_support():
    for text, expected in [
        ('def send(x): return x\nsend(1)\n', 'resolved'),
        ('def send(x): return x\nsend=other\nsend(1)\n', 'nominal'),
        ('def send(x): return x\nif flag:\n def send(x): return x+1\nsend(1)\n', 'nominal'),
    ]:
        comparison, result = build([text], {(0, 'send')})
        reader = next(row for row in result['members'] if api_for(result, row)['name'] == 'send')
        assert comparison.index.operations[tuple(reader['key'])]['targets']
        assert api_for(result, reader)['status'] == expected
        if expected == 'nominal':
            assert api_for(result, reader)['hints']['lexical_candidates']


def test_python_dotted_import_binds_the_first_component_without_as():
    _, result = build([
        'import os.path\nos.path.join("a","b")\n',
        'import os.path as p\np.join("a","b")\n',
        'from os.path import join as j\nj("a","b")\n',
    ], {(0, 'join')})
    roots = [api_for(result, row) for row in result['members']
             if api_for(result, row)['name'] in {'join', 'j'}]
    assert len(roots) == 3
    assert all(api['status'] == 'resolved' for api in roots)
    assert all(api['identity'] == ['call', 'import', 'os.path.join'] for api in roots)


def test_relative_imports_preserve_package_context_as_unresolved_evidence():
    _, result = build(['from .api import send\nsend(1)\n'] * 2,
                      {(0, 'send')}, paths=['package_a/test.py', 'package_b/test.py'])
    roots = [api_for(result, row) for row in result['members']]
    assert len(roots) == 2
    assert all(api['status'] == 'nominal' for api in roots)
    assert roots[0]['key'] != roots[1]['key']
    assert {api['hints']['relative_import_context'][0]['path'] for api in roots} == {
        'package_a/test.py', 'package_b/test.py'}
    assert all(api['basis'] == 'relative_import_context_not_resolved' for api in roots)
    query = next(query for query in result['queries'] if query['kind'] == 'root')
    assert 'api_correspondence_not_established' in query['unknowns']


def test_repeated_history_edges_read_a_constant_seed_domain_once_per_query():
    donor = 'from api import make, consume\n' + ''.join(
        f'x{number}=make({number})\nconsume(x{number})\n' for number in range(25))
    _, result = build(['from api import make\nmake(1)\nmake(2)\nmake(3)\n', donor], {(0, 'make')})
    assert len(result['historical_edges']) == 25
    assert len(result['queries']) == 2
    assert result['metrics']['left_domain_postings_read'] == 6
    assert result['metrics']['concrete_pairs_materialized'] == 0


def test_flow_lifting_changes_initiators_without_removing_members_or_history():
    comparison, lifted = build([
        'from api import make, consume\nx=make()\nconsume(x)\n',
    ], {(0, 'make')})
    anchored = build_relation_queries(comparison, lift_flow=False)
    assert anchored['members'] == lifted['members']
    assert anchored['profiles'] == lifted['profiles']
    assert anchored['endpoint_supports'] == lifted['endpoint_supports']
    assert anchored['classes'] == lifted['classes']
    assert anchored['historical_edges'] == lifted['historical_edges']
    assert anchored['graph_edges'] == lifted['graph_edges']

    def root_names(result):
        return {api_for(result, result['members'][identity])['name']
                for query in result['queries'] if query['kind'] == 'root'
                for identity in select_query_members(result, query, 'left')}

    assert root_names(anchored) == {'make'}
    assert root_names(lifted) == {'make', 'consume'}
    output = next(query for query in anchored['queries']
                  if query['kind'] == 'relation_transfer' and query['relation']['direction'] == 'output')
    assert output['left_selection'] == 'anchor'
    left, right = [select_query_members(anchored, output, side)[0] for side in ('left', 'right')]
    assert align_query_members(comparison, anchored, output, left, right)['transfers']
    assert anchored['metrics']['initiating_members'] == 1
    assert lifted['metrics']['initiating_members'] == 2


def test_anchor_policy_filters_nonanchor_flow_members_inside_a_shared_profile():
    comparison, _ = build(['from api import make\nmake(1)\n'], {(0, 'make')})
    view = comparison.views[0]
    comparison = BehaviorComparison(comparison.sources, [view, {**view, 'id': 1}])
    first, second = comparison.records
    first['anchor'], first['flow_anchor'] = True, True
    second['anchor'], second['flow_anchor'] = False, True
    result = build_relation_queries(comparison, lift_flow=False)
    assert result['members'][0]['profile'] == result['members'][1]['profile']
    query = next(query for query in result['queries'] if query['kind'] == 'root')
    assert select_query_members(result, query, 'left') == [0]
    assert select_query_members(result, query, 'right') == [0, 1]
    with pytest.raises(AssertionError):
        align_query_members(comparison, result, query, 1, 0)


def test_cloned_code_shares_semantic_profiles_without_coordinate_api_differences():
    text = 'from api import make,send\nx=make(1)\nsend(x)\n'
    comparison, result = build([text, text], {(0, 'send')})
    senders = [(identity, row) for identity, row in enumerate(result['members'])
               if api_for(result, row)['name'] == 'send']
    assert len(senders) == 2
    assert senders[0][1]['profile'] == senders[1][1]['profile']
    assert senders[0][1]['endpoint_support'] != senders[1][1]['endpoint_support']
    for _, member in senders:
        support = result['endpoint_supports'][member['endpoint_support']]
        assert {row['key'][0] for row in support} == {member['key'][0]}
    aligned = align_members(comparison, result, *(identity for identity, _ in senders))
    assert aligned['endpoint_api_difference'] == []


def test_same_api_producers_retain_shared_versus_separate_port_topology():
    _, result = build([
        'from api import make,send\nx=make(1)\ny=make(1)\nsend(x,x)\n',
        'from api import make,send\nx=make(1)\ny=make(1)\nsend(x,y)\n',
    ], {(0, 'send')})
    senders = [row for row in result['members'] if api_for(result, row)['name'] == 'send']
    profiles = [result['profiles'][member['profile']] for member in senders]
    assert profiles[0]['class'] != profiles[1]['class']
    topology = [[row['endpoint'] for row in profile['endpoint_relations']
                 if row['direction'] == 'inputs'] for profile in profiles]
    assert topology == [[0, 0], [0, 1]]


def test_endpoint_topology_does_not_use_producer_source_position_to_break_ties():
    comparison, result = build([
        'from api import make,send\na=make(1)\nb=make(1)\nsend(a+b,a)\n',
        'from api import make,send\nb=make(1)\na=make(1)\nsend(a+b,a)\n',
    ], {(0, 'send')})
    senders = [(identity, row) for identity, row in enumerate(result['members'])
               if api_for(result, row)['name'] == 'send']
    profiles = [result['profiles'][member['profile']] for _, member in senders]
    assert profiles[0]['endpoint_relations'] == profiles[1]['endpoint_relations']
    assert not align_members(comparison, result, *(identity for identity, _ in senders))['endpoint_api_difference']
