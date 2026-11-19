"""H persistence retains concrete package membership and relation ownership."""
import pytest

from eviweave.behavior_projection import ProjectionIndex, operations_for_view
from eviweave.evidence import SourceGraph
from eviweave.material_package_io import read_material_packages, read_package_materials, write_material_packages
from eviweave.material_packages import build_packages
from eviweave.slice_behavior import read_behavior_graph


def _program(source, code):
    graph = SourceGraph({'id': source, 'path': source + '.py', 'raw': code.encode()})
    assert not graph.issues
    nodes = list(range(len(graph.nodes)))
    return {source + ':' + operation['name']:
            ProjectionIndex(graph).project(nodes, operation['id'], view_id=source + ':' + operation['name'])
            for operation in operations_for_view(graph, nodes) if operation['kind'] == 'call'}


def _result(*, multiple_roots=False):
    projections = {
        **_program('a', 'r=Client(mode="buffered")\nr.consume(1)\nassert not r.closed\n'),
        **_program('b', 'r=Client(mode="live")\nr.consume(2)\nassert r.closed\n'),
        **_program('c', 'r=Client()\nr.read()\n'),
    }
    seeds = [{'carrier': carrier, 'view': 'a',
              'projections': ['a:consume', 'a:Client'] if multiple_roots else ['a:consume'],
              'materials': ['view:a'],
              'query': {'names': [], 'owners': ['Client'] if multiple_roots else [],
                        'fields': ['payload'], 'paths': [], 'seed_sources': []}}
             for carrier in ['one', 'two']]
    matches = []
    for view, projection, name, producers in [('b', 'b:consume', 'consume', []),
                                               ('c', 'c:read', 'read', ['Client']),
                                               ('a-producer', 'a:Client', 'Client', [])]:
        matches.append({'view': view, 'projections': [projection],
                        'materials': ['view:a' if view == 'a-producer' else 'view:' + view],
                        'hit': {'source': projection.split(':')[0], 'kind': 'call', 'name': name,
                                'start': 0, 'end': 10000, 'basis': ['receiver_from_requested_producer'],
                                'receiver_producers': [{'producer': producer} for producer in producers],
                                'producer_inputs': [], 'owner_candidates': []}})
    if multiple_roots:
        matches[0]['projections'].append('b:Client')
    for view in ['d', 'e', 'input']:
        projections[view] = {'id': view, 'mode': 'source_input', 'signature': view, 'exact_signature': view}
        hit = {'source': view, 'kind': 'declaration', 'name': 'read', 'owner': 'Client',
               'input_interfaces': [], 'result_interfaces': [],
               'basis': ['interface_declaration'], 'start': 0, 'end': 1}
        if view == 'input':
            hit.update(kind='input_string', name='payload', basis=['input_literal'])
        matches.append({'view': view, 'projections': [view], 'materials': ['view:' + view], 'hit': hit})
    return build_packages(seeds, matches, projections)


def test_sourcegraph_result_roundtrips_all_values_order_and_relation_ownership(tmp_path):
    original = _result()
    path = tmp_path / 'packages.json.gz'
    write_material_packages(path, original)
    restored = read_material_packages(path)
    assert restored == original
    kinds = {relation['kind'] for package in original['packages'] for relation in package['relations']}
    assert {'same_operation_variant', 'producer_consumer', 'producer_consumer_candidate',
            'interface_material', 'input_material'} <= kinds
    same_material = [p for p in restored['packages'] if p['kind'] == 'pair' and p['materials'] == ['view:a']]
    assert same_material and all(any(r['kind'] == 'producer_consumer' for r in p['relations'])
                                 for p in same_material)

    old_packages = [*original['packages'], *original['variant_packages']['full'],
                    *original['variant_packages']['representative']]
    new_packages = [*restored['packages'], *restored['variant_packages']['full'],
                    *restored['variant_packages']['representative']]
    relation_identity = {}
    for old, new in zip(old_packages, new_packages, strict=True):
        for old_relation, new_relation in zip(old['relations'], new['relations'], strict=True):
            assert relation_identity.setdefault(id(old_relation), id(new_relation)) == id(new_relation)
    assert len(set(relation_identity.values())) == len(relation_identity)
    sources = {carrier: [r for p in restored['packages'] if p['kind'] == 'pair' and p['seed'] == carrier
                         for r in p['relations'] if r['kind'] == 'interface_material']
               for carrier in ['one', 'two']}
    assert sources['one'][0] == sources['two'][0]
    assert sources['one'][0] is sources['one'][1]
    assert sources['one'][0] is not sources['two'][0]

    base = {p['id']: p for p in restored['packages']}
    cluster_rows = [p for cluster in restored['clusters'] for p in cluster['packages']]
    assert all(p[field] is base[p['id']][field] for p in cluster_rows
               for field in ['materials', 'projections', 'facts'])
    assert all(any(p is row for row in cluster_rows) for p in restored['representatives'])
    packed = read_behavior_graph(path)
    assert len(packed['relations']) == len(relation_identity)
    assert len(packed['package_catalog']) == len(old_packages)

    membership = read_package_materials(path)
    for arm in ['packages', 'representatives']:
        assert [(p['id'], p['materials']) for p in membership[arm]] == [
            (p['id'], p['materials']) for p in original[arm]]
    assert [[(p['id'], p['materials']) for p in cluster['packages']] for cluster in membership['clusters']] == [
        [(p['id'], p['materials']) for p in cluster['packages']] for cluster in original['clusters']]
    for mode in ['full', 'representative']:
        assert [(p['id'], p['materials']) for p in membership['variant_packages'][mode]] == [
            (p['id'], p['materials']) for p in original['variant_packages'][mode]]
    assert all(set(p) == {'id', 'kind', 'materials'} for p in membership['packages'])


def test_package_id_cannot_discard_a_different_payload(tmp_path):
    result = _result()
    conflicting = {**result['packages'][0], 'materials': ['different-material']}
    result['variant_packages']['full'].append(conflicting)
    with pytest.raises(AssertionError, match='Package ID has differing payloads'):
        write_material_packages(tmp_path / 'packages.json.gz', result)


def test_repeated_focus_domains_reference_existing_portfolios(tmp_path):
    result = _result(multiple_roots=True)
    assert len(result['variant_domains']) > len(result['variant_packages']['full'])
    path = tmp_path / 'packages.json.gz'
    write_material_packages(path, result)
    packed = read_behavior_graph(path)
    assert all('packages' not in domain and 'representative_packages' not in domain
               for domain in packed['variant_domains'])
    assert all(domain['full_package'] in packed['package_catalog']
               and domain['representative_package'] in packed['package_catalog']
               for domain in packed['variant_domains'])
    restored = read_material_packages(path)
    assert restored == result
    full = {row['id']: row for row in restored['variant_packages']['full']}
    for encoded, domain in zip(packed['variant_domains'], restored['variant_domains'], strict=True):
        assert domain['packages'] is full[encoded['full_package']]['member_packages']


def test_shared_difference_payload_keeps_concrete_endpoints_and_exact_bundles(tmp_path):
    projections = {}
    for name, value in [('left', 0), ('other_left', 0), ('right', 1), ('other_right', 2)]:
        projections.update(_program(name, f'r=Client()\nr.consume({value})\n'))
        projections[name + ':consume']['id'] = 'inner-' + name
    query = {'names': [], 'owners': [], 'fields': [], 'paths': [], 'seed_sources': []}
    seeds = [{'carrier': name, 'view': name, 'projections': [name + ':consume'],
              'materials': ['view:' + name], 'query': query} for name in ['left', 'other_left']]
    matches = [{'view': name, 'projections': [name + ':consume'], 'materials': ['view:' + name],
                'hit': {'kind': 'call', 'name': 'consume', 'start': 0, 'end': 10000,
                        'basis': ['nominal_operation'], 'receiver_producers': [],
                        'producer_inputs': [], 'owner_candidates': []}} for name in ['right', 'other_right']]
    result = build_packages(seeds, matches, projections)
    path = tmp_path / 'packages.json.gz'
    write_material_packages(path, result)
    packed = read_behavior_graph(path)
    assert len(packed['relations']) == 4
    assert len(packed['difference_payloads']) == 2
    assert len({row['signature'] for row in packed['difference_payloads']}) == 1
    restored = read_material_packages(path)
    assert restored == result
    relations = [row for package in restored['packages'] for row in package['relations']]
    assert len({id(row) for row in relations}) == 4
    assert all(row['left'] != row['difference']['left'] and row['right'] != row['difference']['right']
               for row in relations)


def test_membership_reader_does_not_read_the_behavior_document(tmp_path):
    result = _result()
    path = tmp_path / 'packages.json.gz'
    write_material_packages(path, result)
    path.unlink()
    members = read_package_materials(path)
    assert [(row['id'], row['materials']) for row in members['packages']] == [
        (row['id'], row['materials']) for row in result['packages']]


def test_checkpoint_comparison_saves_shared_packages_without_replay_or_f(tmp_path):
    from eviweave.artifacts import write_json
    from eviweave.material_search import compare_material_checkpoint
    from eviweave.slice_behavior import write_behavior_graph

    projections = {**_program('a', 'r=Client()\nr.consume(1)\n'),
                   **_program('b', 'r=Client()\nr.consume(2)\n')}
    seeds = [{'carrier': 'one', 'view': 'a', 'projections': ['a:consume'], 'materials': ['view:a'],
              'query': {'names': [], 'owners': [], 'fields': [], 'paths': [], 'seed_sources': []}}]
    row = {'view': 'b', 'projections': ['b:consume'], 'materials': ['view:b']}
    hit = {'source': 'b', 'kind': 'call', 'name': 'consume', 'start': 0, 'end': 10000,
           'basis': ['nominal_operation'], 'receiver_producers': [], 'producer_inputs': [],
           'owner_candidates': []}
    write_json(tmp_path / 'slice_summary.json', {'seconds': {'total': 0}})
    write_behavior_graph(tmp_path / 'comparison_checkpoint.json.gz',
                         {'seeds': seeds, 'match_groups': [{'row': row, 'hit_ids': [0]}]})
    write_behavior_graph(tmp_path / 'indices/directed.json.gz', {'hits': [hit], 'expansions': []})
    write_behavior_graph(tmp_path / 'projections.json.gz', projections)
    summary = compare_material_checkpoint(tmp_path)
    expected = build_packages(seeds, [{**row, 'hit': hit}], projections)
    assert read_material_packages(tmp_path / 'packages.json.gz') == expected
    assert summary['packages'] == expected['metrics']
    assert summary['seconds']['package_persistence'] > 0
