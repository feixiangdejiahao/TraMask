import hashlib

import pytest

from eviweave.program_ranking import prepare_program_guidance, public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import _row_ports, project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources


def program(text, path='probe.py'):
    return {'id': hashlib.sha256(text.encode()).hexdigest(), 'path': path,
            'text': text, 'name': 'probe', 'kind': 'direct_script', 'parts': []}


def test_nested_recipe_indexes_preserve_field_ownership_and_ambiguous_inputs():
    fields = [('field_choice', 'shared'), ('field_choice', 'format'),
              ('configuration_choice', 'doc', ('values', 2)), ('embedded_syntax', 'load')]
    row = {'input_roles': [('arg0', ('object', ('shared', '"format"', 2, 'input_program'))),
                           ('arg1', ('template', ("'shared'", ('input_program',))))],
           'input_conditions': fields[:3], 'embedded_relations': fields[3:],
           'observation_roles': (), 'receiver_phase': ((), ())}
    ports = _row_ports(row)
    assert ports['input_unresolved'] == {('condition', fields[0])}
    assert {v for v in ports['arg0'] if v[0] == 'condition'} == {
        ('condition', fields[1]), ('condition', fields[2])}
    assert {v for v in ports['arg1'] if v[0] == 'condition'} == {('condition', fields[3])}


def projected(programs, issue):
    analyses = [program_profile(p, collect_material_facts=True) for p in programs]
    guidance = public_guidance(issue, '')
    prepared, _ = prepare_program_guidance(programs, analyses, guidance)
    return project_material_ports(programs, analyses, guidance, prepared=prepared)


def test_public_option_anchors_its_actual_slot_without_api_name_or_arity_gate():
    programs = [program("launch('--sort-natural', 'name')\n")]
    projection = projected(programs, 'Support --sort-natural ordering.')
    row, = projection['programs'][0]['launch']
    assert ('public_option', '--sort-natural') in row['targets']
    ports = dict(row['ports'])
    assert ('literal', '--sort-natural') in ports['arg0']
    assert ('option_argument', '--sort-natural', 0, 'name') in ports['arg1']
    result = rank_uniform_materials(programs, [0], [], projection, budget=10)
    assert result['choices'][0]['b'] is None
    assert result['summary']['selected_packages'] == 1


def test_declaration_constraint_belongs_to_data_slot_without_mismatch_priority():
    programs = [program("class Record:\n value: int\nconvert({'value': 'bad'}, Record)\n"),
                program("class Record:\n value: int\nconvert({'value': 1}, Record)\n")]
    projection = projected(programs, '`convert` accepts a declared record.')
    for operations in projection['programs']:
        row, = operations['convert']
        constraints = [atom for atom in dict(row['ports'])['arg0'] if atom[0] == 'declaration_argument']
        assert len(constraints) == 1
        assert constraints[0][1] == 'arg1'
        assert 'level' not in row and 'specificity' not in row


def test_public_configuration_anchors_actual_consumer_not_its_observer():
    materials = [program('''import {render} from './view';
const node = <Box tracks="clamp(10, 1fr)" width={40}/>;
const output = render(node);
assert.equal(output, 'ok');
''', 'probe.tsx')]
    projection = projected(materials, 'Support `tracks` with a fractional maximum.')
    operations = projection['programs'][0]
    row, = operations['./view.render']
    assert ('public_field', 'tracks') in row['targets']
    constraints = [value for value in dict(row['ports'])['arg0']
                   if value[0] == 'configuration_expression']
    assert constraints == [('configuration_expression', 'tracks', 'clamp',
                            (('number', 'unitless'), ('number', 'fr')), (),
                            ((0, 'width', '<'),))]
    assert all(('public_field', 'tracks') not in observed['targets']
               for api, rows in operations.items() if api != './view.render'
               for observed in rows)


def test_equal_field_spelling_does_not_attach_unrelated_configuration():
    materials = [program('''render({tracks: 'clamp(1, 2)', width: 4});
other({tracks: 'clamp(9, 8)', width: 3});
''', 'probe.js')]
    operations = projected(materials, 'Support `tracks`.')['programs'][0]
    shapes = {}
    for api in ['render', 'other']:
        row, = operations[api]
        shapes[api] = [value for value in dict(row['ports'])['arg0']
                       if value[0] == 'configuration_expression']
    assert shapes['render'][0][4] == ((0, 1, '<'),)
    assert shapes['other'][0][4] == ((0, 1, '>'),)


@pytest.mark.parametrize('text,path,issue', [
    ('a = build(1)\nx = target(a)\nassert x == 2\n', 'probe.py', 'Support `target`.'),
    ('package p\nfunc f(){ a := Run(`x := 1`); a.Clone() }', 'probe.go', 'Support `Clone`.'),
    ('fn f(){ let x = Context::new(); x.eval(Source::from_bytes("f()")); }', 'probe.rs', 'Support `eval`.'),
    ("const v = render(<Box tracks=\"clamp(1, 2)\"/>); check(v);", 'probe.tsx', 'Support `tracks`.'),
])
def test_preparation_preserves_source_projection_without_unused_ranking_fields(text, path, issue):
    materials = [program(text, path)]
    profiles = [program_profile(p, collect_material_facts=True) for p in materials]
    guidance = public_guidance(issue, '')
    old, _ = prepare_program_guidance(materials, profiles, guidance)
    light = prepare_port_sources(materials, profiles, guidance)
    assert project_material_ports(materials, profiles, guidance, prepared=old) == \
           project_material_ports(materials, profiles, guidance, prepared=light)


def test_prepared_provider_links_include_direct_calls_named_outside_backticks():
    materials = [program('value = build()\nresult = consume(value)\nprint(result)\n')]
    analyses = [program_profile(p, collect_material_facts=True) for p in materials]
    guidance = public_guidance('Call consume(value) to inspect the result.', '')
    assert 'consume' not in guidance['api_names']
    assert 'consume' in guidance['operation_contract']['operation_names']
    prepared = prepare_port_sources(materials, analyses, guidance)
    ready = project_material_ports(materials, analyses, guidance, prepared=prepared)
    direct = project_material_ports(materials, analyses, guidance)
    assert ready['programs'] == direct['programs']
    provider, = ready['programs'][0]['build']
    assert provider['targets'] == ('consume',)
    assert provider['target_bindings']['consume'][0]['root_port'] == 'arg0'


def test_donor_unconnected_public_behavior_has_no_hosted_coverage_credit():
    materials = [program('a=target(1)\nassert a == 1\n'),
                 program('b=target(2)\nassert b == 2\nx=unrelated(3)\nassert x == 3\n')]
    projection = projected(materials, 'Support `target` and `unrelated`.')
    result = rank_uniform_materials(materials, [0], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 100}], projection, budget=1)
    assert result['choices'][0]['b'] is None
    assert all(row['target'] != 'unrelated' for row in result['evidence'][0]['new_relations'])
    assert result['summary']['zero_addition_AB'] == 1
    assert result['summary']['candidate_AB'] == 0


def test_fixed_offer_set_does_not_invent_a_unary_candidate_or_drop_its_pair():
    materials = [program('a=target(1)\nassert a == 1\n'),
                 program('b=target(2)\nassert b == 2\n')]
    projection = projected(materials, 'Support `target`.')
    result = rank_uniform_materials(materials, [0], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 100}], projection,
        budget=10, a_only_indices=[])
    assert [(p['a'], p['b']) for p in result['choices']] == [(0, 1)]
    assert result['summary']['candidate_A_only'] == 0
    assert result['summary']['zero_addition_AB'] == 0


@pytest.mark.parametrize('mode', ['all', 'relations'])
def test_same_input_port_contrast_is_preserved_as_an_alternative(mode):
    materials = [program("render({'layout': 'grid'})\n"),
                 program("render({'layout': 'flex'})\n")]
    projection = projected(materials, 'Support `render`.')
    pair = {'a': 0, 'b': 1, 'common': ['render'], 'bytes': 200}
    result = rank_uniform_materials(materials, [0], [pair], projection,
                                    budget=1, port_contrasts=mode)
    assert result['choices'][0]['b'] == 1
    alternatives = [row for entry in result['evidence'] for row in entry['new_relations']
                    if row['atom'][0] == 'port_alternative']
    assert alternatives
    assert {row['port'] for row in alternatives} == {'arg0'}
    assert all(row['target'] == 'render' for row in alternatives)


def test_public_option_in_rust_array_uses_outer_argument_slot():
    p = program('fn check() { runner.check(&[".", "--sort-natural"], "file2\\nfile10"); }', 'probe.rs')
    projection = projected([p], 'Support --sort-natural ordering.')
    row, = projection['programs'][0]['check']
    assert ('public_option', '--sort-natural') in row['targets']
    assert ('public_option_literal', '--sort-natural') in dict(row['ports'])['arg0']
    assert row['receipt']['public_option_sources'][0]['port'] == 'arg0'


def test_target_bridge_only_follows_the_actual_input_provider_call():
    p = program('package p\nfunc f(){ a := Run(`x := 1`); a.Clone(); b := Run(`x := 2`); _ = b }', 'probe.go')
    projection = projected([p], '`Clone` preserves state.')
    rows = projection['programs'][0]['Run']
    text = p['text'].encode()
    targets = {text[slice(*row['receipt']['operation_ranges'][0])].decode(): row['targets'] for row in rows}
    assert 'Clone' in targets['Run(`x := 1`)']
    assert 'Clone' not in targets['Run(`x := 2`)']
    provider = next(row for row in rows if 'Clone' in row['targets'])
    binding, = provider['target_bindings']['Clone']
    assert binding['root_port'] == 'receiver'
    result = rank_uniform_materials([p], [0], [], projection, budget=1)
    clone_rows = [row for row in result['evidence'][0]['new_relations'] if row['target'] == 'Clone']
    assert clone_rows
    assert {row['port'] for row in clone_rows} <= {'receiver', 'result'}
    assert any(value[:3] == ('provider_port', 'Run', 'arg0') for value in result['atom_table'])


def test_port_bundle_keeps_joint_input_conditions_and_result_context():
    materials = [program("x = target({'mode': 'base'})\nprint(x)\n"),
                 program("x = target({'mode': 'alternate', 'flags': [True, False]})\nprint(x)\n")]
    projection = projected(materials, 'Support `target`.')
    result = rank_uniform_materials(materials, [0], [{
        'a': 0, 'b': 1, 'common': ['target'], 'bytes': 300}], projection,
        budget=1, relation_unit='port_bundle')
    assert result['choices'][0]['b'] == 1
    edits = [row for row in result['evidence'][0]['new_relations']
             if row['atom'][0] == 'transfer_port_bundle']
    assert len(edits) == 2  # One whole input offer in each direction.
    assert {row['port'] for row in edits} == {'arg0'}
    for row in edits:
        _, api, slot, own, supplied, context = row['atom']
        assert api == 'target' and slot == 'arg0' and own != supplied
        assert {name for name, _ in context} == {'result'}
        assert any('observed_by' in repr(result['atom_table'][value])
                   for _, atoms in context for _, value in atoms)
    donor_sets = [{result['atom_table'][value] for _, value in row['atom'][4]}
                  for row in edits]
    expected = set(dict(projection['programs'][1]['target'][0]['ports'])['arg0'])
    assert expected in donor_sets


def test_result_frame_unifies_local_and_transferred_result_without_hiding_unselected_behavior():
    materials = [program("x = target({'mode': 'base'})\nprint(x)\n"),
                 program("x = target({'mode': 'alternate'})\nprint(x)\n")]
    projection = projected(materials, 'Support `target`.')
    pairs = [{'a': 0, 'b': 1, 'common': ['target'], 'bytes': 300}]
    result = rank_uniform_materials(materials, [0, 1], pairs, projection,
                                    budget=1, relation_unit='result_frame')
    assert result['choices'][0]['b'] == 1
    # Both source behaviors exist in the pool, but only their selected package
    # covers them. Copy direction and which input was replaced add no cells.
    assert result['summary']['relation_cells'] == 2
    assert result['summary']['covered_relation_cells'] == 2
    cells = result['evidence'][0]['new_relations']
    assert all(row['port'] == 'frame' and row['atom'][0] == 'result_frame' for row in cells)


def test_result_frame_preserves_other_ports_when_swapping_one_input():
    materials = [program("x=target({'left':'a'}, {'right':'b'})\nprint(x)\n"),
                 program("x=target({'left':'c'}, {'right':'d'})\nprint(x)\n")]
    projection = projected(materials, 'Support `target`.')
    result = rank_uniform_materials(materials, [0, 1], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 300}], projection,
        budget=1, relation_unit='result_frame')
    assert result['summary']['relation_cells'] == 4
    assert all({slot for slot, _ in row['atom'][3]} == {'arg0', 'arg1', 'result'}
               for row in result['evidence'][0]['new_relations'])


def test_local_background_removes_existing_syntax_credit_without_claiming_oracle_adequacy():
    materials = [program("x=target({'mode':'a'})\nprint(x)\n"),
                 program("x=target({'mode':'b'})\nprint(x)\n")]
    projection = projected(materials, 'Support `target`.')
    result = rank_uniform_materials(materials, [0, 1], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 300}], projection,
        budget=10, relation_unit='result_frame', local_background_indices=[0, 1])
    # Whole-input swaps reproduce the two existing frames. Their weak print
    # observations remain in the source, but this ablation emits neither.
    assert result['choices'] == []
    assert result['summary']['background_relation_cells'] == 2
    assert result['summary']['covered_relation_cells'] == 0
    assert result['summary']['objective_gain'] == 0


def test_local_background_preserves_new_cross_input_frames():
    materials = [program("x=target({'left':'a'}, {'right':'b'})\nprint(x)\n"),
                 program("x=target({'left':'c'}, {'right':'d'})\nprint(x)\n")]
    projection = projected(materials, 'Support `target`.')
    result = rank_uniform_materials(materials, [0, 1], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 300}], projection,
        budget=1, relation_unit='result_frame', local_background_indices=[0, 1])
    assert [(row['a'], row['b']) for row in result['choices']] == [(0, 1)]
    assert result['summary']['background_relation_cells'] == 2
    assert result['summary']['covered_relation_cells'] == 2
    assert len(result['evidence'][0]['new_relations']) == 2


def test_port_bundle_retains_referenced_provider_to_target_slot():
    materials = [program('package p\nfunc f(){ a := Run(`x := 1`); a.Clone() }', 'probe.go')]
    projection = projected(materials, '`Clone` preserves state.')
    result = rank_uniform_materials(materials, [0], [], projection,
                                    budget=1, relation_unit='port_bundle')
    cells = result['evidence'][0]['new_relations']
    assert cells and {row['target'] for row in cells} == {'Clone'}
    assert {row['port'] for row in cells} <= {'receiver', 'result'}
    assert any(value[:3] == ('provider_port', 'Run', 'arg0') for value in result['atom_table'])


def test_public_option_bundle_preserves_the_consuming_interface():
    materials = [program("launch('--watch')\n"), program("inspect('--watch')\n")]
    projection = projected(materials, 'Support --watch.')
    result = rank_uniform_materials(materials, [0, 1], [], projection,
                                    budget=10, relation_unit='port_bundle')
    assert {row['a'] for row in result['choices']} == {0, 1}
    assert {cell['atom'][1] for row in result['evidence'] for cell in row['new_relations']} == {'launch', 'inspect'}


def port_row(signature, values):
    return {'api': 'run', 'profile': signature, 'signature': signature,
            'targets': ('run',),
            'ports': tuple((slot, (value,)) for slot, value in values.items()),
            'receipt': {'api': 'run', 'profile': signature, 'operation_ranges': []}}


def relations(result):
    atoms = result['atom_table']
    return [{'target': row['target'], 'port': row['port'],
             'atom': (atoms[row['atom'][0]], row['atom'][1], atoms[row['atom'][2]])}
            for entry in result['evidence'] for row in entry['new_relations']]


def test_binary_candidate_has_joint_relation_absent_from_endpoint_fact_union():
    programs = [program('host'), program('donor')]
    left = port_row(0, {'arg0': 'bad', 'arg1': 'ordinary', 'result': 'checked'})
    right = port_row(1, {'arg0': 'good', 'arg1': 'special', 'result': 'logged'})
    projection = {'programs': [{'run': [left]}, {'run': [right]}], 'unresolved': []}
    unary = rank_uniform_materials(programs, [0, 1], [], projection, budget=2)
    old = {repr(row) for row in relations(unary)}
    pairs = [{'a': 0, 'b': 1, 'common': ['run'], 'bytes': 9}]
    joint = rank_uniform_materials(programs, [0], pairs, projection, budget=1)
    assert joint['choices'][0]['b'] == 1
    extra = [row for row in relations(joint) if repr(row) not in old]
    assert {'target': 'run', 'port': 'arg1', 'atom': ('special', 'arg0', 'bad')} in extra
    assert {'target': 'run', 'port': 'arg0', 'atom': ('bad', 'arg1', 'special')} in extra


def test_one_program_can_supply_internal_recombination_of_distinct_calls():
    programs = [program('host')]
    rows = [port_row(0, {'arg0': 'bad', 'arg1': 'ordinary'}),
            port_row(1, {'arg0': 'good', 'arg1': 'special'})]
    projection = {'programs': [{'run': rows}], 'unresolved': []}
    result = rank_uniform_materials(programs, [0], [], projection, budget=1)
    assert {'target': 'run', 'port': 'arg1', 'atom': ('special', 'arg0', 'bad')} in relations(result)
    assert result['choices'][0]['b'] is None


def test_hundreds_of_source_atoms_do_not_outweigh_one_other_target():
    programs = [program('long source program'), program('tiny')]
    projection = {'programs': [{}, {}], 'unresolved': []}
    relations = {0: [{'target': 'large', 'port': 'receiver', 'atom': ('field', i), 'receipt': {}}
                     for i in range(850)],
                 1: [{'target': 'small', 'port': 'arg0', 'atom': ('condition', True), 'receipt': {}}]}
    result = rank_uniform_materials(programs, [0, 1], [], projection, unary_relations=relations, budget=2)
    assert result['choices'][0]['a'] == 1
    assert [row['marginal_gain'] for row in result['choices']] == pytest.approx([1, 1])
    assert result['summary']['objective'] == pytest.approx(2)


def test_zero_addition_pruning_does_not_truncate_the_supplied_domain():
    programs = [program('host')] + [program('peer' + str(i)) for i in range(12)]
    projection = {'programs': [{} for _ in programs], 'unresolved': []}
    pairs = [{'a': 0, 'b': i, 'common': [], 'bytes': 100 + i} for i in range(1, 13)]
    relations = {11: [{'target': 'public', 'port': 'result', 'atom': 'available', 'receipt': {}}]}
    result = rank_uniform_materials(programs, [0], pairs, projection, pair_relations=relations, budget=10)
    assert result['choices'] == [{'a': 0, 'b': 12, 'pair_index': 11, 'bytes': 112, 'marginal_gain': 1.0}]
    assert result['summary']['supplied_AB_domain'] == 12
    assert result['summary']['candidate_AB'] == 1
    assert result['summary']['zero_addition_AB'] == 11
