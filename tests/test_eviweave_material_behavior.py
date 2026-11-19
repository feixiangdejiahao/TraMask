"""Material ownership and H/F joins over real source parsers."""
import hashlib
import json
import subprocess

import pytest

from eviweave.material_behavior import MaterialBehaviorBridge, original_coordinates
from eviweave.program_search import program_profile
from eviweave.source_return_ports import recover_return_ports


def source(text, path='example.py'):
    return {'text': text, 'path': path, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def material(sources, sid='s', ranges=None, parts=()):
    entry = sources[sid]
    raw = entry['text'].encode()
    ranges = [[0, len(raw)]] if ranges is None else ranges
    return {'id': 'program', 'source': sid, 'path': entry['path'], 'sha256': entry['sha256'],
            'ranges': ranges, 'text': b'\n'.join(raw[a:b] for a, b in ranges).decode(),
            'parts': list(parts), 'carrier_ids': []}


def span(raw, text):
    at = raw.index(text.encode())
    return [at, at + len(text.encode())]


def test_primary_h_occurrences_join_exact_original_utf8_coordinates_and_graph_is_shared():
    text = '# 中文\ndef unused():\n other()\n\ndef retained():\n value = build("值")\n check(value)\n'
    sources = {'s': source(text)}
    raw = text.encode()
    ranges = [span(raw, '# 中文'), [raw.index(b'def retained'), len(raw)]]
    p = material(sources, ranges=ranges)
    h = program_profile(p)
    bridge = MaterialBehaviorBridge(sources)
    projected = bridge.project(p, occurrences=h['occurrences'])
    shared = bridge.shared_source('s')
    graph, behavior = bridge._graphs['s'], bridge._graphs['s'].behavior_index
    second = bridge.project({**p, 'id': 'another'}, occurrences=h['occurrences'])
    assert bridge.shared_source('s') is shared
    assert bridge._graphs['s'] is graph and graph.behavior_index is behavior
    assert len(bridge.shared_sources) == 1
    operations = {op['id']: op for op in shared['behavior']['operations']}
    owned = projected['pieces'][0]['owned']['operation_refs']
    assert {operations[identity]['name'] for identity in owned} == {'build', 'check'}
    assert all(row['status'] == 'same_exact_source_occurrence' for row in projected['occurrence_alignment'])
    assert next(row for row in projected['occurrence_alignment'] if row['api'] == 'build')['source_ranges'] == [span(raw, 'build("值")')]
    assert second['pieces'] == projected['pieces']
    assert 'build("值")' not in json.dumps(projected, ensure_ascii=False)


def test_cross_join_expression_keeps_fragments_and_explicit_unknown():
    text = 'def check():\n consume(1, 2)\n'
    sources = {'s': source(text)}
    raw = text.encode()
    p = material(sources, ranges=[span(raw, 'consume(1,'), span(raw, '2)')])
    h = program_profile(p)
    result = MaterialBehaviorBridge(sources).project(p, occurrences=h['occurrences'])
    occurrence = next(row for row in result['occurrence_alignment'] if row['api'] == 'consume')
    assert occurrence['status'] == 'unknown'
    assert occurrence['reason'] == 'closed_span_crosses_material_join'
    assert occurrence['source_ranges'] == p['ranges']
    assert occurrence['join_ranges'] == [[10, 11]]
    assert occurrence['operation_refs'] == []
    with pytest.raises(ValueError, match='outside'):
        original_coordinates(p['ranges'], [0, 999])


def test_source_ownership_query_keeps_pieces_without_building_unrelated_graphs():
    helper = 'def helper():\n value = build()\n return value\n'
    raw = helper.encode()
    split = raw.index(b' return')
    sources = {'a': source('check()\n', 'a.py'), 'b': source(helper, 'b.py'),
               'other': source('def unrelated():\n other()\n', 'other.py')}
    ranges = [[[0, split]], [[split, len(raw)]]]
    p = material(sources, 'a', parts=[*({'source': 'b', 'ranges': r} for r in ranges),
                                    {'source': 'other', 'ranges': [[0, len(sources['other']['text'].encode())]]}])
    local = MaterialBehaviorBridge(sources)
    pieces = local.project_source_pieces(p, 'b')
    assert set(local.shared_sources) == {'b'}
    assert [piece['ranges'] for piece in pieces] == ranges
    assert local.project_source_pieces(p, 'not-supplied') == []
    full = MaterialBehaviorBridge(sources).project(p)
    assert pieces == [piece for piece in full['pieces'] if piece['source'] == 'b']
    scopes = {scope for piece in pieces for scope in piece['owned']['scope_refs']}
    assert not any(scope['id'] in scopes and scope['kind'] == 'function'
                   for scope in local.shared_source('b')['behavior']['scopes'])


def test_h_keyword_wrapper_maps_only_through_exact_original_ast_name_and_value():
    text = '# 前文\ndef retained():\n result = factory(200, content=body(), headers={"key": "value"})\n'
    sources = {'s': source(text)}
    raw = text.encode()
    p = material(sources, ranges=[[raw.index(b'def retained'), len(raw)]])
    h = program_profile(p)
    bridge = MaterialBehaviorBridge(sources)
    projected = bridge.project(p, occurrences=h['occurrences'])
    factory = next(o for o in projected['occurrence_alignment'] if o['api'] == 'factory')
    keywords = [p for p in factory['input_alignment'] if p['basis'] == 'exact_keyword_argument_AST_value_child']
    assert {p['port_refs'][0]['role'] for p in keywords} == {'keyword:content', 'keyword:headers'}
    content = next(p for p in keywords if p['port_refs'][0]['role'] == 'keyword:content')
    assert content['source_ranges'] == [span(raw, 'content=body()')]
    facts = bridge.shared_source('s')['behavior']
    operation = next(o for o in facts['operations'] if o['id'] in factory['operation_refs'])
    assert next(p for p in operation['arguments'] if p['role'] == 'keyword:content')['range'] == span(raw, 'body()')


def test_captured_cell_owns_only_supplied_uses_and_keeps_external_definition_boundary():
    text = 'shared = build()\ndef first():\n consume(shared)\ndef second():\n other(shared)\n'
    sources = {'s': source(text)}
    raw = text.encode()
    p = material(sources, ranges=[span(raw, 'consume(shared)')])
    bridge = MaterialBehaviorBridge(sources)
    piece = bridge.project(p)['pieces'][0]
    facts = bridge.shared_source('s')['behavior']
    shared = next((i, c) for i, c in enumerate(facts['cells']) if c['binding'][1] == 'shared')
    index, cell = shared
    assert len(cell['uses']) == 2
    selected = next(c for c in piece['owned']['cell_refs'] if c['cell'] == index)
    assert len(selected['use_refs']) == 1
    assert selected['definition_refs'] == []
    assert cell['uses'][selected['use_refs'][0]]['operation'] in piece['owned']['operation_refs']
    assert set(cell['definitions']) <= set(piece['boundary']['definition_refs'])
    assert all(use['operation'] not in piece['owned']['operation_refs']
               for i, use in enumerate(cell['uses']) if i not in selected['use_refs'])


def test_parts_and_existing_helper_argument_receipts_connect_to_shared_native_ports():
    primary = 'package p\nfunc check() { helper("input") }\n'
    helper = 'package p\nfunc helper(value string) { consume(value) }\n'
    sources = {'s': source(primary, 'check.go'), 'helper': source(helper, 'helper.go')}
    a, b = primary.encode(), helper.encode()
    p = material(sources, parts=[{'source': 'helper', 'ranges': [[0, len(b)]]}])
    declaration = span(b, 'func helper(value string) { consume(value) }')
    p['helper_dependencies'] = [{
        'invocation': {'source': 's', 'range': span(a, 'helper("input")')},
        'declaration': {'source': 'helper', 'range': declaration},
        'arguments': [{'formal': {'source': 'helper', 'range': span(b, 'value')},
                       'actuals': [{'source': 's', 'range': span(a, '"input"')}]}],
        'argument_basis': 'lexical_callee_and_source_argument_positions_not_execution'}]
    bridge = MaterialBehaviorBridge(sources)
    result = bridge.project(p)
    assert len(bridge.shared_sources) == 2
    assert len(result['pieces'][1]['owned']['operation_refs']) == 1
    binding = result['helper_bindings'][0]
    assert binding['status'] == 'source_positions_aligned'
    assert binding['certainty'] == p['helper_dependencies'][0]['argument_basis']
    argument = binding['arguments'][0]
    assert argument['actual_port_refs'][0]['role'] == 'positional:0'
    assert argument['parameter_definition_refs'] == {'helper:parameter:1:value': 'owned'}
    # A supplied body does not make the omitted formal/header supplied code.
    body_only = {**p, 'parts': [{'source': 'helper', 'ranges': [span(b, 'consume(value)')]}]}
    limited = bridge.project(body_only)
    assert limited['helper_bindings'][0]['declaration_ownership'] == 'boundary'
    assert limited['helper_bindings'][0]['arguments'][0]['parameter_definition_refs'] == {'helper:parameter:1:value': 'boundary'}
    assert 'helper:parameter:1:value' not in limited['pieces'][1]['owned']['definition_refs']


def test_supplied_port_keeps_its_definition_without_owning_enclosing_operation():
    text = 'shared = build()\ndef check():\n consume(shared)\n'
    sources = {'s': source(text)}
    raw = text.encode()
    use = span(raw, 'consume(shared)')
    argument = [use[0] + len('consume('), use[1] - 1]
    bridge = MaterialBehaviorBridge(sources)
    piece = bridge.project(material(sources, ranges=[argument]))['pieces'][0]
    assert piece['owned']['operation_refs'] == []
    assert any(port['role'] == 'positional:0' for port in piece['owned']['port_refs'])
    assert piece['boundary']['operation_refs']
    assert piece['boundary']['definition_refs']
    assert sum(len(cell['use_refs']) for cell in piece['owned']['cell_refs']) == 1


def test_empty_callable_before_kept_scope_preserves_original_scope_references():
    text = 'function empty() {}\nfunction kept(x) { consume(x); }\n'
    sources = {'s': source(text, 'example.ts')}
    bridge = MaterialBehaviorBridge(sources)
    projected = bridge.project(material(sources))
    shared = bridge.shared_source('s')
    by_id = {scope['id']: scope for scope in shared['behavior']['scopes']}
    assert 2 in projected['pieces'][0]['owned']['scope_refs']
    assert by_id[2]['name'] == 'kept'


def test_variable_declarator_helper_receipt_follows_exact_value_child_to_scope():
    from eviweave.validation_programs import recover_validation_programs

    primary = 'import {helper} from "./helper.js"; it("case", () => helper("input"));'
    helper = 'export const helper = (value) => consume(value);'
    sources = {'s': source(primary, '/app/check.js'), 'helper': source(helper, '/app/helper.js')}
    a, b = primary.encode(), helper.encode()
    body = span(a, 'it("case", () => helper("input"))')
    recovered = recover_validation_programs(
        [{'id': 'case', 'source': 's', 'name': 'case', 'start': body[0], 'end': body[1],
          'kind': 'formal_test', 'execution_actions': []}],
        {sid: {'path': entry['path'], 'raw': entry['text'].encode()} for sid, entry in sources.items()})
    p = recovered['programs'][0]
    assert p['helper_dependencies'][0]['declaration']['range'] == span(b, 'helper = (value) => consume(value)')
    bridge = MaterialBehaviorBridge(sources)
    binding = bridge.project(p)['helper_bindings'][0]
    assert binding['status'] == 'source_positions_aligned'
    assert binding['scope_refs'] == [1]
    assert binding['arguments'][0]['parameter_definition_refs'] == {'helper:parameter:1:value': 'owned'}


def test_helper_callable_with_same_range_as_module_uses_original_ast_scope_identity():
    primary = 'from helper import helper\nhelper("input")'
    helper = 'def helper(value): consume(value)'
    sources = {'s': source(primary), 'helper': source(helper, 'helper.py')}
    a, b = primary.encode(), helper.encode()
    p = material(sources, parts=[{'source': 'helper', 'ranges': [[0, len(b)]]}])
    p['helper_dependencies'] = [{
        'invocation': {'source': 's', 'range': span(a, 'helper("input")')},
        'declaration': {'source': 'helper', 'range': [0, len(b)]},
        'arguments': [{'formal': {'source': 'helper', 'range': span(b, 'value')},
                       'actuals': [{'source': 's', 'range': span(a, '"input"')}]}],
        'argument_basis': 'lexical_callee_and_source_argument_positions_not_execution'}]
    bridge = MaterialBehaviorBridge(sources)
    binding = bridge.project(p)['helper_bindings'][0]
    assert [s['range'] for s in bridge.shared_source('helper')['behavior']['scopes']] == [[0, len(b)], [0, len(b)]]
    assert binding['scope_refs'] == [1]
    assert binding['arguments'][0]['parameter_definition_refs'] == {'helper:parameter:1:value': 'owned'}


def test_shared_cell_does_not_expand_unprovided_sibling_consumers_into_boundaries():
    text = 'shared = build()\n' + ''.join(f'def case_{i}():\n consume(shared)\n' for i in range(32))
    sources = {'s': source(text)}
    raw = text.encode()
    p = material(sources, ranges=[span(raw, 'def case_0():\n consume(shared)')])
    bridge = MaterialBehaviorBridge(sources)
    piece = bridge.project(p)['pieces'][0]
    assert len(piece['owned']['operation_refs']) == 1
    assert piece['boundary']['operation_refs'] == []
    assert len(piece['boundary']['relation_refs']) == 1
    facts = bridge.shared_source('s')['behavior']
    external = facts['relations']['edges'][piece['boundary']['relation_refs'][0]]
    assert external['kind'] == 'lexical_cell_definition'
    assert external['from'] in piece['boundary']['definition_refs']
    shared_cell = next(c for c in facts['cells'] if c['binding'][1] == 'shared')
    assert len(shared_cell['uses']) == 32
    assert len(facts['relations']['edges']) > 64


def test_existing_candidate_and_cfg_certainty_are_not_upgraded():
    text = 'function test(x) { if(x) requiredIf("type", "a"); const f = () => consume(x); wrap(f); }'
    sources = {'s': source(text, 'example.ts')}
    bridge = MaterialBehaviorBridge(sources)
    projected = bridge.project(material(sources))
    facts = bridge.shared_source('s')['behavior']
    required = next(op for op in facts['operations'] if op['name'] == 'requiredIf')
    assert required['observation']['kind'] == 'name_candidate'
    assert required['observation']['reached'] == 'not_established'
    wrap = next(op for op in facts['operations'] if op['name'] == 'wrap')
    assert wrap['callback_values'][0]['invocation'] == 'not_established'
    assert all(facts['cfg'][i]['certainty'] == 'may_flow' for i in projected['pieces'][0]['owned']['cfg_refs'])
    assert all(op['execution'] == 'static' for op in facts['operations'])


def test_parse_failure_is_preserved_and_source_receipt_mismatch_raises():
    sources = {'s': source('def invalid(:\n')}
    bridge = MaterialBehaviorBridge(sources)
    projected = bridge.project(material(sources))
    assert projected['pieces'][0]['owned']['operation_refs'] == []
    assert bridge.shared_source('s')['behavior']['issues'][0]['kind'] == 'source_parse_error'
    with pytest.raises(ValueError, match='reproduce'):
        bridge.project({**material(sources), 'text': 'other text'})
    with pytest.raises(ValueError, match='digest differ'):
        bridge.project({**material(sources), 'sha256': 'wrong'})


def derived_snapshot(tmp_path, host, part=None):
    files = {'go.mod': 'module example.org/bridge\n', 'api/api.go': '''package api
type Report struct { Value int }
func Pair() (*Report, error) { return &Report{}, nil }
func (r *Report) Read() int { return r.Value }
''', 'host_test.go': host}
    if part is not None:
        files['helper_test.go'] = part
    for name, text in files.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(tmp_path), '-c', 'user.name=Research', '-c',
                    'user.email=research@example.org', 'commit', '-qm', 'decoded source snapshot'], check=True)
    sources = {name: source(subprocess.check_output(
        ['git', '-C', str(tmp_path), 'show', 'HEAD:' + name]).decode(), str(tmp_path / name)) for name in files}
    p = material(sources, 'host_test.go', parts=[] if part is None else [
        {'source': 'helper_test.go', 'ranges': [[0, len(part.encode())]]}])
    recovered = recover_return_ports([p], sources, {s['path']: s['sha256'] for s in sources.values()})
    return sources, p, recovered


def test_decoded_raw_utf8_crlf_maps_to_own_source_and_keeps_all_host_input_owners(tmp_path):
    payload = 'package main\r\nimport "example.org/bridge/api"\r\nfunc main() { report, err := api.Pair(); _ = report; _ = err; _ = "值" }\r\n'
    host = '// 中文前文\npackage host\nfunc Probe() { code := `' + payload + '`; first(code); second(code) }\n'
    sources, p, recovered = derived_snapshot(tmp_path, host)
    embedding, = recovered['embedded_sources']
    assert embedding['candidate_grammar'] == 'go' and embedding['parse_status'] == 'parsed'
    assert embedding['literal_decoding']['status'] == 'exact'
    decoded = recovered['derived_sources'][embedding['source']]['text'].encode()
    assert decoded == payload.replace('\r', '').encode()
    assert b'\r' not in decoded
    original = host.encode()
    for segment in embedding['literal_decoding']['mapping']:
        assert segment['kind'] == 'identity'
        assert decoded[slice(*segment['decoded'])] == original[slice(*segment['source'])]
    h = program_profile(p)
    bridge = MaterialBehaviorBridge(sources, derived_inputs=recovered)
    projection = bridge.project(p, occurrences=h['occurrences'])
    frame, = projection['derived_input_frames']
    assert frame['status'] == 'source_owned_input_frame'
    owners = {h['occurrences'][row['occurrence']]['api']: row for row in frame['host_input_owners']}
    assert set(owners) == {'first', 'second'}
    assert all(row['slot'] == 'arg0' and row['status'] == 'source_input_owner' for row in owners.values())
    assert all(row['port_refs'][0]['role'] == 'positional:0' for row in owners.values())
    assert {row['output_refs'][0]['output_slot'] for row in frame['output_bindings']} == {0, 1}
    internal_results = {ref['result'] for row in frame['output_bindings'] for ref in row['output_refs']}
    host_results = {op['result']['id'] for op in bridge.shared_source('host_test.go')['behavior']['operations']}
    assert internal_results.isdisjoint(host_results)
    assert all(ref.startswith(embedding['source'] + ':') for ref in internal_results)
    seed = recovered['seeds'][frame['output_bindings'][0]['seed_ref']]
    assert embedding['origin']['content_range'][0] + seed['A_call']['range'][0] != original.index(b'api.Pair()')
    assert all(value == 'not_established' for value in embedding['activation'].values())
    assert len(bridge.shared_sources) == 2
    first_graph = bridge._graphs[embedding['source']]
    bridge.project(p, occurrences=h['occurrences'])
    assert bridge._graphs[embedding['source']] is first_graph


def test_part_raw_origin_uses_its_own_h_coordinates_without_primary_owner_inheritance(tmp_path):
    payload = 'package main\nimport "example.org/bridge/api"\nfunc main() { _, _ = api.Pair() }\n'
    part = '// 附件\npackage host\nfunc helper() { evaluate(`' + payload + '`) }\n'
    sources, p, recovered = derived_snapshot(tmp_path, 'package host\nfunc Probe() { helper() }\n', part)
    primary = program_profile(p)
    part_h = program_profile(material(sources, 'helper_test.go'))
    bridge = MaterialBehaviorBridge(sources, derived_inputs=recovered)
    frame, = bridge.project(p, occurrences=primary['occurrences'],
                           part_occurrences={0: part_h['occurrences']})['derived_input_frames']
    assert frame['origin_piece_refs'] == [1]
    owner, = frame['host_input_owners']
    assert owner['piece'] == 1 and owner['occurrence'] == 0
    assert owner['slot'] == 'arg0' and owner['status'] == 'source_input_owner'
    assert frame['output_bindings']
    assert recovered['embedded_sources'][0]['origin']['source'] == 'helper_test.go'
    no_part_profile, = bridge.project(p, occurrences=primary['occurrences'])['derived_input_frames']
    assert no_part_profile['host_input_owners'] == []
    assert no_part_profile['host_binding_status'] == 'unknown'


def test_package_prefixed_dsl_is_opaque_and_never_enters_f_as_go(tmp_path):
    host = 'package host\nfunc Probe() { evaluate(`package authz\nallow { input.user == "admin" }`) }\n'
    sources, p, recovered = derived_snapshot(tmp_path, host)
    embedding, = recovered['embedded_sources']
    assert embedding['candidate_grammar'] == 'go' and embedding['parse_status'] == 'unparsed'
    assert recovered['derived_sources'][embedding['source']]['text'].startswith('package authz')
    bridge = MaterialBehaviorBridge(sources, derived_inputs=recovered)
    frame, = bridge.project(p, occurrences=program_profile(p)['occurrences'])['derived_input_frames']
    assert frame['status'] == 'opaque_unknown'
    assert frame['piece'] is None and frame['output_bindings'] == []
    assert embedding['source'] not in bridge.shared_sources
    assert frame['host_input_owners']


def test_interpreted_go_literal_is_not_reinterpreted_by_derived_bridge(tmp_path):
    host = 'package host\nfunc Probe() { evaluate("package main\\nfunc main() {}") }\n'
    sources, p, recovered = derived_snapshot(tmp_path, host)
    assert recovered['derived_sources'] == {} and recovered['embedded_sources'] == []
    projected = MaterialBehaviorBridge(sources, derived_inputs=recovered).project(
        p, occurrences=program_profile(p)['occurrences'])
    assert projected['derived_input_frames'] == []


def test_derived_receipt_does_not_supply_an_omitted_origin_literal(tmp_path):
    payload = 'package main\nimport "example.org/bridge/api"\nfunc main() { _, _ = api.Pair() }\n'
    host = 'package host\nfunc Probe() { evaluate(`' + payload + '`); other() }\n'
    sources, p, recovered = derived_snapshot(tmp_path, host)
    limited = material(sources, 'host_test.go', ranges=[span(host.encode(), 'other()')])
    bridge = MaterialBehaviorBridge(sources, derived_inputs=recovered)
    frame, = bridge.project(limited, occurrences=program_profile(limited)['occurrences'])['derived_input_frames']
    assert frame['status'] == 'unknown' and frame['reason'] == 'origin_literal_not_supplied'
    assert frame['piece'] is None and frame['output_bindings'] == []
    assert recovered['embedded_sources'][0]['source'] not in bridge.shared_sources
