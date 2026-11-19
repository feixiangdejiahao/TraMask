"""Common influence paths checked against real parsed source and frozen F facts."""
import json

from eviweave.convergence import (
    _walk, compile_saved_behavior, convergence_facts, mapping_keys,
    merge_convergence_facts, prepare_convergence_query, prepare_saved_behavior, query_convergence,
)
from eviweave.evidence import SourceGraph
from eviweave.slice_behavior import source_behavior


def facts(code, source='a', suffix='.py', start=0):
    return convergence_facts([{'source': source, 'start': start, 'text': code}], {source: 'test' + suffix})


def saved(code, source='a', selected=None):
    graph = SourceGraph({'id': source, 'path': 'test.py', 'raw': code.encode()})
    assert not graph.issues
    document = {'nodes': graph.export_nodes(), 'issues': graph.issues,
                'behavior': source_behavior(graph, range(len(graph.nodes)))}
    parsed = facts(code, source)
    endpoints = [{'source': source, 'start': op['ref']['bytes'][0], 'end': op['ref']['bytes'][1],
                  'kind': 'field' if op['kind'].startswith(('member_', 'subscript_')) else 'call',
                  'target': op['target']} for op in parsed['operations']]
    return compile_saved_behavior(document, selected_nodes=selected, endpoints=endpoints, source=source), document


def adjacency(f):
    from collections import defaultdict
    outgoing = defaultdict(list)
    for edge in f['edges']:
        outgoing[edge['from']].append(edge)
    return outgoing


def test_exact_bodies_and_absolute_positions_survive_serialization():
    code = 'from lib import Resource\nr = Resource(data=b"bad", live=True)\n'
    f = facts(code, start=301)
    assert f['resources'] == [{'source': 'a', 'start': 301, 'text': code}]
    operation = next(op for op in f['operations'] if op['kind'] == 'call')
    assert operation['ref'] == {'source': 'a', 'bytes': [301 + code.index('Resource(data'), 301 + len(code) - 1]}
    assert json.loads(json.dumps(f))['edges']


def test_same_expression_is_not_a_new_condition_across_saved_and_parsed_adapters():
    code = 'from lib import Resource\nr = Resource(data=b"bad", live=True)\n'
    frozen, _ = saved(code)
    parsed = facts(code, 'b')
    assert mapping_keys(frozen, {'Resource'}) == mapping_keys(parsed, {'Resource'})
    assert query_convergence(frozen, parsed, {'Resource'})['bindings'] == []
    assert query_convergence(parsed, frozen, {'Resource'})['bindings'] == []


def test_literal_change_uses_the_same_condition_policy_in_all_four_adapters():
    left = 'from lib import combine\nx=combine(1, flag=True)\nassert x\n'
    right = left.replace('combine(1', 'combine(2')
    parsed_a, parsed_b = facts(left), facts(right, 'b')
    saved_a, _ = saved(left)
    saved_b, _ = saved(right, 'b')
    for a in (parsed_a, saved_a):
        for b in (parsed_b, saved_b):
            result = query_convergence(a, b, {'combine'})
            assert result['status'] == 'convergent'
            assert {binding['role'] for binding in result['bindings']} == {'positional:0'}
            assert {binding['difference_basis'] for binding in result['bindings']} == {'expression_text_control'}
            assert result['resolved_sink_count'] == 0


def test_unknown_callee_input_result_is_weak_even_with_an_actual_observation():
    a = facts('from lib import combine\nx=combine(1, flag=True)\nassert x\n')
    b = facts('from lib import combine\nx=combine(1, flag=False)\nassert x\n', 'b')
    result = query_convergence(a, b, {'combine'})
    assert any(s['evidence_class'] == 'bare_uninterpreted_result' for s in result['sinks'])
    assert any(s['evidence_class'] == 'actual_observed_q' for s in result['sinks'])
    assert result['resolved_sink_count'] == 0
    assert all(s['evidence_level'] in {'bare_call_result', 'unresolved_dependency'} for s in result['sinks'])


def test_unused_local_parameter_has_no_return_or_observation_path():
    a = facts('def choose(x, unused):\n return x\nvalue=choose(1, True)\nassert value\n')
    b = facts('def choose(x, unused):\n return x\nvalue=choose(1, False)\nassert value\n', 'b')
    call = next(op for op in a['operations'] if op['leaf'] == 'choose')
    unused = next(p for p in call['ports'] if p['role'] == 'positional:1')
    assert call['result'] not in _walk([unused['id']], adjacency(a))
    assert query_convergence(a, b, {'choose'})['sinks'] == []
    assert {e['evidence']['parameter'] for e in a['edges'] if e['kind'] == 'local_callee_return_dependency'} == {'x'}


def test_rhs_read_dependency_cannot_bypass_resolved_unused_callee_argument():
    code = 'def identity(flag):\n return flag\ndef choose(x, unused):\n return x\nflag=identity(True)\nvalue=choose(1,flag)\nassert value\n'
    a, b = facts(code), facts(code.replace('identity(True)', 'identity(False)'), 'b')
    result = query_convergence(a, b, {'identity', 'choose'})
    assert not any(s['sink']['kind'] == 'observed_q' for s in result['sinks'])
    identity = next(op for op in a['operations'] if op['leaf'] == 'identity')
    q = next(n for n in a['nodes'] if n['kind'] == 'observed_q')
    assert q['id'] not in _walk([identity['result']], adjacency(a))


def test_resolved_callee_guard_dependency_reaches_actual_q():
    a = facts('def choose(x, flag):\n if flag:\n  return x\n return 0\nvalue=choose(1, True)\nassert value\n')
    b = facts('def choose(x, flag):\n if flag:\n  return x\n return 0\nvalue=choose(1, False)\nassert value\n', 'b')
    result = query_convergence(a, b, {'choose'})
    assert any(s['sink']['kind'] == 'observed_q' and s['evidence_level'] == 'resolved_dependency' for s in result['sinks'])
    assert any(e['kind'] == 'source_control' for e in a['edges'])
    assert any(e['evidence'].get('source_data_dependency') for e in a['edges'])


def test_same_method_name_on_different_constructor_owners_does_not_map():
    a = facts('from lib import Left\nr=Left()\nr.consume(1, True)\nassert r.closed\n')
    b = facts('from lib import Right\nr=Right()\nr.consume(1, False)\nassert r.closed\n', 'b')
    result = query_convergence(a, b, {'consume'})
    assert result['bindings'] == []
    assert result['status'] == 'unknown'


def test_math_min_cannot_map_into_grid_width_by_shared_number_or_output():
    a = facts('from layout import Grid\ng=Grid(width=10, fractional=True)\nprint(g.width)\n')
    b = facts('from math import min\nx=min(10, 20)\nprint(x)\n', 'b')
    result = query_convergence(a, b, {'Grid', 'min', 'width'})
    assert not result['bindings']
    assert not result['sinks']


def test_go_testing_context_and_expected_do_not_feed_actual_q():
    code = 'package p\nfunc Test(t *T) { expected := Resource(); actual := Other(); require.Equal(t, expected, actual) }'
    f = facts(code, suffix='.go')
    observation = next(op for op in f['operations'] if op['leaf'] == 'Equal' and op['observed_q'])
    q = next(n for n in f['nodes'] if n['id'] == observation['observed_q'][0])
    assert code.encode()[q['ref']['bytes'][0]:q['ref']['bytes'][1]].decode() == 'actual'
    expected = next(op for op in f['operations'] if op['leaf'] == 'Resource' and op['kind'] == 'call')
    actual = next(op for op in f['operations'] if op['leaf'] == 'Other' and op['kind'] == 'call')
    assert q['id'] not in _walk([expected['result']], adjacency(f))
    assert q['id'] in _walk([actual['result']], adjacency(f))
    assert not any(n['kind'] == 'result' and n.get('leaf') == 'Equal' for n in f['nodes'])


def test_unknown_assertion_helper_does_not_guess_actual_expected_argument_roles():
    f = facts('actual=Resource()\nexpected=Other()\nassertHelper(expected, actual)\n')
    assert not any(n['kind'] == 'observed_q' for n in f['nodes'])
    assert any(row['kind'] == 'observation_actual_operand_unresolved' for row in f['unknowns'])


def test_donor_adds_observer_tail_when_a_has_no_observation():
    a = facts('from lib import Resource\nr=Resource(data=b"bad")\nr.consume()\n')
    b = facts('from lib import Resource\nr=Resource(data=b"ok")\nr.consume()\nassert r.closed\n', 'b')
    assert not any(n['kind'] == 'observed_q' for n in a['nodes'])
    result = query_convergence(a, b, {'consume'})
    observers = [s for s in result['sinks'] if s['evidence_class'] == 'proposed_donor_observer']
    assert observers
    assert any(s['sink']['kind'] == 'field' and s['sink']['leaf'] == 'closed' for s in observers)
    assert all(s['binding']['kind'] == 'proposed_observer_tail_transfer' for s in observers)
    assert all(any(e['kind'] == 'proposed_owner_result_binding' for e in s['a_path']) for s in observers)


def test_existing_observer_on_another_instance_does_not_suppress_donor_tail():
    code = 'from lib import Resource\nr1=Resource(data=b"bad")\nr1.consume()\n'
    b = facts('from lib import Resource\nr=Resource(data=b"ok")\nr.consume()\nassert r.closed\n', 'b')
    for a in (facts(code), facts(code + 'r2=Resource(data=b"ok")\nassert r2.closed\n')):
        result = query_convergence(a, b, {'consume'})
        assert any(s['evidence_class'] == 'proposed_donor_observer' and s['sink'].get('leaf') == 'closed' for s in result['sinks'])


def test_callable_member_lookup_never_maps_to_a_call_result():
    a = facts('from lib import Resource\nr=Resource()\nr.consume()\nr.reset()\nassert r.closed\n')
    b = facts('from lib import Resource\nr=Resource()\nr.consume()\nassert r.closed\n', 'b')
    result = query_convergence(a, b, {'consume'})
    a_operations = {op['result']: op for op in a['operations']}
    b_operations = {op['result']: op for op in b['operations']}
    for binding in result['bindings']:
        if binding['kind'] == 'proposed_observer_tail_transfer':
            assert a_operations[binding['a_node']]['kind'] == b_operations[binding['b_node']]['kind']
    assert all(not op['callable_lookup'] for op, _ in prepare_convergence_query(a, {'consume'})['roots'])


def test_existing_same_owner_observation_keeps_its_unresolved_cut_and_sources():
    a = facts('from lib import Resource\nr=Resource()\nr.consume()\nr.reset()\nassert r.closed\n')
    b = facts('from lib import Resource\nr=Resource()\nr.consume()\nassert r.closed\n', 'b')
    result = query_convergence(a, b, {'consume'})
    cuts = [row for row in result['unknowns'] if row['kind'] == 'existing_observation_cut_unresolved']
    assert cuts
    assert all(row['mapped_target']['source'] == 'a' for row in cuts)
    assert all(row['a_observers'] and row['b_observers'] for row in cuts)
    assert all({ref['source'] for ref in row['b_observers']} == {'b'} for row in cuts)


def test_rebinding_same_constructor_does_not_connect_old_call_to_new_state():
    f = facts('from lib import Resource\nr=Resource()\nr.mutate()\nr=Resource()\nassert r.closed\n')
    mutation = next(op for op in f['operations'] if op['leaf'] == 'mutate' and op['kind'] == 'call')
    closed = next(op for op in f['operations'] if op['leaf'] == 'closed')
    assert mutation['owner'] == closed['owner']
    assert mutation['owner_value'] != closed['owner_value']
    assert closed['result'] not in _walk([mutation['result']], adjacency(f))


def test_same_local_names_in_different_frames_do_not_share_state():
    f = facts('from lib import Resource\ndef left():\n r=Resource()\n r.mutate()\ndef right():\n r=Resource()\n assert r.closed\n')
    mutation = next(op for op in f['operations'] if op['leaf'] == 'mutate' and op['kind'] == 'call')
    closed = next(op for op in f['operations'] if op['leaf'] == 'closed')
    assert mutation['scope'] != closed['scope']
    assert closed['result'] not in _walk([mutation['result']], adjacency(f))


def test_saved_selection_does_not_add_unseen_observer_or_merge_fragment_scopes():
    code = 'from lib import Resource\nr=Resource(True)\nassert r.closed\n'
    frozen, document = saved(code)
    constructor = next(op for op in document['behavior']['operations'] if op['kind'] == 'call')
    selected = compile_saved_behavior(document, [constructor['statement']], source='a')
    assert not any(n['kind'] == 'observed_q' for n in selected['nodes'])
    assert not any(op['leaf'] == 'closed' for op in selected['operations'])
    assert any(n['kind'] == 'observed_q' for n in frozen['nodes'])
    first, second = facts('r=Resource(True)\n', start=10), facts('assert r.closed\n', start=100)
    merged = merge_convergence_facts([first, second])
    assert len(merged['edges']) == len(first['edges']) + len(second['edges'])


def test_saved_call_summaries_keep_two_callsite_actual_values_separate():
    code = 'def identity(value):\n return value\na=1\nb=2\nfirst=identity(a)\nsecond=identity(b)\nassert second\n'
    _, document = saved(code)
    operations = document['behavior']['operations']
    calls = []
    for op in operations:
        if op['kind'] == 'call' and op['name'] == 'identity':
            scope = op['targets'][0]['scope']
            parameter = next(d['id'] for d in document['behavior']['definitions'] if d['value_kind'] == 'parameter' and d['binding'] == [scope, 'value'])
            calls.append({'site': ['a', op['statement']], 'behavior': {'operation': op['id'], 'return_operations': [
                returned['id'] for returned in operations if returned['scope'] == scope and returned['kind'] == 'return']},
                'arguments': [{'definition': parameter, 'parameter': 'value', 'ports': ['positional:0']}]})
    index = prepare_saved_behavior(document)
    f = compile_saved_behavior(document, source='a', calls=calls, prepared=index)
    first, second = [op for op in f['operations'] if op['kind'] == 'call' and op['leaf'] == 'identity']
    first_actual = first['ports'][0]['id']
    assert first['result'] in _walk([first_actual], adjacency(f))
    assert second['result'] not in _walk([first_actual], adjacency(f))
    assert not any(e['kind'] in {'bound_call_argument', 'bound_call_return'} for e in f['edges'])


def test_saved_expression_only_selection_keeps_guard_and_write_value_as_frontier():
    code = 'from lib import Resource\nflag=True\nif flag:\n x=Resource(1,2)\n'
    _, document = saved(code)
    call = next(op for op in document['behavior']['operations'] if op['kind'] == 'call')
    selected = compile_saved_behavior(document, [call['statement']], ranges=[call['expression_range']], source='a')
    assert not any(node['kind'] in {'guard', 'definition'} for node in selected['nodes'])
    assert not any(edge['kind'] == 'source_control' for edge in selected['edges'])
    assert any(row['kind'] == 'guard_outside_saved_slice' for row in selected['unknowns'])
    assert any(row['kind'] == 'definition_outside_saved_slice' for row in selected['unknowns'])

    code = 'r=Resource()\nr.closed=compute(1)\n'
    _, document = saved(code)
    write = next(op for op in document['behavior']['operations'] if op['kind'] == 'member_write')
    selected = compile_saved_behavior(document, [write['statement']], ranges=[write['expression_range']], source='a')
    assert not any(port['role'] == 'written_value' for op in selected['operations'] for port in op['ports'])
    assert any(row['kind'] == 'port_outside_saved_slice' and row['role'] == 'written_value' for row in selected['unknowns'])


def test_saved_hidden_producer_definition_stays_frontier_instead_of_rhs_shortcut():
    code = 'from lib import identity\ndef choose(x,unused):\n return x\nflag=identity(True)\nvalue=choose(1,flag)\nassert value\n'
    _, document = saved(code)
    operations = document['behavior']['operations']
    hidden = next(op for op in operations if op['name'] == 'choose')
    selected = [row['id'] for row in document['nodes'] if row['id'] != hidden['statement']]
    f = compile_saved_behavior(document, selected, source='a')
    assert not any(op['leaf'] == 'choose' for op in f['operations'])
    value = next(d['id'] for d in document['behavior']['definitions'] if d['binding'][1] == 'value')
    assert not any(node['id'] == value for node in f['nodes'])
    assert any(row['kind'] == 'definition_outside_saved_slice' and row['definition'] == value for row in f['unknowns'])
    identity = next(op for op in f['operations'] if op['leaf'] == 'identity')
    q = next(n for n in f['nodes'] if n['kind'] == 'observed_q')
    assert q['id'] not in _walk([identity['result']], adjacency(f))


def test_exact_d_entry_roots_override_terms_and_keep_compiled_query_equivalent():
    a = facts('from lib import combine\nx=combine(1, flag=True)\nassert x\n')
    b = facts('from lib import combine\nx=combine(1, flag=False)\nassert x\n', 'b')
    root = next(op for op in a['operations'] if op['leaf'] == 'combine')
    refs = {(root['ref']['source'], *root['ref']['bytes'])}
    prepared = prepare_convergence_query(a, set(), anchor_refs=refs)
    result = query_convergence(a, b, set(), prepared=prepared)
    assert result['sinks']
    assert result == query_convergence(a, b, set(), anchor_refs=refs)
    assert mapping_keys(a, anchor_refs=refs) == mapping_keys(b)


def test_unparsed_and_embedded_programs_remain_unknown_without_invented_paths():
    bad = facts('def broken(:\n return 1\n')
    assert bad['nodes'] == []
    assert any(row['kind'] == 'source_parse_error' for row in bad['unknowns'])
    embedded = facts('package p\nvar program = `n := 0; f := func() { n++ }`\n', suffix='.go')
    assert any(row['kind'] == 'opaque_embedded_language' for row in embedded['unknowns'])
    assert not any(op['leaf'] in {'f', 'n'} for op in embedded['operations'])
    assert query_convergence(bad, embedded, {'f'})['status'] == 'unknown'
