import hashlib
import json

import pytest

from eviweave.bound_region_grafts import build_bound_region_grafts, embedded_connections
from eviweave.material_connection_search import restore_projection
from eviweave.program_ranking import public_guidance
from eviweave.program_relations import embedded_syntax
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources


def go(expression, *, carrier='Eval', slot=0):
    arguments = '`' + expression + '`'
    if slot:
        arguments = '"mode", ' + arguments
    return f'package p\nfunc check(){{ p := {carrier}({arguments}); Show(p) }}'


def material(texts, *, issue='Support `emit` and `kind`.', common=('Eval', 'Show'), path='probe.go'):
    programs = [{'id': hashlib.sha256(text.encode()).hexdigest(), 'text': text, 'path': path, 'name': 'check', 'parts': []}
                for text in texts]
    analyses = [program_profile(p) for p in programs]
    guidance = public_guidance(issue, '')
    projection = project_material_ports(programs, analyses, guidance,
        prepared=prepare_port_sources(programs, analyses, guidance))
    projection = restore_projection(json.loads(json.dumps(projection)))
    pairs = [{'a': 0, 'b': i, 'common': list(common),
              'bytes': len(programs[0]['text'].encode()) + len(programs[i]['text'].encode())}
             for i in range(1, len(programs))]
    result = build_bound_region_grafts(programs, analyses, projection, pairs)
    return programs, analyses, projection, pairs, result


HOST = 'try { emit("x") } catch e { kind(e) }'


def test_internal_value_graft_retains_one_physical_public_root_and_whole_observation_frame():
    programs, _, projection, pairs, result = material([go(HOST), go('format(5)')])
    row, = result['pair_relations'][0]
    assert row['target'] == 'embedded:emit'
    assert row['port'] == 'frame'
    assert any(u['reason'] == 'public_root_deleted_by_consumer_graft' for u in result['unknown'])
    link, = row['receipt']['plans']
    host = result['receipts']['host_seams'][link['host_seam']]
    graph = result['receipts']['after_graphs'][link['after_graph']]
    assert host['carrier']['api'] == 'Eval'
    assert host['retained_observations']
    assert graph['after_literal'] == HOST.replace('kind(e)', 'format(e)')
    assert 'kind' not in repr(dict(graph['ports'])['arg0'])
    assert dict(graph['ports'])['result'] == dict(projection['programs'][0]['Eval'][0]['ports'])['result']
    assert len(result['receipts']['after_graphs']) == 1  # Show's carrier copy adds no root.
    selected = rank_uniform_materials(programs, [0], pairs, projection,
        pair_relations=result['pair_relations'], relation_unit='result_frame', budget=1)
    assert len(selected['choices']) == 1


def test_source_variants_share_one_context_graph_and_do_not_enter_atom_identity():
    donor = 'package p\nfunc f(){ a:=Eval(`format(5)`); b:=Eval(`format(5.5)`); c:=Eval(`format("5.5")`); Show(a,b,c) }'
    programs, _, _, _, result = material([go(HOST), donor])
    row, = result['pair_relations'][0]
    context, = result['receipts']['donor_contexts']
    assert len(context['proofs']) == 3
    assert len(row['receipt']['plans']) == 1
    assert len(result['receipts']['after_graphs']) == 1
    assert all(program['id'] not in repr(row['atom']) for program in programs)
    assert row['atom'][0] == 'bound_region_after'


def test_actual_carrier_api_slot_and_pair_domain_are_not_guessed():
    _, _, _, _, good = material([go(HOST, carrier='CheckText', slot=1), go('format(5)', carrier='CheckText', slot=1)],
                                common=('CheckText',))
    assert good['pair_relations']
    seam, = good['receipts']['host_seams']
    assert seam['carrier']['slot'] == 'arg1'
    for donor, common in [(go('format(5)', carrier='Other'), ('CheckText',)),
                          (go('format(5)', carrier='CheckText'), ('CheckText',)),
                          (go('format(5)', carrier='CheckText', slot=1), ())]:
        _, _, _, _, result = material([go(HOST, carrier='CheckText', slot=1), donor], common=common)
        assert not result['pair_relations']


def test_deleted_or_unrelated_public_targets_cannot_lend_credit():
    _, _, _, _, deleted = material([go(HOST), go('format(5)')], issue='Support `kind`.')
    assert not deleted['pair_relations']
    _, _, _, _, unrelated = material([go('unrelated(); ' + HOST), go('format(5)')], issue='Support `unrelated`.')
    assert not unrelated['pair_relations']


def test_no_change_and_no_host_observation_are_not_new_complete_plans():
    _, _, _, _, same = material([go(HOST), go('kind(123)')])
    assert not same['pair_relations']
    _, _, _, _, unobserved = material(['package p\nfunc f(){ Eval(`' + HOST + '`) }', go('format(5)')])
    assert not unobserved['pair_relations']
    assert any(u['reason'] == 'host_observation_boundary_missing' for u in unobserved['unknown'])


def test_bound_catch_value_shadowing_and_reassignment_stop_the_old_connection():
    for body in ['let e=other(); kind(e)', 'e=other(); kind(e)', 'e+=1; kind(e)',
                 'func(){ kind(e) }']:
        _, _, _, _, result = material([go('try { emit("x") } catch e { ' + body + ' }'), go('format(5)')])
        assert not result['pair_relations'], body
        assert result['unknown'], body


def test_new_callee_must_not_bind_to_a_host_local_or_the_catch_value():
    for source, callee in [('let format=custom; ' + HOST, 'format'), (HOST, 'e')]:
        _, _, _, _, result = material([go(source), go(callee + '(5)')])
        assert not result['pair_relations']
        assert any(u['reason'] == 'donor_external_name_shadowed_at_host_cut' for u in result['unknown'])


def test_uninvoked_or_locally_bound_donor_callee_is_not_an_immediate_context():
    for source in ['func(){ format(5) }', 'let format=custom; format(5)',
                   'format := func(x){return x}; format(5)']:
        _, _, _, _, result = material([go(HOST), go(source)])
        assert not result['pair_relations'], source
        assert any(u['reason'] == 'donor_has_no_immediate_unary_context' for u in result['unknown'])


def table(read, *, rows='{`format(5)`, `wrong(9)`}', before=''):
    return ('package p\nfunc f(){ cases:=[]struct{ payload string; expected string }{' + rows + '}; '
            'for _, row:=range cases { ' + before + ' p:=Eval(row.' + read + '); Show(p) } }')


def test_struct_table_uses_the_actual_selected_field_not_the_other_row_values():
    for field, wanted in [('payload', 'format'), ('expected', 'wrong')]:
        _, _, _, _, result = material([go(HOST), table(field)])
        context, = result['receipts']['donor_contexts']
        assert context['callee'] == wanted
        proof, = context['proofs']
        binding, = proof['binding_path']
        assert binding['field'] == field
    _, _, _, _, keyed = material([go(HOST), table('payload', rows='{expected:`wrong(9)`, payload:`format(5)`}')])
    assert keyed['receipts']['donor_contexts'][0]['callee'] == 'format'


def test_table_row_reassignment_and_mutation_are_explicit_unknowns():
    for write in ['row=other();', 'row.payload="not code";']:
        _, _, _, _, result = material([go(HOST), table('payload', before=write)])
        assert not result['pair_relations']
        assert any(u['reason'] == 'table_row_changed_before_read' for u in result['unknown'])


def test_latest_unconditional_host_literal_assignment_is_used():
    donor = 'package p\nfunc f(){ code:=`wrong(1)`; code=`format(5)`; p:=Eval(code); Show(p) }'
    _, _, _, _, result = material([go(HOST), donor])
    context, = result['receipts']['donor_contexts']
    assert context['callee'] == 'format'
    conditional = donor.replace('code=`format(5)`;', 'if flag { code=`format(5)` };')
    _, _, _, _, result = material([go(HOST), conditional])
    assert not result['pair_relations']
    assert any(u['reason'] == 'ambiguous_input_binding' for u in result['unknown'])


def test_same_named_shadowed_host_binding_does_not_borrow_the_outer_literal():
    donor = 'package p\nfunc f(){ code:=`format(5)`; { code:=`wrong(1)`; p:=Eval(code); Show(p) }; _=code }'
    _, _, _, _, result = material([go(HOST), donor])
    assert {c['callee'] for c in result['receipts']['donor_contexts']} == {'wrong'}


def test_explicit_environment_providers_are_not_assumed_to_be_builtins():
    donor = 'package p\nfunc f(){ env:=map[string]any{"format": custom}; p:=Eval(`format(5)`, env); Show(p) }'
    _, _, _, _, result = material([go(HOST), donor])
    assert not result['pair_relations']
    assert any(u['reason'] == 'donor_callee_has_explicit_environment_provider' for u in result['unknown'])
    host = 'package p\nfunc f(){ env:=map[string]any{"format": custom}; p:=Eval(`' + HOST + '`, env); Show(p) }'
    _, _, _, _, result = material([host, go('format(5)')])
    assert not result['pair_relations']
    assert any(u['reason'] == 'host_callee_has_explicit_environment_provider' for u in result['unknown'])


def test_unicode_and_escape_coordinates_roundtrip_to_actual_source_bytes():
    host = go('try { emit("雪") } catch e { kind(e) }')
    # Go interpreted spelling forces a non-identity escape mapping too.
    literal = 'try { emit("雪") } catch e { kind(e) }'
    host = host.replace('`' + literal + '`', json.dumps(literal, ensure_ascii=False))
    programs, _, _, _, result = material([host, go('format("é")')])
    row, = result['pair_relations'][0]
    link, = row['receipt']['plans']
    seam = result['receipts']['host_seams'][link['host_seam']]
    decoded = result['receipts']['literals'][seam['literal']]
    assert decoded['decoded_text'].encode()[slice(*seam['seam']['value_range'])] == b'e'
    for mapping in decoded['offset_map']:
        original = programs[0]['text'].encode()[slice(*mapping['source'])]
        if mapping['kind'] == 'identity':
            assert original == decoded['decoded_text'].encode()[slice(*mapping['decoded'])]
    assert any(mapping['kind'] == 'escape' for mapping in decoded['offset_map'])
    tokens = embedded_syntax(literal)['tokens']
    assert all(literal.encode()[start:end].decode() == word for word, _, start, end in tokens)


def test_alpha_and_irrelevant_donor_helper_do_not_change_after_identity():
    _, _, _, _, original = material([go(HOST), go('format(5)')])
    _, _, _, _, renamed = material([go(HOST.replace('catch e', 'catch captured').replace('kind(e)', 'kind(captured)')),
                                    go('func(){ unrelated(9) }; format(5)')])
    assert {r['atom'] for r in original['pair_relations'][0]} == {r['atom'] for r in renamed['pair_relations'][0]}


def test_shared_receipt_graphs_survive_json_without_pairwise_text_copies():
    _, _, _, _, result = material([go(HOST), go('format(5)'), go('format(99)')])
    assert len(result['receipts']['after_graphs']) == 1
    assert len(result['receipts']['donor_contexts']) == 2
    assert result['pair_relations'][0][0]['atom'] == result['pair_relations'][1][0]['atom']
    loaded = json.loads(json.dumps(result))
    for rows in loaded['pair_relations'].values():
        for row in rows:
            assert 'after_literal' not in repr(row['receipt'])
            for link in row['receipt']['plans']:
                assert loaded['receipts']['host_seams'][link['host_seam']]['surviving_root']['target'] == row['target']
                assert loaded['receipts']['after_graphs'][link['after_graph']]['digest'] == row['atom'][1]


def test_python_host_uses_same_source_contract_and_unsupported_hosts_stay_explicit():
    _, _, _, _, python = material(['x = Eval(\'' + HOST + '\')\nprint(x)', 'x=Eval("format(5)")\nprint(x)'], path='probe.py')
    assert python['pair_relations']
    programs, analyses, projection, pairs, _ = material([go(HOST), go('format(5)')])
    programs[0] = {**programs[0], 'path': 'probe.rs'}
    unsupported = build_bound_region_grafts(programs, analyses, projection, pairs)
    assert not unsupported['pair_relations']
    assert any(u['reason'] == 'host_language_not_supported' for u in unsupported['unknown'])


def test_malformed_embedded_delimiters_are_data_not_parser_success():
    parsed = embedded_connections('try { emit("雪") } catch e { kind(e)')
    assert parsed['issues']
    assert not parsed['handlers']


def test_nested_host_write_cannot_supply_an_outer_carrier_input():
    for invocation in ['_=change', 'change()']:
        donor = ('package p\nfunc f(){ code:=`42`; change:=func(){code=`format(3)`}; '
                 + invocation + '; out:=Eval(code); Show(out) }')
        _, _, _, _, result = material([go(HOST), donor])
        assert not result['pair_relations']
        assert any(u['reason'] == 'cross_activation_input_write_not_ordered' for u in result['unknown'])


def test_source_value_captured_before_a_later_host_write_is_preserved():
    for later in ['code=`42`', 'change:=func(){code=`42`}; _=change']:
        host = ('package p\nfunc f(){ code:=`' + HOST + '`; saved:=code; '
                + later + '; out:=Eval(saved); Show(out) }')
        _, _, _, _, result = material([host, go('format(3)')])
        assert result['summary']['relation_cells'] == 1
    # A read inside a callable cannot use file order to precede this write.
    donor = ('package p\nfunc f(){ code:=`format(3)`; call:=func(){out:=Eval(code); Show(out)}; '
             'code=`42`; call() }')
    _, _, _, _, result = material([go(HOST), donor])
    assert not result['pair_relations']
    assert any(u['reason'] == 'cross_activation_input_write_not_ordered' for u in result['unknown'])


@pytest.mark.parametrize('statement', [
    'code += "tail()"\nout=Eval(code)\nprint(out)',
    'for code in ["42"]:\n out=Eval(code)\n print(out)',
    'code,other="42",0\nout=Eval(code)\nprint(out)',
    '(code,other)=("42",0)\nout=Eval(code)\nprint(out)',
    'with acquire() as code:\n out=Eval(code)\n print(out)',
    'import other as code\nout=Eval(code)\nprint(out)',
    'from other import value as code\nout=Eval(code)\nprint(out)',
])
def test_known_python_write_targets_cannot_reuse_a_previous_literal(statement):
    host = 'out=Eval(\'' + HOST + '\')\nprint(out)'
    donor = 'code="format(3)"\n' + statement
    _, _, _, _, result = material([host, donor], path='probe.py')
    assert not result['pair_relations']
    assert any(u['reason'] in {'input_write_value_not_modeled', 'ambiguous_input_binding'}
               for u in result['unknown'])


def test_python_named_expression_reads_the_new_value_and_never_the_lhs_old_value():
    host = 'out=Eval(\'' + HOST + '\')\nprint(out)'
    for before, after, count in [('format(3)', '42', 0), ('42', 'format(3)', 1)]:
        donor = 'code="' + before + '"\nout=Eval(code := "' + after + '")\nprint(out)'
        _, _, _, _, result = material([host, donor], path='probe.py')
        assert result['summary']['relation_cells'] == count


def test_augmented_host_input_and_other_scoped_writes_do_not_share_a_version():
    host = 'code=\'' + HOST + '\'\ncode += "tail()"\nout=Eval(code)\nprint(out)'
    _, _, _, _, result = material([host, 'out=Eval("format(3)")\nprint(out)'], path='probe.py')
    assert not result['pair_relations']
    donor = ('package p\nfunc f(){ code:=`format(3)`; change:=func(){code:=`42`; code+=`tail`; _=code}; '
             '_=change; out:=Eval(code); Show(out) }')
    _, _, _, _, result = material([go(HOST), donor])
    assert result['summary']['relation_cells'] == 1


@pytest.mark.parametrize('write', ['e*=2', 'e/=2', 'e%=2', 'e**=2', 'e<<=2', 'e&^=2',
                                   'e+=-1', 'e++', '++e'])
def test_embedded_catch_writes_use_complete_assignment_operators(write):
    _, _, _, _, result = material([go('try { emit(1) } catch e { ' + write + '; kind(e) }'), go('format(3)')])
    assert not result['pair_relations']
    assert result['unknown']


def test_unrelated_inner_binding_write_does_not_invalidate_the_catch_value():
    for prefix in ['{ let e=2; e*=2 }; ', 'box.e=2; ', 'e == 2; ', 'e != 2; ']:
        _, _, _, _, result = material([go('try { emit(1) } catch e { ' + prefix + 'kind(e) }'), go('format(3)')])
        assert result['summary']['relation_cells'] == 1


def test_catch_binders_own_donor_callee_and_host_shadowing_identity():
    _, _, _, _, donor = material([go(HOST), go('try { fail() } catch format { format(3) }')])
    assert not donor['pair_relations']
    assert any(u['reason'] == 'donor_has_no_immediate_unary_context' for u in donor['unknown'])
    host = 'try { fail() } catch format { ' + HOST + ' }'
    _, _, _, _, result = material([go(host), go('format(3)')])
    assert not result['pair_relations']
    assert any(u['reason'] == 'donor_external_name_shadowed_at_host_cut' for u in result['unknown'])
    # A same-spelled declaration in another completed catch is not in scope.
    host = 'try { fail() } catch format { format(3) }; ' + HOST
    _, _, _, _, result = material([go(host), go('format(3)')])
    assert result['summary']['relation_cells'] == 1


@pytest.mark.parametrize('prefix,suffix', [
    ('let emit=local; ', ''),
    ('func emit(x){x}; ', ''),
    ('try { fail() } catch emit { ', ' }'),
])
def test_local_name_cannot_supply_surviving_public_external_root_credit(prefix, suffix):
    _, _, _, _, result = material([go(prefix + HOST + suffix), go('format(3)')], issue='Support `emit`.')
    assert not result['pair_relations']
    assert any(u['reason'] == 'embedded_public_root_binding_not_external_immediate' for u in result['unknown'])


def test_arrow_bodies_are_explicitly_outside_the_immediate_consumer_grammar():
    for host, donor in [('try { emit(1) } catch e { (() => kind(e)) }', 'format(3)'),
                        (HOST, '() => format(3)')]:
        _, _, _, _, result = material([go(host), go(donor)])
        assert not result['pair_relations']
        assert any(u['reason'] == 'arrow_function_scope_not_modeled' for u in result['unknown'])


@pytest.mark.parametrize('expression', ['format("x)', "format('x)", '/* format(3)'])
def test_unterminated_lexical_constructs_cannot_be_used_as_donor_code(expression):
    _, _, _, _, result = material([go(HOST), go(expression)])
    assert not result['pair_relations']
    assert any(u['reason'].startswith('unterminated_') for u in result['unknown'])


def test_complete_strings_and_comments_keep_their_quoted_contents_opaque():
    for expression in ['format("/* not a comment")', 'format("single \' quote")',
                       'format("escaped \\\" quote")', '/* " incomplete-looking quote */ format(3)']:
        parsed = embedded_connections(expression)
        assert not parsed['issues']
        _, _, _, _, result = material([go(HOST), go(expression)])
        assert result['summary']['relation_cells'] == 1


@pytest.mark.parametrize('expression', ['code+suffix', 'code if flag else other', 'transform(code)'])
def test_a_literal_inside_an_expression_is_not_a_complete_host_input(expression):
    host = 'code=\'' + HOST + '\'\nout=Eval(' + expression + ')\nprint(out)'
    _, _, _, _, result = material([host, 'out=Eval("format(3)")\nprint(out)'], path='probe.py')
    assert not result['pair_relations']
    assert any(u['reason'] == 'whole_input_expression_not_supported' for u in result['unknown'])


def test_a_donor_transform_cannot_lend_its_argument_as_the_carrier_program():
    host = 'out=Eval(\'' + HOST + '\')\nprint(out)'
    donor = 'out=Eval(transform("format(3)"))\nprint(out)'
    _, _, _, _, result = material([host, donor], path='probe.py')
    assert not result['pair_relations']
    assert any(u['reason'] == 'whole_input_expression_not_supported' for u in result['unknown'])


@pytest.mark.parametrize('write', ['cases[0].payload=`42`;', 'alias:=cases; alias[0].payload=`42`;'])
def test_table_multilevel_member_writes_invalidate_the_original_input_source(write):
    donor = ('package p\nfunc f(){ cases:=[]struct{payload,expected string}{{`format(3)`,`42`}}; '
             + write + ' for _,row:=range cases {out:=Eval(row.payload); Show(out)} }')
    _, _, _, _, result = material([go(HOST), donor])
    assert not result['pair_relations']
    assert any(u['reason'] in {'input_binding_member_written', 'mutable_literal_source_written'}
               for u in result['unknown'])


@pytest.mark.parametrize('body', [
    'env:=map[string]any{}; alias:=env; env["format"]=custom; out:=Eval(`format(3)`,alias); Show(out)',
    'env:=map[string]any{}; alias:=env; alias["format"]=custom; out:=Eval(`format(3)`,env); Show(out)',
    'env:=map[string]any{}; alias:=env; alias["format"]=custom; out:=Eval(`format(3)`,alias); Show(out)',
])
def test_mutable_map_aliases_do_not_freeze_environment_fields_at_alias_creation(body):
    _, _, _, _, result = material([go(HOST), 'package p\nfunc f(){ ' + body + ' }'])
    assert not result['pair_relations']
    assert any(u['reason'] in {'input_binding_member_written', 'mutable_literal_source_written'}
               for u in result['unknown'])


def test_python_map_alias_member_writes_also_invalidate_the_environment():
    host = 'out=Eval(\'' + HOST + '\')\nprint(out)'
    donor = 'env={}\nalias=env\nenv["format"]=custom\nout=Eval("format(3)",alias)\nprint(out)'
    _, _, _, _, result = material([host, donor], path='probe.py')
    assert not result['pair_relations']
    assert any(u['reason'] == 'mutable_literal_source_written' for u in result['unknown'])


def test_container_reads_before_write_and_other_origins_remain_separate():
    for body in [
        'env:=map[string]any{}; alias:=env; out:=Eval(`format(3)`,alias); Show(out); env["format"]=custom',
        'env:=map[string]any{}; alias:=env; env=map[string]any{}; env["format"]=custom; out:=Eval(`format(3)`,alias); Show(out)',
        'other:=map[string]any{}; other["a"]=1; other["b"]=2; env:=map[string]any{}; out:=Eval(`format(3)`,env); Show(out)',
    ]:
        _, _, _, _, result = material([go(HOST), 'package p\nfunc f(){ ' + body + ' }'])
        assert result['summary']['relation_cells'] == 1, body
    # A field read captures the immutable string before a later table write.
    donor = ('package p\nfunc f(){ cases:=[]struct{payload string}{{`format(3)`}}; '
             'for _,row:=range cases {saved:=row.payload; cases[0].payload=`42`; out:=Eval(saved); Show(out)} }')
    _, _, _, _, result = material([go(HOST), donor])
    assert result['summary']['relation_cells'] == 1
