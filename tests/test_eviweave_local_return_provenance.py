import hashlib
import json

import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources


def material(text, name='a'):
    return {'id': name, 'path': 'probe.go', 'name': name, 'text': 'package p\n' + text,
            'sha256': hashlib.sha256(text.encode()).hexdigest(), 'parts': [], 'kind': 'formal_test'}


def project(programs, prepared=False):
    profiles = [program_profile(program) for program in programs]
    guidance = public_guidance('Support `Observe`.', '')
    options = {'prepared': prepare_port_sources(programs, profiles, guidance)} if prepared else {}
    return profiles, project_material_ports(programs, profiles, guidance, **options)


def returned_rows(projection, api='Acquire'):
    return [row for row in projection['programs'][0].get(api, [])
            if 'return_provenance' in row['receipt'] and 'Observe' in row['targets']]


@pytest.mark.parametrize('text,producer,argument,context_slots', [
    ('func build(v bool)*DB { return Acquire(v) }\n'
     'func check(){ kept:=build(true); kept.Observe(); build(false) }',
     'Acquire(v)', 'true', [0]),
    ('func build(v bool)*DB { Acquire(false); Noise(v); d:=Acquire(v); alias:=d; return alias }\n'
     'func check(){ discarded:=build(false); _=discarded; kept:=build(true); kept.Observe() }',
     'Acquire(v)', 'true', [0]),
    ('func choose(keep,unused *DB)*DB { Touch(unused); return keep }\n'
     'func forward(value,noise *DB)*DB { alias:=value; return choose(alias,noise) }\n'
     'func check(){ kept:=forward(Acquire(true),Acquire(false)); kept.Observe() }',
     'Acquire(true)', 'true', [0, 0]),
    ('func pair()(*DB,*DB){ return Acquire(false),Acquire(true) }\n'
     'func check(){ _,kept:=pair(); kept.Observe() }',
     'Acquire(true)', 'true', [1]),
])
def test_only_the_consumed_explicit_return_instantiates_a_provider(text, producer, argument, context_slots):
    program = material(text)
    profiles, projection = project([program])
    row, = returned_rows(projection)
    start, end = row['receipt']['operation_ranges'][0]
    assert program['text'][start:end] == producer
    assert row['ports'][0] == ('arg0', (('value', (argument, argument)),))
    provenance = row['receipt']['return_provenance']
    assert provenance['result_slot'] == 0
    assert [frame['result_slot'] for frame in provenance['call_context']] == context_slots
    assert all(binding['root_port'] == 'receiver' and binding['basis'] == 'local_return_provenance'
               for binding in row['target_bindings']['Observe'])
    assert 'same_source_parameter_candidates' not in repr(row['ports'])
    assert not any('Observe' in other['targets'] for api, rows in projection['programs'][0].items()
                   if api == 'Noise' for other in rows)
    assert not profiles[0]['issues']


@pytest.mark.parametrize('text', [
    'func build()*DB{return Acquire(true)}\n'
    'func check(){ build:=OtherFactory; kept:=build(); kept.Observe() }',
    'func build()*DB{return Acquire(true)}\n'
    'func check(build func()*DB){ kept:=build(); kept.Observe() }',
    'func helper(v *DB)*DB{ Acquire(false); return v }\n'
    'func check(){ discarded:=helper(Acquire(false)); _=discarded; kept:=Acquire(true); kept.Observe() }',
])
def test_shadowed_helpers_and_discarded_results_do_not_acquire_a_return_binding(text):
    _, projection = project([material(text)])
    assert returned_rows(projection) == []


def test_callsite_instances_keep_distinct_inputs_and_independent_equal_input_receipts():
    program = material('func build(v bool)*DB{return Acquire(v)}\n'
                       'func check(){ a:=build(true);a.Observe();b:=build(false);b.Observe();'
                       'c:=build(true);c.Observe() }')
    _, projection = project([program])
    rows = returned_rows(projection)
    assert len(rows) == 3
    assert rows[0]['signature'] == rows[2]['signature'] != rows[1]['signature']
    assert len({tuple(row['receipt']['return_provenance']['call_context'][0]['call_range'])
                for row in rows}) == 3
    assert len({tuple(row['target_bindings']['Observe'][0]['target_ranges'][0]) for row in rows}) == 3
    _, prepared = project([program], prepared=True)
    assert json.dumps(rows, sort_keys=True) == json.dumps(returned_rows(prepared), sort_keys=True)


def test_two_return_slots_of_one_call_do_not_mix_inputs():
    program = material('func pair(a,b bool)(*DB,*DB){return Acquire(a),Acquire(b)}\n'
                       'func check(){left,right:=pair(true,false);left.Observe();right.Observe()}')
    _, projection = project([program])
    rows = sorted(returned_rows(projection),
                  key=lambda row: row['receipt']['return_provenance']['call_context'][0]['result_slot'])
    assert len(rows) == 2
    assert [row['receipt']['return_provenance']['call_context'][0]['result_slot'] for row in rows] == [0, 1]
    assert [dict(row['ports'])['arg0'] for row in rows] == [
        (('value', ('true', 'true')),), (('value', ('false', 'false')),)]


def test_fixed_local_construction_keeps_its_existing_input_shape():
    program = material('func build()*DB{ options:=Plain{};d:=Acquire(options);d.Close();return d }\n'
                       'func check(){d:=build();d.Observe()}')
    _, projection = project([program])
    instance, = returned_rows(projection)
    static, = [row for row in projection['programs'][0]['Acquire']
               if 'return_provenance' not in row['receipt']]
    assert dict(instance['ports'])['arg0'] == dict(static['ports'])['arg0']


def test_external_producer_result_slot_is_distinct_from_helper_result_slot():
    program = material('func build()*DB{_,d:=Acquire(true);return d}\n'
                       'func check(){d:=build();d.Observe()}')
    _, projection = project([program])
    row, = returned_rows(projection)
    provenance = row['receipt']['return_provenance']
    assert provenance['result_slot'] == 1
    assert provenance['call_context'][0]['result_slot'] == 0


def test_ordinary_payload_abstraction_keeps_separate_callsite_receipts():
    program = material('func build(v string)*DB{return Acquire(v)}\n'
                       'func check(){a:=build("left");a.Observe();b:=build("right");b.Observe()}')
    _, projection = project([program])
    left, right = returned_rows(projection)
    assert left['signature'] == right['signature']
    actuals = [row['receipt']['return_provenance']['call_context'][0]['actual_bindings'][0]
               for row in (left, right)]
    assert [program['text'][start:end] for _, start, end in actuals] == ['"left"', '"right"']


def test_block_shadowing_ends_with_the_block():
    program = material('func build()*DB{return Acquire(true)}\n'
                       'func check(){ { build:=OtherFactory;d:=build();d.Observe() };'
                       'd:=build();d.Observe()}')
    _, projection = project([program])
    row, = returned_rows(projection)
    binding, = row['target_bindings']['Observe']
    assert binding['target_ranges'][0][0] == program['text'].rindex('d.Observe()')


@pytest.mark.parametrize('helper,reason', [
    ('func build()(d *DB){d=Acquire(true);return}', 'implicit_or_unresolved_return_slot'),
    ('func build()*DB{return build()}', 'recursive_return_not_expanded'),
    ('func build()*DB{holder:=Box{Value:Acquire(true)};return holder.Value}',
     'unsupported_return_expression'),
])
def test_unsupported_return_semantics_are_recorded(helper, reason):
    profiles, projection = project([material(helper + '\nfunc check(){d:=build();d.Observe()}')])
    assert returned_rows(projection) == []
    assert any(issue.get('reason') == reason for issue in profiles[0]['issues'])


def test_conditional_reassignment_is_unknown_instead_of_the_last_textual_provider():
    program = material('func build(flag bool)*DB{ d:=Acquire(false);if flag{d=Acquire(true)};return d }\n'
                       'func check(){d:=build(true);d.Observe()}')
    profiles, projection = project([program])
    assert returned_rows(projection) == []
    assert any(issue['reason'] == 'non_unique_or_unsupported_return_definition'
               for issue in profiles[0]['issues'] if issue['kind'] == 'local_return_unresolved')


def test_return_provider_ports_are_consumed_by_cross_material_transfer_scoring():
    programs = [material('func build(v bool)*DB{return Acquire(v)}\n'
                         'func check(){d:=build(false);d.Observe()}'),
                material('func other(){Acquire(true)}', 'b')]
    _, projection = project(programs, prepared=True)
    pair = {'a': 0, 'b': 1, 'common': ['Acquire'],
            'bytes': sum(len(program['text']) for program in programs)}
    ranked = rank_uniform_materials(programs, [0], [pair], projection)
    assert ranked['summary']['candidate_AB'] == 1
    assert any(choice['b'] == 1 for choice in ranked['choices'])
    table = ranked['atom_table']
    supplied = {at for at, atom in enumerate(table)
                if atom[:3] == ('provider_port', 'Acquire', 'arg0')
                and table[atom[3]] == ('value', ('true', 'true'))}
    assert supplied
    assert any(relation['target'] == 'Observe' and relation['port'] == 'receiver'
               and relation['atom'][0] in supplied
               for evidence in ranked['evidence'] if evidence['B'] == 'b'
               for relation in evidence['new_relations'])
