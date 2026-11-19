import hashlib
import json
from pathlib import Path

from eviweave.program_search import program_profile
from eviweave.result_use_paths import result_use_paths


def inspect(text, path='probe.ts'):
    program = {'id': hashlib.sha256(text.encode()).hexdigest(), 'path': path, 'text': text, 'name': 'probe', 'parts': []}
    analysis = program_profile(program)
    return program, analysis, result_use_paths(program, analysis, root_occurrences=range(len(analysis['occurrences'])))


def calls(result, api):
    return [i for i, node in enumerate(result['nodes']) if node['api'] == api]


def edges(result, provider, consumer, slot):
    return [e for e in result['edges'] if e['producer'] in calls(result, provider)
            and e['consumer'] in calls(result, consumer) and e['slot'] == slot]


def reaches(result, provider, consumer):
    reached, pending = set(calls(result, provider)), calls(result, provider)
    while pending:
        source = pending.pop()
        for edge in result['edges']:
            if edge['producer'] == source and edge['consumer'] not in reached:
                reached.add(edge['consumer'])
                pending.append(edge['consumer'])
    return bool(reached.intersection(calls(result, consumer)))


def test_destructured_callable_members_keep_separate_selection_and_receipts():
    program, _, result = inspect('const {run, dispose} = factory(target());\nrun(); dispose();')
    run, = edges(result, 'factory', 'run', 'callable')
    dispose, = edges(result, 'factory', 'dispose', 'callable')
    assert run['path'] == (('field', 'run'),)
    assert dispose['path'] == (('field', 'dispose'),)
    declaration, = run['receipt']['declarations']
    assert program['text'][slice(*declaration['definition_range'])] == '{run, dispose} = factory(target())'
    assert program['text'][slice(*declaration['use_range'])] == 'run'


def test_alias_destructuring_array_holes_and_await_keep_member_positions():
    _, _, result = inspect('const {run: f} = factory(); const [a,,b] = produce();\n'
                           'const reply = await f(); observe(reply.items[1]); observe(a,b);')
    assert edges(result, 'factory', 'f', 'callable')[0]['path'][0] == ('field', 'run')
    assert edges(result, 'f', 'observe', 'arg0')[0]['path'] == (
        ('await_expression',), ('field', 'items'), ('index', '1'))
    assert edges(result, 'produce', 'observe', 'arg0')[0]['path'][0] == ('index', '0')
    assert edges(result, 'produce', 'observe', 'arg1')[0]['path'][0] == ('index', '2')


def test_same_profile_calls_do_not_borrow_another_occurrences_value():
    _, analysis, result = inspect('const a=source(1); const b=source(2); observe(a); observe(b);')
    first, second = calls(result, 'source')
    assert analysis['occurrences'][first]['profile'] == analysis['occurrences'][second]['profile']
    observers = calls(result, 'observe')
    assert {(e['producer'], e['consumer']) for e in result['edges']} == {(first, observers[0]), (second, observers[1])}


def test_callback_body_does_not_become_argument_value_flow():
    _, _, result = inspect('consume(() => target());\nfunction hidden(){ return target(); }\nobserve(1);')
    assert not edges(result, 'target', 'consume', 'arg0')
    assert all(i not in result['contexts'] for i in calls(result, 'target'))
    assert any(x['reason'] == 'function_value_body_not_invoked' for x in result['unknown'])


def test_reassignment_shadowing_and_controlled_definition_are_explicit_boundaries():
    _, _, result = inspect('let x=target(); x=other(); observe(x);\n'
                           '{ const x=unrelated(); observe(x); }\n'
                           'if (ready) { var y=target(); } observe(y);')
    assert not edges(result, 'target', 'observe', 'arg0')
    assert edges(result, 'unrelated', 'observe', 'arg0')
    assert any(x['reason'] == 'controlled_or_reassigned_definition' for x in result['unknown'])


def test_unknown_computed_selection_does_not_claim_an_exact_result_slot():
    _, _, result = inspect('const x=target(); observe(x[index]);')
    assert not edges(result, 'target', 'observe', 'arg0')
    assert any(x['reason'] == 'computed_member_not_constant' for x in result['unknown'])


def test_class_heritage_is_construction_ancestry_not_alias_identity():
    _, _, result = inspect('class A extends create(target()) {}\nclass B extends wrap(A) {}\nobserve(B);')
    assert edges(result, 'create', 'wrap', 'arg0')[0]['path'] == (('class_derived',),)
    assert edges(result, 'wrap', 'observe', 'arg0')[0]['path'] == (('class_derived',),)
    for edge in result['edges']:
        assert edge['receipt']['execution'] == 'not_proven'
        assert edge['receipt']['argument_to_return_influence'] == 'not_proven'


def test_source_owned_free_references_are_not_merged_across_programs():
    _, _, first = inspect('const x=target(); JSON.parse(x);')
    _, _, second = inspect('const x=target(); Other.parse(x);')
    assert first['contexts'][calls(first, 'target')[0]]['shape'] != second['contexts'][calls(second, 'target')[0]]['shape']


def fixture(name):
    path = Path(__file__).parent / 'fixtures/result_use_paths' / name
    return inspect(path.read_text(), str(path))


def test_real_http_and_openapi_checks_keep_their_distinct_use_channels():
    _, _, spec = fixture('openapi.ts')
    _, _, response = fixture('response.ts')
    target = '@effect/platform.HttpApiEndpoint.sse'
    spec_root, = calls(spec, target)
    response_root, = calls(response, target)
    assert spec['contexts'][spec_root]['shape'] != response['contexts'][response_root]['shape']
    assert edges(spec, '@effect/platform.OpenApi.fromApi', 'stringify', 'arg0')[0]['path'] == (
        ('field', 'paths'), ('index', '/stream'), ('field', 'get'), ('field', 'responses'))
    assert edges(response, '@effect/platform.HttpApiBuilder.toWebHandler', 'handler', 'callable')[0]['path'][0] == ('field', 'handler')
    assert edges(response, '@effect/platform.HttpApiBuilder.toWebHandler', 'dispose', 'callable')[0]['path'][0] == ('field', 'dispose')
    assert edges(response, 'handler', 'text', 'receiver')[0]['path'][0] == ('await_expression',)
    assert edges(response, 'text', 'stringify', 'arg0')
    assert not edges(response, 'effect.Stream.make', 'effect.Effect.gen', 'arg0')


def test_real_state_test_preserves_receiver_and_observer_without_inventing_effect_flow():
    program, _, result = fixture('state.js')
    kea, = calls(result, '../../src.kea')
    observed = [e for e in result['edges'] if e['producer'] == kea and result['nodes'][e['consumer']]['observer']]
    assert any(('field', 'values') in e['path'] and ('field', 'userName') in e['path'] for e in observed)
    assert edges(result, '../../src.kea', 'setName', 'receiver')[0]['path'][-1] == ('field', 'actions')
    set_name, = calls(result, 'setName')
    assert set_name not in result['contexts']  # Its return is unused; state influence remains unproved.
    assert all(program['text'][slice(*e['receipt']['input_range'])] for e in observed)


def test_real_abort_test_keeps_promise_value_uses_but_does_not_expand_then_body():
    _, _, result = fixture('abort.js')
    array_inputs = [e for e in result['edges'] if e['consumer'] in calls(result, 'all') and e['slot'] == 'arg0']
    assert len(array_inputs) == 1
    array = array_inputs[0]['producer']
    assert result['nodes'][array]['kind'] == 'aggregate'
    assert {(e['producer'], e['slot']) for e in result['edges'] if e['consumer'] == array} == {
        (calls(result, 'abort')[0], ('index', '0')), (calls(result, 'abort')[1], ('index', '1'))}
    assert edges(result, 'all', 'then', 'receiver')
    assert not any(e['slot'] == 'arg0' and e['consumer'] in calls(result, 'then') for e in result['edges'])
    assert any(x['reason'] == 'function_value_body_not_invoked' for x in result['unknown'])


def test_parse_failure_and_unsupported_language_remain_visible():
    program = {'id': 'bad', 'path': 'bad.ts', 'text': 'const {'}
    assert result_use_paths(program, {'occurrences': []}, root_occurrences=[])['unknown'][0]['reason'] == 'source_parse_error'
    program = {'id': 'go', 'path': 'test.go', 'text': 'package p'}
    assert result_use_paths(program, {'occurrences': []}, root_occurrences=[])['unknown'][0]['reason'] == 'language_not_supported'


def test_js_class_and_ts_implements_have_distinct_runtime_dependencies():
    _, _, javascript = inspect('class C extends base() {} observe(C);', path='probe.js')
    assert edges(javascript, 'base', 'observe', 'arg0')[0]['path'] == (('class_derived',),)
    _, _, typescript = inspect('interface Shape {} class C implements Shape {} observe(C);')
    assert not typescript['edges']


def test_plain_alias_declarations_are_transparent_in_use_identity():
    prefix = 'import {create,show} from "m";\n'
    _, _, direct = inspect(prefix + 'const x=create(); show(x);')
    _, _, aliased = inspect(prefix + 'const x=create(); const y=x; show(y);')
    a, = calls(direct, 'm.create')
    b, = calls(aliased, 'm.create')
    assert direct['contexts'][a]['shape'] == aliased['contexts'][b]['shape']
    assert len(direct['edges'][0]['receipt']['declarations']) == 1
    assert len(aliased['edges'][0]['receipt']['declarations']) == 2


def test_root_context_and_downstream_port_are_separate_factors_on_the_same_pair():
    from eviweave.material_connection_search import restore_projection
    from eviweave.program_ranking import public_guidance
    from eviweave.result_use_paths import project_result_use_ports
    from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
    from eviweave.uniform_search import prepare_port_sources

    texts = ['const {run} = make(target()); const r=run(); show(wrap(r));',
             'observe(consume(wrap(other())));']
    programs = [{'id': str(i), 'path': 'probe.js', 'name': 'probe', 'text': text, 'parts': []} for i, text in enumerate(texts)]
    analyses = [program_profile(p) for p in programs]
    guidance = public_guidance('Support `target`.', '')
    projection = project_material_ports(programs, analyses, guidance,
                                        prepared=prepare_port_sources(programs, analyses, guidance))
    projection = restore_projection(json.loads(json.dumps(projection)))
    pairs = [{'a': 0, 'b': 1, 'common': ['wrap'], 'bytes': sum(len(t) for t in texts)}]
    old = rank_uniform_materials(programs, [0], pairs, projection, relation_unit='result_frame')
    context_only = project_result_use_ports(programs, analyses, projection, root_context=True, downstream_ports=False)
    context_choice = rank_uniform_materials(programs, [0], pairs, context_only['projection'], relation_unit='result_frame')
    assert all(c['b'] is None for c in old['choices'])
    assert all(c['b'] is None for c in context_choice['choices'])
    connected = project_result_use_ports(programs, analyses, projection, root_context=True, downstream_ports=True)
    selected = rank_uniform_materials(programs, [0], pairs, connected['projection'], relation_unit='result_frame')
    assert any(c['b'] == 1 for c in selected['choices'])
    host = connected['projection']['programs'][0]['wrap'][0]
    assert host['targets'] == ('target',)
    assert {b['root_port'] for b in host['target_bindings']['target']} == {'result'}
    assert host['target_bindings']['target'][0]['basis'] == 'typed_result_path'
    assert not projection['programs'][0]['wrap'][0]['targets']  # Input stays untouched.
    assert not connected['projection']['programs'][1]['wrap'][0]['targets']


def test_nested_public_operation_keeps_its_own_ports():
    from eviweave.program_ranking import public_guidance
    from eviweave.result_use_paths import project_result_use_ports
    from eviweave.uniform_material_selection import project_material_ports
    from eviweave.uniform_search import prepare_port_sources

    program, analysis, _ = inspect('show(target(target(1)));')
    guidance = public_guidance('Support `target`.', '')
    projection = project_material_ports([program], [analysis], guidance,
        prepared=prepare_port_sources([program], [analysis], guidance))
    changed = project_result_use_ports([program], [analysis], projection, root_context=True, downstream_ports=True)
    old = {row['profile']: row['target_bindings'] for row in projection['programs'][0]['target']}
    assert all(row['target_bindings'] == old[row['profile']]
               for row in changed['projection']['programs'][0]['target'])


def test_destructuring_and_iteration_writes_invalidate_the_old_binding():
    for write in ['[x]=[other()];', '({x}=other());', '({value:x}=other());',
                  'for(x of [other()]) {}', 'for(x in other()) {}']:
        _, _, result = inspect('let x=target(); ' + write + ' observe(x);')
        assert not edges(result, 'target', 'observe', 'arg0'), write
        assert any(x['reason'] == 'controlled_or_reassigned_definition' for x in result['unknown']), write


def test_captured_alias_precedes_later_writes_and_rhs_precedes_assignment():
    _, _, captured = inspect('let x=target(); const saved=x; [x]=[other()]; observe(saved);')
    assert edges(captured, 'target', 'observe', 'arg0')
    _, _, rhs = inspect('let x=target(); x=consume(x);')
    assert edges(rhs, 'target', 'consume', 'arg0')
    _, _, loop = inspect('let x=target(); for(let x of [other()]) {} observe(x);')
    assert edges(loop, 'target', 'observe', 'arg0')


def test_static_literal_selection_does_not_borrow_a_different_member():
    texts = [
        'const {b}={a:target(),b:other()}; observe(b);',
        'const data={a:target(),b:other()}; const {b}=data; observe(b);',
        'const data={a:target(),b:other()}; observe((/*c*/data).b);',
        'const [a,,b]=[target(),,other()]; observe(b);',
        'const data=[target(),,other()]; observe(data[2]);',
    ]
    for text in texts:
        _, _, result = inspect(text)
        assert not edges(result, 'target', 'observe', 'arg0'), text
        assert edges(result, 'other', 'observe', 'arg0'), text
    _, _, selected = inspect('const {b}={a:other(),"b":target()}; observe(b);')
    assert edges(selected, 'target', 'observe', 'arg0')


def test_aggregate_fields_and_array_holes_are_named_roles():
    contexts = []
    for literal, slot in [('{a:target()}', ('field','a')), ('{b:target()}', ('field','b')),
                          ('[target()]', ('index','0')), ('[,/*c*/target()]', ('index','1'))]:
        _, _, result = inspect('consume(' + literal + ');')
        source, = calls(result, 'target')
        edge, = [e for e in result['edges'] if e['producer'] == source]
        assert edge['slot'] == slot
        assert result['nodes'][edge['consumer']]['kind'] == 'aggregate'
        contexts.append(result['contexts'][source]['shape'])
    assert len(set(contexts)) == 4


def test_unsupported_aggregate_members_remain_explicit():
    for expression in ['({a:target(),...rest}).a', '({a:target(),a:other()}).a',
                       '[...rest,target()][0]']:
        _, _, result = inspect('observe(' + expression + ');')
        assert not edges(result, 'target', 'observe', 'arg0')
        assert any(x['reason'] in {'object_member_not_supported','duplicate_object_member',
                                  'array_spread_not_supported'} for x in result['unknown'])


def test_root_context_retains_external_receiver_and_aggregate_input_sources():
    prefix = 'import {target,left,right,consume} from "m"; '
    for pair in [('const r=left(); r.consume(target());', 'const r=right(); r.consume(target());'),
                 ('consume([target(),left()]);', 'consume([target(),right()]);')]:
        shapes = []
        for source in pair:
            _, _, result = inspect(prefix + source)
            root, = calls(result, 'm.target')
            shapes.append(result['contexts'][root]['shape'])
        assert shapes[0] != shapes[1]


def test_comments_do_not_hide_transparent_or_awaited_call_inputs():
    for expression in ['(target())','(/*c*/target())','await target()','await /*c*/target()']:
        _, _, result = inspect('consume(' + expression + ');')
        assert len(edges(result, 'target', 'consume', 'arg0')) == 1


def test_nested_aggregate_aliases_are_shared_without_leaf_path_expansion():
    sizes = []
    for depth in [10,40]:
        text = 'const x0=target();' + ''.join(f'const x{i}=[x{i-1},x{i-1}];' for i in range(1,depth+1)) + f'consume(x{depth});'
        _, _, result = inspect(text)
        aggregates = [n for n in result['nodes'] if n.get('kind') == 'aggregate']
        assert len(aggregates) == depth
        assert len(result['edges']) == 2 * depth + 1
        assert {e['slot'] for e in result['edges'] if result['nodes'][e['consumer']].get('kind') == 'aggregate'} == {('index','0'),('index','1')}
        sizes.append(len(json.dumps(result)))
    assert sizes[1] < 5 * sizes[0]


def test_noop_and_unsupported_projection_preserve_the_supplied_object():
    from eviweave.result_use_paths import project_result_use_ports
    projection = {'programs': [], 'lexical_targets': False}
    assert project_result_use_ports([], [], projection, root_context=False, downstream_ports=False) == {
        'projection': projection, 'receipts': []}
    program = {'id':'p','path':'test.go','text':'package p'}
    projection = {'programs':[{'target':[{'targets':['target'],'target_bindings':{}}]}], 'lexical_targets':False}
    result = project_result_use_ports([program],[{'occurrences':[]}],projection,root_context=True,downstream_ports=True)
    assert result['projection'] is projection
    assert result['receipts'][0]['unknown'] == [{'reason':'language_not_supported'}]


def test_explicit_literal_member_writes_invalidate_only_the_selected_old_value():
    for write in ['obj.a=other();', 'alias.a=other();', 'obj["a"]=other();',
                  'obj.a++;', 'delete obj.a;', '[obj.a]=[other()];',
                  '({value:obj.a}=other());', 'for(obj.a of [other()]) {}',
                  'obj[key]=other();']:
        for reference in ['obj.a', 'alias.a', '(obj as any).a']:
            program, _, result = inspect('const obj={a:target()}; const alias=obj; ' + write +
                                         ' observe(' + reference + ');')
            assert not reaches(result, 'target', 'observe'), (write, reference)
            written, = [u for u in result['unknown'] if u['reason'] == 'literal_member_written']
            assert written['write_ranges']
            assert all(program['text'][slice(*location)] in write for location in written['write_ranges'])


def test_nested_literal_alias_and_parent_replacement_do_not_reuse_old_fields():
    for write in ['obj.inner.a=other();', 'alias.a=other();', 'obj.inner={a:other()};']:
        _, _, result = inspect('const obj={inner:{a:target()}}; const alias=obj.inner; ' +
                               write + ' observe(obj.inner.a);')
        assert not reaches(result, 'target', 'observe'), write
        assert any(u['reason'] == 'literal_member_written' for u in result['unknown'])
    _, _, result = inspect('const obj=[target()]; obj[0]=other(); observe(obj[0]);')
    assert not reaches(result, 'target', 'observe')


def test_literal_field_reads_keep_capture_time_and_unwritten_siblings():
    for source in [
        'const obj={a:target()}; const saved=obj.a; obj.a=other(); observe(saved);',
        'const obj={a:target()}; const {a:saved}=obj; obj.a=other(); observe(saved);',
        'const obj={a:target()}; const saved=[obj.a]; obj.a=other(); observe(saved);',
        'const obj={a:target(),b:0}; obj.b=other(); observe(obj.a);',
        'const obj={inner:{a:target(),b:0}}; obj.inner.b=other(); observe(obj.inner.a);',
        'const obj={inner:{a:target()}}; const saved=obj.inner; obj.inner=other(); observe(saved.a);',
        'let obj={a:target()}; const saved=obj; obj=other(); observe(saved.a);',
        'const obj={a:target()}; obj.a=observe(obj.a);',
    ]:
        _, _, result = inspect(source)
        assert reaches(result, 'target', 'observe'), source


def test_mutated_whole_literal_views_do_not_reuse_a_prewrite_aggregate():
    for setup, write, value in [
        ('const obj={a:target()};', 'obj.a=other();', 'obj'),
        ('const obj={inner:{a:target()}};', 'obj.inner.a=other();', 'obj'),
        ('const inner={a:target()}; const obj={inner};', 'inner.a=other();', 'obj'),
    ]:
        _, _, result = inspect(setup + ' readBefore(' + value + '); ' + write + ' readAfter(' + value + ');')
        assert reaches(result, 'target', 'readBefore')
        assert not reaches(result, 'target', 'readAfter')
        assert any(u['reason'] == 'literal_member_written' for u in result['unknown'])
