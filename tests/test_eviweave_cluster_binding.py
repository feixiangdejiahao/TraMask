import hashlib

import pytest

from eviweave.behavior import BehaviorIndex
from eviweave.behavior_clusters import BehaviorClusterIndex
from eviweave.cluster_binding import ClusterBindings, concrete_pair_masks, local_condition_row, read_cluster_bindings
from eviweave.comparison import index_views
from eviweave.evidence import SourceGraph
from eviweave.relational_alignment import ports
from eviweave.slice_behavior import write_behavior_graph


def parsed_bindings():
    sources, views, catalog = {}, {}, {}
    for identity, text in enumerate(['send(1,10)\n', 'send(11,10)\n', 'send(2,10)\n']):
        source = 'source' + str(identity)
        raw = text.encode()
        graph = SourceGraph({'id': source, 'path': 'test.py', 'raw': raw})
        assert not graph.issues
        sources[source] = graph, BehaviorIndex(graph)
        views[identity] = {'id': identity, 'source': source, 'nodes': set(range(len(graph.nodes))),
                           'anchors': set(), 'ranges': [[0, len(raw) - 1]], 'material_links': []}
        catalog[source] = {'path': 'test.py', 'text': text,
                           'sha256': hashlib.sha256(raw).hexdigest(), 'origin': {'historical_source': source}}
        views[identity]['sha256'] = catalog[source]['sha256']
    index, records = index_views(sources, list(views.values()))
    clusters = BehaviorClusterIndex(index)
    rows = [r for r in records if r['interface'] == ('call', 'send')]
    assert len({clusters.signature(r, 'ports') for r in rows}) == 1
    members = {7: [[r['view'], *r['key']] for r in rows]}
    conditions = [{'member': [r['view'], *r['key']], 'cluster': 7,
                   'anchor': r['anchor'], 'flow_anchor': r['flow_anchor'],
                   'ports': ports(index.operations[r['key']]),
                   'facts': sorted(clusters.facts(r))} for r in rows]
    return views, catalog, members, conditions


def test_real_parsed_condition_conjunction_keeps_member_correlation():
    views, sources, members, conditions = parsed_bindings()
    binding = ClusterBindings(members, [(7, 7)], views, sources, {}, conditions)
    first, second = [set(map(tuple, r['facts'])) for r in conditions[:2]]
    a, b = next(iter(first - second)), next(iter(second - first))
    assert binding.support(7, {a})
    assert binding.support(7, {b})
    assert not binding.support(7, {a, b})
    for row in conditions:
        assert tuple(row['member']) in binding.support(7, set(map(tuple, row['facts'])))


def test_concrete_binding_reads_exact_views_and_explicit_auxiliary_links():
    views, sources, members, conditions = parsed_bindings()
    views[0]['material_links'] = [{'material': 'input', 'relation': 'literal_path_version_candidate', 'via': 'input.json'}]
    documents = {'input': {'id': 'input', 'text': '{"n":1}', 'kind': 'file'},
                 'unlinked': {'id': 'unlinked', 'text': 'must not be selected', 'kind': 'output'}}
    binding = ClusterBindings(members, [(7, 7)], views, sources, documents, conditions)
    packet = binding.bind((7, 7), (members[7][0], members[7][1]))
    assert packet['material']['views'] == [0, 1]
    assert [r['source'] for r in packet['material']['code']] == ['source0', 'source1']
    assert [r['fragments'][0]['text'] for r in packet['material']['code']] == ['send(1,10)', 'send(11,10)']
    assert [r['document']['id'] for r in packet['material']['auxiliary_documents']] == ['input']
    assert len(packet['conditions']) == 2
    assert packet['conditions'][0]['ports'][0]['text'] == '1'
    assert packet['cross_material_binding_status'] == 'requires_composition'
    assert packet['left_member_seed_status'] == 'nonseed_member_in_shared_class'
    with pytest.raises(AssertionError, match='Occurrence'):
        binding.bind((7, 7), (members[7][0], [99, 'source0', 'absent']))


def test_concrete_candidate_masks_include_only_existing_class_queries():
    memberships = {1: [[0, 's', 'a'], [1, 't', 'b']], 2: [[2, 'u', 'c']], 3: [[3, 'v', 'd']]}
    assert concrete_pair_masks(memberships, [(1, 2), (2, 3)]) == {0: 1 << 2, 1: 1 << 2, 2: 1 << 3}


def test_reader_rejects_source_version_mismatch(tmp_path):
    views, sources, memberships, _ = parsed_bindings()
    for row in views.values():
        del row['nodes'], row['anchors']
    for name, data in [('sources', sources), ('views', views), ('memberships', memberships),
                       ('queries', [[7, 7]]), ('documents', {})]:
        write_behavior_graph(tmp_path / (name + '.json.gz'), data)
    assert read_cluster_bindings(tmp_path).material([0])['code'][0]['sha256'] == sources['source0']['sha256']
    sources['source0']['text'] = 'changed_version()\n'
    write_behavior_graph(tmp_path / 'sources.json.gz', sources)
    with pytest.raises(AssertionError, match='source version'):
        read_cluster_bindings(tmp_path)


def test_same_parsed_operation_keeps_only_consumers_visible_in_each_view():
    raw = b'x=make(1)\nconsume(x)\nother(x)\n'
    graph = SourceGraph({'id': 's', 'path': 'test.py', 'raw': raw})
    behavior = BehaviorIndex(graph)
    cutoff = raw.index(b'other')
    full_nodes = set(range(len(graph.nodes)))
    narrow_nodes = {n['id'] for n in graph.nodes if n['end'] <= cutoff}
    views = [{'id': 0, 'source': 's', 'nodes': full_nodes, 'anchors': set(), 'ranges': [[0, len(raw)]]},
             {'id': 1, 'source': 's', 'nodes': narrow_nodes, 'anchors': set(), 'ranges': [[0, cutoff]]}]
    index, records = index_views({'s': (graph, behavior)}, views)
    cluster = BehaviorClusterIndex(index)
    rows = [r for r in records if r['interface'] == ('call', 'make')]
    assert len(rows) == 2 and rows[0]['key'] == rows[1]['key']
    visible = {v['id']: {r['key'] for r in records if r['view'] == v['id']} for v in views}
    broad = local_condition_row(index, cluster, rows[0], views[0], visible[0])
    narrow = local_condition_row(index, cluster, rows[1], views[1], visible[1])
    assert broad['facts'] != narrow['facts']
    other = next(key for key, op in index.operations.items() if op['name'] == 'other')
    assert any(tuple(edge[1]) == other for edge in broad['outputs'])
    assert all(tuple(edge[1]) != other for edge in narrow['outputs'])
    assert any(f['kind'] == 'outputs' and tuple(f['endpoint']) == other for f in narrow['frontier_conditions'])


def test_visible_lexical_order_keeps_missing_receiver_definition_as_frontier():
    raw = b'def f():\n world=World()\n world.spawn()\n removed=factory()\n world.query(removed)\n'
    graph = SourceGraph({'id': 's', 'path': 'test.py', 'raw': raw})
    behavior = BehaviorIndex(graph)
    start = raw.index(b'world.spawn')
    nodes = {n['id'] for n in graph.nodes if n['start'] >= start}
    view = {'id': 0, 'source': 's', 'nodes': nodes, 'anchors': set(), 'ranges': [[start, len(raw)]]}
    index, records = index_views({'s': (graph, behavior)}, [view])
    record = next(r for r in records if r['interface'] == ('call', 'factory'))
    local = local_condition_row(index, BehaviorClusterIndex(index), record, view, {r['key'] for r in records})
    assert local['consumer_state']
    frontier = [f for f in local['frontier_conditions'] if f['kind'] == 'order_dependency_context']
    assert frontier
    assert any(row['range'][0] < start for f in frontier for row in f['outside_view'])
