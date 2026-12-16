import hashlib

from eviweave.input_contexts import extract_input_contexts
from eviweave.input_context_selection import (
    project_context_inputs, context_frame_offers, whole_input_frame_offers,
)
from eviweave.program_search import program_profile
from eviweave.program_ranking import public_guidance
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials


def prepare(texts):
    programs, analyses, sidecars = [], [], {}
    for index, text in enumerate(texts):
        identity = hashlib.sha256(text.encode()).hexdigest()
        program = {'id': identity, 'text': text, 'path': f'/app/p{index}.tsx', 'name': 'probe',
            'source': identity, 'sha256': identity, 'ranges': [[0, len(text.encode())]], 'parts': []}
        analysis = program_profile(program, collect_material_facts=True)
        sidecars[index] = extract_input_contexts(program, analysis['occurrences'], {
            identity: {'text': text, 'sha256': identity}})
        programs.append(program)
        analyses.append(analysis)
    projection = project_material_ports(programs, analyses, public_guidance('Support `consume`.', ''))
    updated, hosts, unresolved = project_context_inputs(projection, sidecars)
    return programs, updated, sidecars, hosts, unresolved


def test_graft_keeps_other_host_inputs_and_uses_existing_pair_only():
    programs, projection, sidecars, hosts, _ = prepare([
        'const result=consume(<article quota={3}/>, {screen:11}); observe(result);',
        'const result=other(<section quota={20}><article/><aside>end</aside></section>, {screen:20}); observe(result);',
    ])
    pairs = [{'a': 0, 'b': 1, 'common': [], 'bytes': sum(len(p['text']) for p in programs)}]
    frames, counts = context_frame_offers(sidecars, hosts, pairs)
    assert counts == {'frame_offers': 1, 'pairs_with_frame_offers': 1}
    frame, = frames[0]
    host = projection['programs'][0]['consume'][0]
    assert dict(frame['ports'])['arg1'] == dict(host['ports'])['arg1']
    assert dict(frame['ports'])['result'] == dict(host['ports'])['result']
    assert dict(frame['ports'])['arg0'] != dict(host['ports'])['arg0']
    assert frame['receipt']['proposal']['host_program'] == programs[0]['id']
    assert frame['receipt']['proposal']['donor_program'] == programs[1]['id']
    assert context_frame_offers(sidecars, hosts, [])[0] == {}
    result = rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit='result_frame', pair_frames=frames, budget=1)
    assert [(p['a'], p['b']) for p in result['choices']] == [(0, 1)]
    assert len(result['evidence'][0]['frame_offers']) == 1


def test_same_local_tree_and_graft_share_complete_result_frame_cell():
    programs, projection, sidecars, hosts, _ = prepare([
        'const r=consume(<article quota={3}/>); observe(r);',
        'const r=consume(<section><article/><aside>end</aside></section>); observe(r);',
        'const r=consume(<section><article quota={3}/><aside>end</aside></section>); observe(r);',
    ])
    pairs = [{'a': 0, 'b': 1, 'common': ['consume'], 'bytes': 300}]
    frames, _ = context_frame_offers(sidecars, hosts, pairs)
    assert len(frames[0]) == 1
    baseline = rank_uniform_materials(programs, [0, 1, 2], pairs, projection,
        relation_unit='result_frame', budget=10)
    grafted = rank_uniform_materials(programs, [0, 1, 2], pairs, projection,
        relation_unit='result_frame', pair_frames=frames, budget=10)
    assert grafted['summary']['relation_cells'] == baseline['summary']['relation_cells']
    assert grafted['summary']['explicit_frame_offers'] == 1
    assert all(row['atom'][0] == 'result_frame'
               for item in grafted['evidence'] for row in item['new_relations'])


def test_finite_table_can_supply_context_but_not_an_unbound_host_frame():
    programs, projection, sidecars, hosts, unresolved = prepare([
        'const r=consume(<article quota={3}/>); observe(r);',
        'const rows=[[<section quota={7}><article/></section>,7],'
        '[<section quota={9}><article/></section>,9]];'
        'for(const [node,screen] of rows){const r=consume(node,screen); observe(r);}',
    ])
    assert any(row['program'] == programs[1]['id'] for row in unresolved)
    assert all(index == 0 for index, _ in hosts)
    pairs = [{'a': 0, 'b': 1, 'common': ['consume'], 'bytes': 400},
             {'a': 1, 'b': 0, 'common': ['consume'], 'bytes': 400}]
    frames, counts = context_frame_offers(sidecars, hosts, pairs)
    assert set(frames) == {0}
    assert counts['frame_offers'] == 2
    assert len({row['ports'] for row in frames[0]}) == 2
    assert len(projection['programs'][1]['consume']) == 1


def test_multiple_occurrences_are_not_split_with_unresolved_other_port_ownership():
    _, projection, _, hosts, unresolved = prepare([
        'const a=consume(<article quota={1}/>, {screen:11}); observe(a);'
        'const b=consume(<article quota={2}/>, {screen:22}); observe(b);',
    ])
    rows = projection['programs'][0]['consume']
    assert len(rows) == 1 and not hosts
    assert len(rows[0]['receipt']['operation_ranges']) == 2
    assert unresolved[0]['reason'] == 'host_requires_complete_occurrence_or_row_binding'


def test_donor_row_root_equal_to_graft_does_not_create_an_extra_cell():
    programs, projection, sidecars, hosts, _ = prepare([
        'const r=consume(<article quota={3}/>, {screen:11}); observe(r);',
        'const rows=[[<section><article quota={3}/></section>,22],'
        '[<section><article quota={3}/></section>,33]];'
        'for(const [node,screen] of rows){const r=consume(node,screen); observe(r);}',
    ])
    pairs = [{'a': 0, 'b': 1, 'common': ['consume'], 'bytes': 500}]
    whole = whole_input_frame_offers(sidecars, hosts, pairs)
    grafts, _ = context_frame_offers(sidecars, hosts, pairs)
    assert len(whole[0]) == len(grafts[0]) == 2
    assert {row['ports'] for row in whole[0]} == {row['ports'] for row in grafts[0]}
    host = projection['programs'][0]['consume'][0]
    assert all(dict(row['ports'])['arg1'] == dict(host['ports'])['arg1'] for row in whole[0])
    control = rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit='result_frame', pair_frames=whole, budget=10)
    combined = {0: whole[0] + grafts[0]}
    augmented = rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit='result_frame', pair_frames=combined, budget=10)
    assert control['summary']['relation_cells'] == augmented['summary']['relation_cells']
    assert control['choices'] == augmented['choices']


def test_whole_input_transfer_requires_same_api_and_slot():
    _, _, sidecars, hosts, _ = prepare([
        'const r=consume(<article quota={3}/>, {screen:11}); observe(r);',
        'const r=other(<section><article/></section>); observe(r);',
        'const r=consume(7,<section><article/></section>); observe(r);',
    ])
    pairs = [{'a': 0, 'b': b, 'common': [], 'bytes': 400} for b in (1, 2)]
    assert whole_input_frame_offers(sidecars, hosts, pairs) == {}
