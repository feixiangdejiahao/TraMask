from copy import deepcopy
import hashlib
import json

import pytest

from eviweave.embedded_root_ownership import source_carrier_score_view
from eviweave.material_connection_search import restore_projection
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources


def go(body):
    return 'package p\nfunc probe(){' + body + '}\n'


def material(source, *, path='probe.go', issue='Support `emit` and `Consumer`.'):
    program = {'id': hashlib.sha256(source.encode()).hexdigest(), 'path': path,
               'text': source, 'name': 'probe', 'parts': [{'kind': 'existing', 'text': 'unchanged'}]}
    analysis = program_profile(program)
    assert not any(issue['kind'] == 'program_projection_parse_error' for issue in analysis['issues'])
    guidance = public_guidance(issue, '')
    projection = project_material_ports([program], [analysis], guidance,
        prepared=prepare_port_sources([program], [analysis], guidance))
    projection = restore_projection(json.loads(json.dumps(projection)))
    original = deepcopy((program, analysis, projection))
    result = source_carrier_score_view([program], [analysis], projection)
    assert original == (program, analysis, projection)
    for api, rows in projection['programs'][0].items():
        for before, after in zip(rows, result['projection']['programs'][0][api]):
            assert before['ports'] is after['ports']
            assert before['signature'] == after['signature']
            assert {target for target in before['targets'] if not target.startswith('embedded:')} <= set(after['targets'])
            assert after['receipt']['target_port_bindings'] == [binding
                for bindings in after['target_bindings'].values() for binding in bindings]
    return program, analysis, projection, result


def embedded_rows(result, api):
    return [row for row in result['projection']['programs'][0][api] if 'embedded:emit' in row['targets']]


def test_whole_input_chain_loses_only_downstream_embedded_qualification():
    program, analysis, projection, result = material(go(
        'raw:=`emit(1)`; compiled:=Compile(raw); run:=Run(compiled); Consumer(run)'))
    assert [entry['api'] for entry in result['removed']] == ['Run', 'Consumer']
    assert embedded_rows(result, 'Compile')
    assert not embedded_rows(result, 'Run')
    assert not embedded_rows(result, 'Consumer')
    assert 'Consumer' in result['projection']['programs'][0]['Consumer'][0]['targets']
    assert source_carrier_score_view([program], [analysis], result['projection'])['removed'] == []


@pytest.mark.parametrize('body', [
    'raw:=`emit(1)`; Consumer([]any{Compile(raw),raw})',
    'raw:=`emit(1)`; result:=Compile(raw); Consumer(result,raw)',
    'raw:=`emit(1)`; result:=Compile(raw); Consumer(map[string]any{"value":result,"raw":raw})',
    'raw:=`emit(1)`; result:=Compile(raw); Consumer([]any{result})',
])
def test_a_whole_slot_or_separate_slot_with_raw_bypass_stays_owned(body):
    _, _, _, result = material(go(body))
    assert not result['removed']
    assert embedded_rows(result, 'Consumer')
    assert any(entry['api'] == 'Consumer' and entry['reasons'] for entry in result['unknown'])


@pytest.mark.parametrize('source,path', [
    ('raw="emit(1)"\nresult=Compile(raw)\nConsumer(result if flag else raw)\n', 'probe.py'),
    ('const raw="emit(1)"; const result=Compile(raw); Consumer(flag ? result : raw);', 'probe.js'),
    ('const raw="emit(1)"; Consumer([Compile(raw), raw]);', 'probe.js'),
])
def test_conditional_and_array_inputs_are_not_silently_reduced_to_a_call(source, path):
    _, _, _, result = material(source, path=path)
    assert not result['removed']
    assert embedded_rows(result, 'Consumer')


def test_all_slots_can_share_one_named_provider_through_definition_refs():
    _, _, _, result = material(go('raw:=`emit(1)`; result:=Compile(raw); Consumer(result,result)'))
    removed, = result['removed']
    assert removed['api'] == 'Consumer'
    proof, = removed['occurrences']
    assert [slot['slot'] for slot in proof['slots']] == ['arg0', 'arg1']
    assert len({slot['provider_occurrence'] for slot in proof['slots']}) == 1


def test_identical_text_at_different_ranges_keeps_the_independent_literal():
    program, _, _, result = material(go('a:=`emit(1)`; b:=`emit(1)`; c:=Compile(a); Consumer(c,b)'))
    removed, = result['removed']
    assert removed['api'] == 'Consumer'
    consumer, = embedded_rows(result, 'Consumer')
    binding, = consumer['target_bindings']['embedded:emit']
    remaining, = binding['literal_ranges']
    assert tuple(remaining) != tuple(removed['literal_range'])
    raw = program['text'].encode()
    assert raw[slice(*remaining)] == raw[slice(*removed['literal_range'])] == b'`emit(1)`'


def test_independent_repeated_calls_remain_independent_occurrences():
    _, _, _, result = material(go('raw:=`emit(1)`; Compile(raw); Compile(raw)'))
    assert not result['removed']
    retained, = result['unknown']
    assert retained['api'] == 'Compile'
    assert len(retained['occurrences']) == 2
    assert len({tuple(proof['range']) for proof in retained['occurrences']}) == 2


def test_one_uninvoked_closure_occurrence_prevents_removing_the_whole_grouped_row():
    _, _, _, result = material(go(
        'raw:=`emit(1)`; c:=Compile(raw); Consumer(c); later:=func(){Consumer(c)}; _=later'))
    assert not result['removed']
    consumer, = [entry for entry in result['unknown'] if entry['api'] == 'Consumer']
    assert len(consumer['occurrences']) == 2
    assert {reason['reason'] for reason in consumer['reasons']} == {'provider_has_different_or_unresolved_scope'}


def test_same_helper_different_calls_do_not_merge_contexts_or_internal_roots():
    source = ('package p\nfunc helper(code string) any{return Compile(code)}\n'
              'func probe(){a:=`emit(1)`;b:=`emit(2)`;c:=helper(a);d:=helper(b);Consumer(c);Consumer(d)}')
    _, analysis, _, result = material(source)
    assert len(result['removed']) == 2
    assert {row['api'] for row in result['removed']} == {'Consumer'}
    providers = {row['occurrences'][0]['slots'][0]['provider_occurrence'] for row in result['removed']}
    assert len(providers) == 2
    assert {analysis['occurrences'][index]['api'] for index in providers} == {'helper'}
    assert embedded_rows(result, 'Compile') and embedded_rows(result, 'helper')


def test_alias_cycle_is_retained_without_inventing_a_call_provider():
    _, _, _, result = material(go('raw:=`emit(1)`; a:=raw; b:=a; a=b; Consumer(a)'))
    assert not result['removed']
    assert embedded_rows(result, 'Consumer')
    assert result['unknown'][0]['reasons'][0]['reason'] == 'no_named_input_provider'


def test_recursive_helpers_are_not_collapsed_or_given_a_returnability_proof():
    source = ('package p\nfunc left(code string) any{return right(code)}\n'
              'func right(code string) any{return left(code)}\n'
              'func probe(){raw:=`emit(1)`;Consumer(left(raw))}')
    _, analysis, _, result = material(source)
    assert any(issue['reason'] == 'recursive_return_not_expanded' for issue in analysis['issues'])
    assert embedded_rows(result, 'left') and embedded_rows(result, 'right')
    assert {row['api'] for row in result['removed']} == {'Consumer'}
    assert {row['api'] for row in result['unknown']} == {'left', 'right'}


def test_source_formatter_counterexample_limits_this_factor_to_score_attribution():
    source = ('package p\nfunc format_source(code string) string{return code}\n'
              'func probe(){raw:=`emit(1)`; Eval(format_source(raw))}')
    _, _, original, result = material(source)
    removed, = result['removed']
    assert removed['api'] == 'Eval'
    assert removed['reason'] == 'earlier_source_carrier_scoring_ablation'
    assert set(removed['not_proved']) == {'redundant_execution', 'embedded_executor_identity', 'returned_byte_identity'}
    assert 'embedded:emit' in original['programs'][0]['Eval'][0]['targets']
    assert not embedded_rows(result, 'Eval')


def test_nested_calls_with_the_same_api_are_not_disambiguated_by_order():
    _, _, _, result = material(go('raw:=`emit(1)`; Consumer(Compile(Compile(raw)))'))
    assert embedded_rows(result, 'Consumer')
    assert any(reason['reason'] == 'whole_input_call_has_no_unique_named_provider'
               for entry in result['unknown'] if entry['api'] == 'Consumer' for reason in entry['reasons'])


def test_utf8_ranges_are_source_owned_after_non_ascii_prefix():
    source = 'package p\n// 中文前缀\nfunc probe(){raw:=`emit("汉")`; c:=Compile(raw); Consumer(c)}'
    program, _, _, result = material(source)
    removed, = result['removed']
    assert program['text'].encode()[slice(*removed['literal_range'])].decode() == '`emit("汉")`'
    proof, = removed['occurrences']
    assert program['text'].encode()[slice(*proof['range'])] == b'Consumer(c)'


def test_ast_definition_field_is_not_a_recipe_memo_definition():
    source = ('class Base:\n    @property\n    def payload(self):\n        return "emit(1)"\n'
              'Consumer(Base)\n')
    _, _, _, result = material(source, path='probe.py')
    assert result['summary']['literal_qualifications_before'] > 0


def test_material_order_does_not_change_each_programs_source_receipts():
    p1, a1, x1, _ = material(go('raw:=`emit(1)`; c:=Compile(raw); Consumer(c)'))
    p2, a2, x2, _ = material(go('// 偏移\nraw:=`emit(2)`; c:=Compile(raw); Consumer(c)'))
    outputs = []
    for programs, analyses, operations in (([p1, p2], [a1, a2], [x1['programs'][0], x2['programs'][0]]),
                                           ([p2, p1], [a2, a1], [x2['programs'][0], x1['programs'][0]])):
        result = source_carrier_score_view(programs, analyses, {**x1, 'programs': operations})
        outputs.append({entry['program']: {key: value for key, value in entry.items() if key != 'program_index'}
                        for entry in result['removed']})
    assert outputs[0] == outputs[1]
