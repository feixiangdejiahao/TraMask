"""Source-owned fact ports use real input recipes, including shared memo nodes."""
import hashlib
import json

import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports


def project(text, path='probe.py'):
    program = {'id': hashlib.sha256(text.encode()).hexdigest(), 'name': 'probe',
               'path': path, 'text': text}
    analysis = program_profile(program, collect_material_facts=True)
    guidance = public_guidance('Support `target`.', '')
    legacy = project_material_ports([program], [analysis], guidance)
    owned = project_material_ports([program], [analysis], guidance, fact_port_binding='source')
    return analysis, legacy, owned


def conditions(projection, api='target'):
    row, = projection['programs'][0][api]
    return {slot: {atom[1] for atom in atoms if atom[0] == 'condition'} for slot, atoms in row['ports']}


def test_two_opaque_arguments_keep_configuration_and_markup_with_their_actual_slots():
    text = "target('{\"cfg\":true}', '<svg class=\"x\"><path/></svg>')"
    analysis, legacy, owned = project(text)
    call, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    assert call['input_sources'][0]['literal_ranges'] != call['input_sources'][1]['literal_ranges']
    assert legacy['unresolved_ports'] and owned['unresolved_ports'] == []
    ports = conditions(owned)
    assert ('configuration_choice', 'json', ('cfg',), ('boolean', True)) in ports['arg0']
    assert all(fact[0] == 'configuration_choice' for fact in ports['arg0'])
    assert ('input_structure', 'parent_child', 'svg', 'path') in ports['arg1']
    assert all(fact[0] == 'input_structure' for fact in ports['arg1'])


@pytest.mark.parametrize('path,text', [
    ('probe.py', "fixture={'option':7, 'code':'<svg/>'}\nalias=fixture\ntarget(alias,fixture)"),
    ('probe.js', "const fixture={option:7, code:'<svg/>'}; const alias=fixture; target(alias,fixture);"),
    ('probe.rs', 'fn f(){ let fixture = Config { option: 7, code: "<svg/>" }; let alias=fixture; target(alias,fixture); }'),
])
def test_shared_definition_and_alias_feed_both_slots_after_memo_reuse(path, text):
    analysis, _, owned = project(text, path)
    call, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    left, right = call['input_sources']
    assert left['literal_ranges'] == right['literal_ranges'] and left['literal_ranges']
    assert left['input_relations'] == right['input_relations'] and left['input_relations']
    assert 'definition_ref' in repr(analysis['operations']['target'])
    ports = conditions(owned)
    assert ports['arg0'] == ports['arg1'] and ports['arg0']
    bindings = owned['programs'][0]['target'][0]['receipt']['input_fact_bindings']
    assert all(source['ports'] == ('arg0', 'arg1') for binding in bindings for source in binding['sources'])


def test_helper_parameter_candidates_keep_their_sources_in_both_alias_slots():
    text = ('def helper(value):\n alias=value\n target(alias,value)\n'
            'helper(\'{"cfg":true}\')\nhelper(\'<svg/>\')\n')
    analysis, _, owned = project(text)
    call, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    left, right = call['input_sources']
    assert left['literal_ranges'] == right['literal_ranges']
    assert len(left['literal_ranges']) == 2
    assert all(start > call['range'][1] for start, _ in left['literal_ranges'])
    ports = conditions(owned)
    assert ports['arg0'] == ports['arg1']
    assert any(fact[0] == 'configuration_choice' for fact in ports['arg0'])
    assert ('input_structure', 'node', 'svg', 0, False) in ports['arg0']


def test_macro_payload_and_closure_literal_have_distinct_source_owned_ports():
    text = 'fn f(){ target(payload! { "<svg/>" }, || "<other/>"); }'
    analysis, _, owned = project(text, 'probe.rs')
    call, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    assert call['input_sources'][0]['operation_ranges'][0][0] == 'payload'
    ports = conditions(owned)
    assert ports['arg0'] == {('input_structure', 'node', 'svg', 0, False)}
    assert ports['arg1'] == {('input_structure', 'node', 'other', 0, False)}
    # Binding source syntax is not a claim that the macro or callback executes.
    assert 'macro_opaque_input' in repr(analysis['operations']['target'])


def test_go_return_instances_keep_contextual_slot_sources_and_json_roundtrip():
    text = ('package p\nfunc build(v string) string { return source(v) };'
            'func f(){target(build(`<svg/>`));target(build(`<other/>`))}')
    analysis, _, owned = project(text, 'probe.go')
    instances = analysis['local_return_instances']
    assert len(instances) == 2
    assert all(instance['input_sources'][0]['literal_ranges'] for instance in instances)
    rows = [row for row in owned['programs'][0]['source'] if 'return_provenance' in row['receipt']]
    assert len(rows) == 2
    facts = [{atom[1] for _, atoms in row['ports'] for atom in atoms if atom[0] == 'condition'} for row in rows]
    assert {frozenset(value) for value in facts} == {
        frozenset({('input_structure', 'node', 'svg', 0, False)}),
        frozenset({('input_structure', 'node', 'other', 0, False)})}
    program = {'id': 'roundtrip', 'name': 'probe', 'text': text, 'path': 'probe.go'}
    restored = project_material_ports([program], [json.loads(json.dumps(analysis))],
                                     public_guidance('Support `target`.', ''), fact_port_binding='source')
    assert [row['ports'] for row in restored['programs'][0]['source']] == [row['ports'] for row in owned['programs'][0]['source']]


def test_lexical_operator_facet_keeps_the_exact_owning_literal():
    text = "target('counter += 1;', '<svg/>')"
    _, _, owned = project(text)
    assert ('input_operator', '+=') in conditions(owned)['arg0']
    assert ('input_operator', '+=') not in conditions(owned)['arg1']
    row, = owned['programs'][0]['target']
    binding, = [b for b in row['receipt']['input_fact_bindings'] if b['fact'] == ('input_operator', '+=')]
    source, = binding['sources']
    assert text.encode()[slice(*source['range'])] == b"'counter += 1;'"
    assert source['ports'] == ('arg0',)


def test_literal_facets_do_not_borrow_a_quoted_or_commented_operator():
    _, _, owned = project('target("counter += 1;", "message = \'counter += 1;\'; // counter += 1;")')
    assert ('input_operator', '+=') in conditions(owned)['arg0']
    assert ('input_operator', '+=') not in conditions(owned)['arg1']


def test_source_mode_requires_fresh_provenance_instead_of_guessing_old_input_ports():
    analysis, _, _ = project("target('<svg/>')")
    del analysis['occurrences'][0]['input_sources'][0]['literal_ranges']
    program = {'id': 'old', 'name': 'probe', 'path': 'probe.py', 'text': "target('<svg/>')"}
    with pytest.raises(KeyError, match='literal_ranges'):
        project_material_ports([program], [analysis], public_guidance('Support `target`.', ''),
                               fact_port_binding='source')
