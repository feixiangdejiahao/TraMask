from copy import deepcopy
import hashlib
import json

import pytest

from eviweave.material_connection_search import restore_projection
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.scope_region_grafts import ScopeInput, build_scope_region_grafts
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources


HOST = 'n := 10; f1 := func(){ n += 1; return n }; f2 := func(){ n += 2; return n }; arr := [f1, f2]'
DONOR = 'make := func(){ n := 0; return func(){ n += 1; return n } }; c := make(); c()'


def go(embedded, *, carrier='Build', expression='[]byte(raw)', name='"arr"', extra=''):
    return f'''package p
func check(){{
 raw := `{embedded}`
 s := {carrier}({expression})
 src, err := s.Run(); Show(err)
 clone := src.Clone()
 arr := clone.Get({name}).Object().(*Array)
 f1 := arr.Value[0].(*Function)
 f2 := arr.Value[1].(*Function)
 r1, err := f1.Call(); Show(err,r1)
 r2, err := f2.Call(); Show(err,r2)
 Show(clone.Get("n"), src.Get("n"))
 {extra}
}}
'''


def material(texts, *, issue='Support `Clone` and `Call`.'):
    programs = [{'id': hashlib.sha256(text.encode()).hexdigest(), 'path': 'probe.go', 'name': 'check',
                 'text': text, 'parts': [{'kind': 'unused_existing_part', 'text': 'same source',
                    'source': 'existing-part', 'ranges': [[0, len(b'same source')]]}]} for text in texts]
    profiles = [program_profile(program) for program in programs]
    guidance = public_guidance(issue, '')
    projection = project_material_ports(programs, profiles, guidance,
        prepared=prepare_port_sources(programs, profiles, guidance))
    projection = restore_projection(json.loads(json.dumps(projection)))
    pairs = [{'a': 0, 'b': index, 'common': sorted(set(projection['programs'][0]) & set(projection['programs'][index])),
              'bytes': sum(len(programs[j]['text'].encode()) + len(b'same source') for j in (0, index))}
             for index in range(1, len(programs))]
    original = deepcopy((programs, profiles, projection, pairs))
    result = build_scope_region_grafts(programs, profiles, projection, pairs)
    assert original == (programs, profiles, projection, pairs)
    return programs, profiles, projection, pairs, result


def test_scope_import_rebinding_keeps_the_old_global_cell_native_clients_and_output_shape():
    programs, _, projection, pairs, result = material([go(HOST), go(DONOR)])
    assert result['summary']['relation_cells'] == 3
    assert {row['target'] for row in result['pair_relations'][0]} == {'Clone', 'Call'}
    region, = result['receipts']['host_regions']
    assert region['export'] == {'name': 'arr', 'kind': 'array'}
    assert region['retained_original_cell']['name'] == 'n'
    assert len(region['capture_import']) == 2
    assert region['carrier']['wrapper']['type'] == '[]byte'
    assert sum(arg['name'] == 'n' for client in region['native_clients'] for arg in client['name_arguments']) == 2
    for row in result['pair_relations'][0]:
        assert row['port'] == 'frame'
        for plan in row['receipt']['plans']:
            graph = result['receipts']['after_graphs'][plan['after_graph']]
            root = result['receipts']['native_roots'][plan['native_root']]
            construction = result['receipts']['constructions'][plan['construction']]
            assert root['target'] == graph['attachment']['target'] == row['target']
            assert construction['after_literal'].startswith('n := 10; ')
            assert 'n := 0\n' in construction['after_literal']
            assert 'arr := [f1, f2]' in construction['after_literal']
            assert graph['original_cell'] != graph['new_cell']
            assert 'old_global_observation_is_not_new_local_observation' in graph['obligations']
            assert root['observations']
    selected = rank_uniform_materials(programs, [0], pairs, projection,
        pair_relations=result['pair_relations'], relation_unit='result_frame', budget=1)
    assert len(selected['choices']) == 1


def test_distinct_public_targets_cannot_share_an_incorrect_native_root_receipt():
    _, _, _, _, result = material([go(HOST), go(DONOR)], issue='Support `Run` and `Clone`.')
    assert result['summary']['relation_cells'] == 2
    graphs = result['receipts']['after_graphs']
    assert len({graph['digest'] for graph in graphs}) == 2
    assert {graph['attachment']['target'] for graph in graphs} == {'Run', 'Clone'}


def test_donor_alpha_names_and_alternative_calls_do_not_add_complete_after_votes():
    renamed = DONOR.replace('make', 'create').replace(' n', ' state')
    _, _, _, _, result = material([go(HOST), go(DONOR), go(renamed)])
    assert {row['atom'] for row in result['pair_relations'][0]} == {row['atom'] for row in result['pair_relations'][1]}
    assert len(result['receipts']['after_graphs']) == 3
    _, _, _, _, repeated = material([go(HOST), go(DONOR + '; second := make(); second()')])
    assert repeated['summary']['relation_cells'] == 3
    frame, = repeated['receipts']['donor_frames']
    assert len(frame['alternative_call_ranges']) == 2


def test_binding_hygiene_and_member_order_are_preserved():
    donor = DONOR.replace(' n', ' f1')
    _, _, _, _, result = material([go('_scope_factory := 8; ' + HOST), go(donor)])
    after = result['receipts']['constructions'][0]['after_literal']
    assert '_scope_factory1 := func()' in after
    assert 'n := 0\n' in after
    _, _, _, _, reversed_members = material([go(HOST.replace('[f1, f2]', '[f2, f1]')), go(DONOR)])
    assert 'arr := [f2, f1]' in reversed_members['receipts']['constructions'][0]['after_literal']


@pytest.mark.parametrize('donor', [
    DONOR.split('; c :=')[0],
    DONOR.replace('c := make()', 'alias := make; c := alias()'),
    DONOR.split('; c :=')[0] + '; later := func(){ c := make(); c() }',
    DONOR.split('; c :=')[0] + '; if flag { c := make(); c() }',
    DONOR.split('; c :=')[0] + '; for false { c := make(); c() }',
    DONOR.split('; c :=')[0] + '; return; c := make(); c()',
    DONOR.replace('; c :=', '; make = func(){ return nil }; c :='),
    DONOR.replace('make := func()', 'make := func(x)'),
    DONOR.replace('c := make()', 'c := make(1)'),
])
def test_scope_frame_requires_a_direct_same_binding_supported_activation(donor):
    _, _, _, _, result = material([go(HOST), go(donor)])
    assert not result['pair_relations']
    assert result['unknown']


@pytest.mark.parametrize('donor', [
    DONOR.replace('n := 0;', 'n := 0; m := 1;'),
    'x := 0; ' + DONOR.replace('n += 1; return n', 'x += 1; return x'),
    DONOR.replace('n += 1;', 'n += unknown;'),
    DONOR.replace('return func()', 'if flag { return nil }; return func()', 1),
    DONOR.replace('}; c :=', '; return nil }; c :=', 1),
    DONOR.replace('n := 0', 'n := seed()'),
    DONOR.replace('n := 0;', 'n := 0; n = 7;'),
    DONOR.replace('return func(){ n += 1; return n }', 'return n'),
])
def test_scope_provider_must_be_the_one_local_literal_cell_of_the_returned_function(donor):
    _, _, _, _, result = material([go(HOST), go(donor)])
    assert not result['pair_relations']
    assert any(u['reason'].startswith('scope_') for u in result['unknown'])


@pytest.mark.parametrize('host', [
    HOST.replace('f2 :=', 'm := 20; f2 :=').replace('n += 2; return n', 'm += 2; return m'),
    HOST.replace('n += 2;', 'n += unknown;'),
    HOST.replace('n += 2;', 'touch(n); n += 2;'),
    HOST.replace('f1 := func()', 'f1 := func(x)'),
    HOST.replace('n += 2;', 'f2(); n += 2;'),
    HOST + '; f1()',
    HOST.replace('f2 :=', 'touch(); f2 :='),
    HOST + '; arr = [f2, f1]',
    HOST.replace('f2 := func(){', 'f2 := func(){ n := 20;'),
])
def test_scope_region_is_single_export_and_has_one_explicit_capture_import(host):
    _, _, _, _, result = material([go(host), go(DONOR)])
    assert not result['pair_relations']
    assert result['unknown']


def test_native_potential_exports_belong_to_the_actual_carrier_source():
    _, _, _, _, related = material([go(HOST, extra='Show(clone.Get("f1"))'), go(DONOR)])
    # The array cone is not closed, while f1 itself is a legitimate independent
    # function export. Reject the invalid region, not the entire actual pair.
    assert {region['export']['name'] for region in related['receipts']['host_regions']} == {'f1'}
    assert any(u['reason'] == 'scope_region_has_multiple_exports' for u in related['unknown'])
    _, _, _, _, unrelated = material([go(HOST, extra='Show(other.Get("f1"))'), go(DONOR)])
    assert unrelated['pair_relations']
    _, _, _, _, dynamic = material([go(HOST, name='exportName'), go(DONOR)])
    assert not dynamic['pair_relations']
    assert any(u['reason'] == 'scope_native_interface_argument_unproven' for u in dynamic['unknown'])


def test_whole_input_wrapper_and_independent_carriers_are_explicit_boundaries():
    for expression in ['Transform([]byte(raw))', '[]byte(raw + "suffix")']:
        _, _, _, _, result = material([go(HOST, expression=expression), go(DONOR)])
        assert not result['pair_relations']
    _, _, _, _, shared = material([go(HOST, extra='Show(Build([]byte(raw)))'), go(DONOR)])
    assert not shared['pair_relations']
    assert any(u['reason'] == 'scope_literal_has_multiple_independent_carriers' for u in shared['unknown'])
    _, _, _, _, wrong = material([go(HOST), go(DONOR, carrier='Other')])
    assert not wrong['pair_relations']


def test_utf8_receipts_and_shared_graph_references_survive_json_roundtrip():
    programs, _, _, _, result = material([go('note := "雪"; /* 注释 */ ' + HOST), go(DONOR)])
    loaded = json.loads(json.dumps(result))
    for literal in loaded['receipts']['literals']:
        raw = next(program['text'].encode() for program in programs if program['id'] == literal['program'])
        for mapping in literal['offset_map']:
            if mapping['kind'] == 'identity':
                assert raw[slice(*mapping['source'])] == literal['text'].encode()[slice(*mapping['decoded'])]
    for rows in loaded['pair_relations'].values():
        for row in rows:
            for plan in row['receipt']['plans']:
                assert loaded['receipts']['after_graphs'][plan['after_graph']]['digest'] == row['atom'][1]
                assert loaded['receipts']['host_regions'][plan['host_region']]['export']['kind'] == 'array'
                assert loaded['receipts']['donor_frames'][plan['donor_frame']]['alternative_call_ranges']


def test_malformed_and_unsupported_scope_sources_are_explicit():
    for source in [HOST + '(', HOST.replace('n += 2;', 'break; n += 2;')]:
        _, _, _, _, result = material([go(source), go(DONOR)])
        assert not result['pair_relations']
        assert result['unknown']
    parsed = ScopeInput('n:=0; n:=1')
    assert any(issue['reason'] == 'scope_same_owner_redeclaration' for issue in parsed.issues)


def test_shared_canonical_graph_keeps_each_hosts_native_and_decoded_source_receipts():
    a1 = go(HOST)
    a2 = go('/* decoded prefix 雪 */ ' + HOST.replace('n += 1;', '/* inner */ n += 1;'))
    a2 = a2.replace('package p', 'package p\n// native source prefix changes every downstream range')
    programs, profiles, projection, _, _ = material([a1, a2, go(DONOR)])
    pair_rows = [{'a': a, 'b': 2,
                  'common': sorted(set(projection['programs'][a]) & set(projection['programs'][2])),
                  'bytes': 0} for a in [0, 1]]
    identities = []
    for pairs in [pair_rows, list(reversed(pair_rows))]:
        result = build_scope_region_grafts(programs, profiles, projection, pairs)
        assert len(result['receipts']['after_graphs']) == 3
        assert len(result['receipts']['constructions']) == 2
        assert len(result['receipts']['native_roots']) == 6
        current = {}
        for index, rows in result['pair_relations'].items():
            a = pairs[index]['a']
            for row in rows:
                for plan in row['receipt']['plans']:
                    graph = result['receipts']['after_graphs'][plan['after_graph']]
                    root = result['receipts']['native_roots'][plan['native_root']]
                    host = result['receipts']['host_regions'][plan['host_region']]
                    construction = result['receipts']['constructions'][plan['construction']]
                    literal = result['receipts']['literals'][host['literal']]
                    assert root['program'] == host['program'] == programs[a]['id']
                    assert root['host_region'] == construction['host_region'] == plan['host_region']
                    assert root['attachment'] == graph['attachment']
                    expression = programs[a]['text'].encode()[slice(*root['range'])].decode()
                    assert '.' + root['target'] + '(' in expression
                    start, end = construction['edit_range']
                    expected = (literal['text'].encode()[:start] + construction['replacement'].encode()
                                + literal['text'].encode()[end:]).decode()
                    assert construction['after_literal'] == expected
                    assert not {'native_root', 'edit_range', 'after_literal'} & graph.keys()
                    current[programs[a]['id'], row['target'], root['attachment']['root_ordinal']] = (
                        row['atom'], tuple(root['range']), construction['after_literal'])
        identities.append(current)
    assert identities[0] == identities[1]
