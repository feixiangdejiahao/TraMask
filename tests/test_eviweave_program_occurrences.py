"""Occurrence provenance must survive profile grouping and recipe memoization."""
import ast
import json

import pytest

from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile


def profile(text, path='example.py'):
    program = {'text': text, 'path': path}
    analysis = program_profile(program)
    return analysis, program_relations(program, analysis)


def excerpt(text, span):
    return text.encode()[span[0]:span[1]].decode()


@pytest.mark.parametrize(('path', 'text'), [
    ('x.py', 'target(wrap(source()))\n'),
    ('x.ts', 'target(wrap(source()));'),
    ('x.go', 'package p\nfunc f(){target(wrap(source()))}'),
    ('x.rs', 'fn f(){target(wrap(source()));}'),
])
def test_input_cut_is_actual_expression_not_a_recursive_provider(path, text):
    analysis, _ = profile(text, path)
    target, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    cut, = target['input_expressions']
    assert cut['slot'] == 'arg0'
    assert excerpt(text, cut['range']) == 'wrap(source())'
    assert {row[0] for row in target['input_sources'][0]['operation_ranges']} == {'wrap', 'source'}


@pytest.mark.parametrize(('path', 'text'), [
    ('x.py', 'def first():\n    x = source()\n    target(x)\ndef second():\n    y = source()\n    target(y)\n'),
    ('x.js', 'function first(){ const x = source(); target(x); } function second(){ const y = source(); target(y); }'),
    ('x.ts', 'function first(){ const x = source(); target(x); } function second(){ const y = source(); target(y); }'),
    ('x.go', 'package p\nfunc first(){ x := source(); target(x) }; func second(){ y := source(); target(y) }'),
    ('x.rs', 'fn first(){ let x = source(); target(x); } fn second(){ let y = source(); target(y); }'),
])
def test_same_profile_occurrences_keep_their_own_providers_and_scopes(path, text):
    analysis, relations = profile(text, path)
    assert analysis['issues'] == []
    assert len(analysis['operations']['target']) == 1
    occurrences = [analysis['occurrences'][index] for index in relations['target'][0]['occurrence_indices']]
    assert len(occurrences) == 2
    assert occurrences[0]['scope'] != occurrences[1]['scope']
    providers = []
    for occurrence in occurrences:
        assert occurrence['profile'] == 0
        assert excerpt(text, occurrence['range']).startswith('target(')
        source, = occurrence['input_sources']
        assert source['slot'] == 'arg0'
        provider, = source['operation_ranges']
        assert provider[0] == 'source'
        assert excerpt(text, provider[1:]) == 'source()'
        assert occurrence['scope'][1] <= provider[1] < provider[2] <= occurrence['scope'][2]
        providers.append(provider)
    assert providers[0] != providers[1]


def test_reused_definition_feeds_both_slots_without_borrowing_other_call_occurrences():
    text = 'value = source()\nalias = value\ntarget(alias, value, source())\n'
    analysis, _ = profile(text)
    target, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    slots = {row['slot']: row['operation_ranges'] for row in target['input_sources']}
    assert slots['arg0'] == slots['arg1']
    assert slots['arg0'] != slots['arg2']
    assert all(len(providers) == 1 for providers in slots.values())
    assert slots['arg0'][0][1] == text.index('source()')
    assert slots['arg2'][0][1] == text.rindex('source()')
    assert 'definition_ref' in repr(analysis['operations']['target'])


@pytest.mark.parametrize(('path', 'text'), [
    ('x.py', "fixture = ['file007', 7]\ntarget(fixture)\nfixture = ['file008', 8]\ntarget(fixture)\n"),
    ('x.js', "let fixture = ['file007', 7]; target(fixture); fixture = ['file008', 8]; target(fixture);"),
    ('x.rs', 'fn f(){ let mut fixture = ("file007", 7); target(fixture); fixture = ("file008", 8); target(fixture); }'),
    ('x.go', 'package p\nfunc f(){ fixture := []any{"file007", 7}; target(fixture); fixture = []any{"file008", 8}; target(fixture) }'),
])
def test_scalar_sidecar_uses_existing_provider_and_keeps_same_profile(path, text):
    analysis, _ = profile(text, path)
    calls = [row for row in analysis['occurrences'] if row['api'] == 'target']
    assert len(calls) == 2 and calls[0]['profile'] == calls[1]['profile']
    for call, name, number in zip(calls, ['file007', 'file008'], ['7', '8'], strict=True):
        sources = analysis['operation_sources']['target'][call['profile']]['scalar_literals']
        literals = [excerpt(text, sources[index]) for index in call['source_indices']['scalar_literals']]
        assert len(literals) == 2
        assert any(name in value for value in literals) and number in literals
        assert all(('file008' if name == 'file007' else 'file007') not in value for value in literals)


def test_parameter_candidates_keep_recursive_provenance_for_each_reused_slot():
    text = 'def helper(value):\n    target(value, value)\nhelper(first())\nhelper(second())\n'
    analysis, _ = profile(text)
    target, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    left, right = target['input_sources']
    assert left['operation_ranges'] == right['operation_ranges']
    assert {row[0] for row in left['operation_ranges']} == {'first', 'second'}
    assert all(row[1] > target['range'][1] for row in left['operation_ranges'])


def test_observers_have_actual_ranges_and_killed_binding_does_not_inherit_them():
    text = 'value = source(1)\nvalue = source(2)\nassert value.ready\n'
    analysis, relations = profile(text)
    first, second = [row for row in analysis['occurrences'] if row['api'] == 'source']
    assert first['observations'] == []
    assert first['unresolved'] == ['no_existing_observation']
    assert {row['kind'] for row in second['observations']} == {'assert', 'field'}
    for observation in second['observations']:
        role = relations['source'][second['profile']]['observation_roles'][observation['role']]
        assert role[0] == observation['kind']
        assert observation['basis'] == 'same_scope_may_flow'
        expected = 'assert value.ready' if observation['kind'] == 'assert' else 'value.ready'
        assert excerpt(text, observation['range']) == expected


def test_nested_framework_observer_is_located_without_becoming_subject_operation():
    text = 'import { expect } from "vitest"; function check(){ expect(source()).toBe(1); }'
    analysis, relations = profile(text, 'example.ts')
    source, = [row for row in analysis['occurrences'] if row['api'] == 'source']
    assert set(analysis['operations']) == {'source'}
    observed = [row for row in source['observations'] if row['kind'] == 'observer_call']
    assert {excerpt(text, row['range']) for row in observed} == {'expect(source())', 'expect(source()).toBe(1)'}
    assert all(row['basis'] == 'nested_syntax' for row in observed)
    assert all(relations['source'][source['profile']]['observation_roles'][row['role']][0] == 'observer_call'
               for row in observed)


def test_rust_macro_observer_occurrences_are_not_merged_with_their_shared_profile():
    text = 'fn check(){ assert!(ready()); assert!(ready()); }'
    analysis, relations = profile(text, 'x.rs')
    ready = [analysis['occurrences'][index] for row in relations['ready'] for index in row['occurrence_indices']]
    assert len(ready) == 2
    assert ready[0]['profile'] == ready[1]['profile']
    spans = []
    for occurrence in ready:
        observation, = [row for row in occurrence['observations'] if row['kind'] == 'macro_observer']
        assert excerpt(text, observation['range']) == 'assert!(ready())'
        assert observation['basis'] == 'macro_token_containment'
        assert observation['scope'] == occurrence['scope']
        spans.append(observation['range'])
    assert spans[0] != spans[1]


def test_sidecar_and_relation_references_survive_json_round_trip():
    text = 'value = source()\ntarget(value, value)\nassert value.ready\n'
    analysis, original = profile(text)
    restored = json.loads(json.dumps(analysis))
    assert program_relations({'text': text, 'path': 'example.py'}, restored) == original
    for occurrence in analysis['occurrences']:
        observations = ast.literal_eval(analysis['operations'][occurrence['api']][occurrence['profile']][1][0])
        assert all(observations[row['role']][0] == row['kind'] for row in occurrence['observations'])


def test_unparsed_macro_call_preserves_unknown_scope_and_input_attribution():
    text = 'fn check(){ assert!(value.reason().is_none()); }'
    analysis, _ = profile(text, 'x.rs')
    unknown, = [row for row in analysis['occurrences'] if row['api'] == 'is_none']
    assert unknown['scope'] is None
    assert 'input_provenance_unresolved' in unknown['unresolved']
    assert 'scope_unresolved' in unknown['unresolved']
    observer, = unknown['observations']
    assert excerpt(text, observer['range']) == 'assert!(value.reason().is_none())'
    assert observer['basis'] == 'macro_token_containment'
    assert observer['scope'][0] == 'function_item'


def test_same_profile_callback_consumers_keep_their_own_input_condition_witnesses():
    text = '''package p
import "sync/atomic"
func check() {
    // 中文范围
    var saved atomic.Int64
    Register(func(event Message) { saved.Store(event.Ticket) })
    Consume(saved.Load())
    Consume(saved.Load())
}'''
    analysis, rows = profile(text, 'x.go')
    assert len(rows['Consume']) == 1
    occurrences = [analysis['occurrences'][index] for index in rows['Consume'][0]['occurrence_indices']]
    assert len(occurrences) == 2
    for occurrence in occurrences:
        sources = analysis['operation_sources']['Consume'][occurrence['profile']]
        conditions = [sources['input_relations'][index] for index in occurrence['source_indices']['input_relations']]
        assert len(conditions) == 2
        assert all(row[0] == ('callback_shared_input', 'arg0', 'sync/atomic', ('Ticket',)) for row in conditions)
        read, = [row[1:] for row in conditions if excerpt(text, row[1:]) == 'saved.Load()']
        assert occurrence['range'][0] < read[0] < read[1] < occurrence['range'][1]
        callback, = [row for row in analysis['callback_links']
                      if tuple(row['consumer_range']) == occurrence['range']]
        assert callback['certainty'] == 'static_may_flow'
        assert tuple(callback['input_range']) == read
