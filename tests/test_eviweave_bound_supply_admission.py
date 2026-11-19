from copy import deepcopy
import hashlib

import pytest

from eviweave.bound_supply_admission import SupplyBindingIndex, classify_open_recipes
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports


def materials(texts, suffix):
    programs = [{'id': hashlib.sha256(text.encode()).hexdigest(), 'path': 'probe' + suffix,
                 'text': text, 'name': 'probe', 'parts': []} for text in texts]
    analyses = [program_profile(program) for program in programs]
    projection = project_material_ports(programs, analyses, public_guidance('Support `target`.', ''))
    return programs, analyses, projection, SupplyBindingIndex(programs, analyses)


def rows(projection, index, api='target'):
    return projection['programs'][index][api]


@pytest.mark.parametrize('suffix,host,donor', [
    ('.go', 'package p\nfunc check(){ target("source()") }',
     'package p\nfunc forward(value string){ target(value) }'),
    ('.py', 'target("source()")\n', 'def forward(value):\n    target(value)\n'),
    ('.js', 'target("source()");', 'function forward(value){target(value);}'),
    ('.ts', 'target("source()");', 'function forward(value: string){target(value);}'),
])
def test_real_formal_binding_is_identity_without_changing_the_package(suffix, host, donor):
    programs, analyses, projection, index = materials([host, donor], suffix)
    before = deepcopy((programs, analyses, projection))
    host_row, = rows(projection, 0)
    donor_row, = rows(projection, 1)
    result = index.bind_rows(0, host_row, 1, donor_row)
    decision, = result['slots']
    assert decision['status'] == 'identity_after_binding'
    assert decision['admit_transfer'] is False
    assert decision['after_ports'] == host_row['ports']
    assert before == (programs, analyses, projection)


@pytest.mark.parametrize('suffix,host,donor', [
    ('.go', 'package p\nfunc check(){ target(" source() ") }',
     'package p\nimport "strings"\nfunc forward(value string){ target(strings.TrimSpace(value)) }'),
    ('.py', 'target("source()")\n', 'def forward(value):\n    target(value.encode("utf8"))\n'),
    ('.js', 'target("source()");', 'import { wrap } from "api"; function forward(value){target(wrap(value));}'),
])
def test_single_hole_context_wraps_the_whole_host_value_graph(suffix, host, donor):
    _, _, projection, index = materials([host, donor], suffix)
    host_row, = rows(projection, 0)
    donor_row, = rows(projection, 1)
    result = index.bind_rows(0, host_row, 1, donor_row)
    decision = next(row for row in result['slots'] if row['slot'] == 'arg0')
    assert decision['status'] == 'context_afterview'
    assert decision['admit_transfer'] is None
    atom, = decision['replacement_atoms']
    assert atom[0] == 'bound_input_context'
    assert atom[2] == dict(host_row['ports'])['arg0']
    # The old embedded facts belong to the supplied operand, not directly to
    # an unknown wrapper result. They therefore stay nested inside this atom.
    assert dict(decision['candidate_after_ports'])['arg0'] == (atom,)
    assert dict(decision['candidate_after_ports']).keys() == dict(host_row['ports']).keys()


def test_repeated_hole_references_share_one_evaluated_host_value():
    _, _, projection, index = materials(['target(build());',
        'import { merge } from "api"; function f(x){target(merge(x,x));}'], '.js')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    decision, = result['slots']
    assert decision['status'] == 'context_afterview'
    assert decision['admit_transfer'] is None
    assert len(decision['donor']['supply']['holes']) == 1
    assert len(decision['donor']['supply']['references']) == 2
    assert 'host_value_evaluated_once_and_shared' in decision['obligations']


def test_shared_hole_cannot_be_bound_to_two_different_host_arguments():
    _, _, projection, index = materials(['target("left", "right");',
                                         'function f(x){target(x,x);}'], '.js')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    assert len(result['slots']) == 2
    assert all(x['reason'] == 'shared_hole_host_bindings_conflict' for x in result['slots'])
    assert all(x['admit_transfer'] is None for x in result['slots'])


def test_shared_host_binding_allows_both_identity_slots():
    _, _, projection, index = materials(['const value = build(); target(value,value);',
                                         'function f(x){target(x,x);}'], '.js')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    assert len(result['slots']) == 2
    assert all(x['status'] == 'identity_after_binding' for x in result['slots'])


def test_argument_side_effects_do_not_prove_equal_repeated_host_reads():
    _, _, projection, index = materials(['let value=1; target(value,change(),value);',
                                         'function f(x){target(x,0,x);}'], '.js')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    assert all(x['reason'] == 'shared_hole_host_bindings_conflict' for x in result['slots'])


def test_prior_argument_call_use_does_not_supply_a_fresh_bare_formal():
    _, _, projection, index = materials(['target(1,1);',
        'import { change } from "api"; function f(x){target(change(x),x);}'], '.js')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    slot = next(row for row in result['slots'] if row['slot'] == 'arg1')
    assert slot['reason'] == 'call_arguments_not_simple_reads'


@pytest.mark.parametrize('suffix,host,donor', [
    ('.js', 'target(1);', 'function f(x){const y=x; y.k=1; target(x);}'),
    ('.go', 'package p\nfunc a(){target(1)}',
     'package p\nfunc f(x *T){y:=x; y.k=1; target(x)}'),
    ('.py', 'target(1)', 'def f(x):\n y=x\n y.k=1\n target(x)'),
])
def test_formal_alias_mutation_cannot_be_called_identity(suffix, host, donor):
    _, _, projection, index = materials([host, donor], suffix)
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    decision, = result['slots']
    assert decision['reason'] == 'call_not_first_direct_body_value'
    assert decision['admit_transfer'] is None


def test_interpolated_strings_are_opaque_evaluations_for_shared_holes():
    _, _, projection, index = materials([
        'target(f"{next_item()}", f"{next_item()}")',
        'def f(x):\n target(x,x)'], '.py')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    assert all(x['reason'] == 'shared_hole_host_bindings_conflict' for x in result['slots'])


@pytest.mark.parametrize('donor,reason', [
    ('function f(x){x++;target(x);}', 'call_not_first_direct_body_value'),
    ('function f(x){effect(x);target(x);}', 'call_not_first_direct_body_value'),
    ('function f(x){function g(){target(x);}}', 'formal_capture_across_callable'),
    ('function f(x=1){target(x);}', 'nonplain_formal_parameter'),
    ('function f(x,y){target(x+y);}', 'requires_exactly_one_formal_hole'),
    ('function f(x){target(unknown(x));}', 'unbound_nonformal_data_or_callable'),
    ('function f(x,y=change(x)){target(x);}', 'callable_has_nonplain_parameters'),
    ('function f(x,y){target(x,y.value);}', 'call_arguments_not_simple_reads'),
])
def test_unproved_dataflow_stays_unresolved_not_package_rejection(donor, reason):
    _, _, projection, index = materials(['target(1);', donor], '.js')
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    if reason is None:
        assert result['status'] == 'existing'
    else:
        decision = next(row for row in result['slots'] if row['slot'] == 'arg0')
        assert decision['status'] == 'unresolved'
        assert decision['reason'] == reason
        assert decision['admit_transfer'] is None


@pytest.mark.parametrize('suffix,host,donor', [
    ('.js', 'target(1);', 'function f(x){const out=target(x);return out;}'),
    ('.js', 'target(1);', 'function f(x){return target(x);}'),
    ('.js', 'target(1);', 'const f=(x)=>target(x);'),
    ('.js', 'target(1);', 'function f(x){target(x);x=2;}'),
    ('.js', 'target(1);', 'function f(x /* value */){target(x);}'),
    ('.py', 'target(1)', 'def f(x):\n out=target(x)\n return out'),
    ('.py', 'target(1)', 'def f(x):\n return target(x)'),
    ('.py', 'target(1)', 'f=lambda x:target(x)'),
    ('.py', 'target(1)', 'def f(\n x, # value\n):\n target(x)'),
    ('.go', 'package p\nfunc a(){target(1)}',
     'package p\nfunc f(x int){out:=target(x);consume(out)}'),
    ('.go', 'package p\nfunc a(){target(1)}',
     'package p\nfunc f(x int)int{return target(x)}'),
])
def test_first_direct_call_result_assignment_and_return_are_identity(suffix, host, donor):
    _, _, projection, index = materials([host, donor], suffix)
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    decision, = result['slots']
    assert decision['status'] == 'identity_after_binding'


@pytest.mark.parametrize('suffix,host,donor', [
    ('.js', 'target(1);', 'function f(x){delete x.k;target(x);}'),
    ('.py', 'target(1)', "def f(x):\n del x['k']\n target(x)"),
    ('.go', 'package p\nfunc a(){target(1)}',
     'package p\nfunc f(x chan int){x<-1;target(x)}'),
    ('.go', 'package p\nfunc a(){target(1)}',
     'package p\nfunc f(x chan int){<-x;target(x)}'),
    ('.js', 'target(1);',
     'function f(x){function change(){x.push(1);}change();target(x);}'),
    ('.py', 'target(1)',
     'def f(x):\n def change():\n  x.append(1)\n change()\n target(x)'),
])
def test_prefix_execution_is_outside_the_identity_proof_subset(suffix, host, donor):
    _, _, projection, index = materials([host, donor], suffix)
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    decision, = result['slots']
    assert decision['reason'] == 'call_not_first_direct_body_value'
    assert decision['admit_transfer'] is None


def test_instantiated_helper_and_opaque_result_are_not_rejected_for_recipe_tags():
    programs, analyses, projection, index = materials([
        'package p\nfunc check(){target("a")}',
        'package p\nfunc f(x string){target(x)}\nfunc check(){f("b")}',
        'package p\nfunc check(){target(Produce(Config))}',
    ], '.go')
    programs[2]['parts'] = [{'source': 'same-version-fixture', 'ranges': [[0, 50]]}]
    for donor in [1, 2]:
        result = index.bind_rows(0, rows(projection, 0)[0], donor, rows(projection, donor)[0])
        assert result['status'] == 'existing'
    marker, = next(row for row in classify_open_recipes(analyses[2]) if row['api'] == 'target')['slots']
    assert 'Config' in marker['unresolved_names']
    assert marker['producer_calls'] == ('Produce',)
    assert programs[2]['parts']


@pytest.mark.parametrize('calls', [
    'f(1); function g(y){f(y);}',
    'function g(y){f(y);}',
    'function g(y){f(produce(y));}',
])
def test_formal_source_does_not_erase_instantiated_or_derived_caller_supplies(calls):
    _, analyses, projection, index = materials([
        'target(2);', 'function f(x){target(x);}' + calls], '.js')
    marker = next(row for row in classify_open_recipes(analyses[1]) if row['api'] == 'target')['slots'][0]
    assert marker['parameters']
    assert not marker['only_unbound_parameter']
    result = index.bind_rows(0, rows(projection, 0)[0], 1, rows(projection, 1)[0])
    decision, = result['slots']
    assert decision['reason'] == 'formal_recipe_contains_other_supplies'
    assert decision['admit_transfer'] is None


def test_definition_refs_preserve_shared_formal_classification():
    _, analyses, _, _ = materials(['function f(x){const v=x;target(v,v);}'], '.js')
    marker = next(row for row in classify_open_recipes(analyses[0]) if row['api'] == 'target')
    assert [slot['parameters'] for slot in marker['slots']] == [(0,), (0,)]
    assert marker['slots'][1]['definition_references']


def test_real_grammar_parameter_nodes_are_not_formal_recipe_tags():
    program = {'path': 'probe.rs', 'text': 'fn f() { target(move |i: u32| { i + 1 }); }',
               'name': 'f', 'id': 'rust-closure', 'parts': []}
    analysis = program_profile(program)
    assert 'parameter' in repr(analysis['operations'])
    rows = classify_open_recipes(analysis)
    assert all(not slot['parameters'] for row in rows for slot in row['slots'])


def test_shared_recipe_dag_is_walked_as_a_graph_not_expanded_as_a_tree():
    definitions = [['definition', 0, ['parameter', 0]]]
    for i in range(1, 25):
        definitions.append(['definition', i, ['same_source_parameter_candidates',
            [['definition_ref', i - 1], ['definition_ref', i - 1]]]])
    recipe = [('arg0', ['syntax', definitions]), ('arg1', ['definition_ref', 24])]
    analysis = {'operations': {'target': [((repr(recipe), '[]'), ('[]', '[]'), [])]}}
    row, = classify_open_recipes(analysis)
    assert row['slots'][1]['parameters'] == (0,)
    assert row['slots'][1]['caller_candidate_groups'] == 24


def test_extra_port_facts_are_not_deleted_with_a_formal_value():
    _, _, projection, index = materials(['target(1);', 'function f(x){target(x);}'], '.js')
    host, donor = rows(projection, 0)[0], deepcopy(rows(projection, 1)[0])
    donor['ports'] = tuple((slot, (*atoms, ('condition', ('state_constraint', 'present')))
                           if slot == 'arg0' else atoms) for slot, atoms in donor['ports'])
    result = index.bind_rows(0, host, 1, donor)
    decision, = result['slots']
    assert decision['admit_transfer'] is None
    assert decision['reason'] == 'open_slot_has_additional_unbound_atoms'


def test_distinct_occurrences_do_not_borrow_one_anothers_parameter_binding():
    _, _, projection, index = materials(['target(1);', 'function f(x){target(x);target(x);}'], '.js')
    donor, = rows(projection, 1)
    assert len(donor['receipt']['operation_ranges']) == 2
    result = index.bind_rows(0, rows(projection, 0)[0], 1, donor)
    assert result['reason'] == 'donor_requires_occurrence_instantiation'
