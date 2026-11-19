import hashlib
import json

import pytest

from eviweave.input_contexts import extract_input_contexts, make_input_context_grafts
from eviweave.program_search import program_profile


def material(text, *, path='/app/probe.tsx', operations=('consume',), source_text=None, ranges=None):
    source_text = text if source_text is None else source_text
    source_id = hashlib.sha256((path + source_text).encode()).hexdigest()
    source = {'text': source_text, 'sha256': hashlib.sha256(source_text.encode()).hexdigest()}
    program = {'id': hashlib.sha256((path + text).encode()).hexdigest(), 'path': path,
               'name': 'probe', 'source': source_id, 'text': text,
               'ranges': [[0, len(text.encode())]] if ranges is None else ranges}
    occurrences = [row for row in program_profile(program)['occurrences'] if row['api'] in operations]
    return program, occurrences, {source_id: source}


def extract(text, **options):
    return extract_input_contexts(*material(text, **options))


def root(sidecar, number=0):
    return sidecar['nodes'][sidecar['inputs'][number]['root']]


def graft(host, donor):
    return make_input_context_grafts(host, donor, {'pair_index': 17, 'a': host['program'], 'b': donor['program']})


def reasons(sidecar):
    return {row['reason'] for row in sidecar['unresolved']}


def test_parent_hole_keeps_host_subtree_parent_attributes_and_other_children():
    host = extract("import {Unit, Mark} from './widgets.js'; const r = consume("
                   "<Unit quota={11}><Mark>A</Mark><Mark>B</Mark></Unit>); observe(r);")
    donor = extract("import {Unit, Pane, Mark} from './widgets.js'; other("
                    "<Pane axis='stack' quota={20}><Unit quota={5}><Mark>old</Mark></Unit>"
                    "<Mark>end</Mark></Pane>);", operations=('other',))
    proposal, = graft(host, donor)
    parent = donor['nodes'][proposal['after_input_graph']['parent']]
    assert [field['name'] for field in parent['attributes']] == ['axis', 'quota']
    assert proposal['canonical'][3] == (('jsx', root(host)['key']),
                                         ('jsx', donor['nodes'][parent['children'][1]['node']]['key']))
    assert root(host)['attributes'][0]['value'] == ('number', '11')
    assert len(root(host)['children']) == 2
    assert proposal['preserved_observer_receipts'] == host['inputs'][0]['operation']['observations']
    assert proposal['host_operation']['api'] != proposal['donor_operation']['api']
    assert proposal['edit']['replacement'] == root(host)['source']


def test_tree_identity_distinguishes_attribute_owner_and_child_order():
    first = extract("consume(<section quota={2}><article quota={3}/><aside/></section>);")
    swapped = extract("consume(<section quota={3}><article quota={2}/><aside/></section>);")
    reordered = extract("consume(<section quota={2}><aside/><article quota={3}/></section>);")
    assert len({root(row)['key'] for row in (first, swapped, reordered)}) == 3
    assert first['contexts'][0]['child_slot'] == 0
    assert first['contexts'][1]['child_slot'] == 1


def test_object_shorthand_keeps_the_property_key_as_well_as_closed_value():
    x = extract('const x=1; consume(<article data={{x}}/>);')
    y = extract('const y=1; consume(<article data={{y}}/>);')
    assert root(x)['key'] != root(y)['key']
    alias = extract('const a=1; consume(<article data={{field:a}}/>);')
    renamed = extract('const b=1; consume(<article data={{field:b}}/>);')
    assert root(alias)['key'] == root(renamed)['key']
    shorthand = extract('const __proto__=null; consume(<article data={{__proto__}}/>);')
    setter = extract('consume(<article data={{__proto__:null}}/>);')
    assert root(shorthand)['key'] != root(setter)['key']


def test_nominal_imports_ignore_alias_but_keep_module_identity_and_shadowing():
    host = extract("import {Unit as Item} from './widgets.js'; consume(<Item/>);")
    alias = extract("import * as UI from './widgets.js'; consume(<UI.Unit/>);")
    assert root(host)['key'] == root(alias)['key']
    donor = extract("import {Unit as Piece} from './widgets.js'; consume(<article><Piece/></article>);")
    other = extract("import {Unit} from './different.js'; consume(<article><Unit/></article>);")
    shadow = extract("import {Unit} from './widgets.js'; function f(Unit) { consume(<Unit/>); }")
    assert len(graft(host, donor)) == 1
    assert graft(host, other) == []
    assert root(shadow)['key'] is None
    assert 'constructor_without_import_or_intrinsic_identity' in reasons(shadow)


def test_concrete_occurrences_remain_separate_even_when_profiles_merge():
    text = "consume(<section quota={1}><article/></section>); consume(<section quota={2}><article/></section>);"
    program, occurrences, sources = material(text)
    assert occurrences[0]['profile'] == occurrences[1]['profile']
    sidecar = extract_input_contexts(program, occurrences, sources)
    assert len(sidecar['inputs']) == len(sidecar['contexts']) == 2
    for index, context in enumerate(sidecar['contexts']):
        occurrence = sidecar['inputs'][context['input']]['operation']
        parent = sidecar['nodes'][context['parent']]
        assert occurrence['range'] == occurrences[index]['range']
        assert parent['attributes'][0]['value'] == ('number', str(index + 1))
        start, end = occurrence['range']
        assert start < parent['source']['range'][0] < parent['source']['range'][1] < end


def test_one_operation_table_rows_have_distinct_instances_and_parent_holes():
    donor = extract("import {Unit} from './widgets.js'; const rows = ["
                    "['first', <section quota={7}><Unit/><aside>one</aside></section>, 7],"
                    "['second', <section quota={9}><Unit/><aside>two</aside></section>, 9]];"
                    "const cases = rows; for (const [name, node, count] of cases) { consume(node, count); }")
    host = extract("import {Unit} from './widgets.js'; consume(<Unit quota={3}/>);")
    assert len(donor['inputs']) == 2
    assert {row['instance']['row_index'] for row in donor['inputs']} == {0, 1}
    assert {row['instance']['pattern_slot'] for row in donor['inputs']} == {1}
    assert len({tuple(row['operation']['range']) for row in donor['inputs']}) == 1
    proposals = graft(host, donor)
    assert len(proposals) == 2
    assert len({row['after_key'] for row in proposals}) == 2
    for proposal in proposals:
        context = donor['contexts'][proposal['donor_context']]
        instance = donor['inputs'][context['input']]['instance']
        parent = donor['nodes'][context['parent']]
        assert instance['row']['range'][0] < parent['source']['range'][0]
        assert parent['source']['range'][1] < instance['row']['range'][1]
        assert len(instance['definitions']) == 2


@pytest.mark.parametrize('tail,reason', [
    ('{} consume(node);', 'iteration_use_outside_loop_body'),
    ('{const later=()=>consume(node);}', 'iteration_use_crosses_callable_or_class'),
    ('{function later(){consume(node);}}', 'iteration_use_crosses_callable_or_class'),
    ('{class Later { value=consume(node); }}', 'iteration_use_crosses_callable_or_class'),
])
def test_finite_rows_require_current_loop_body_without_deferred_callable(tail, reason):
    sidecar = extract('for(var node of [<article quota={1}/>,<article quota={2}/>])' + tail)
    assert sidecar['inputs'] == []
    assert reason in reasons(sidecar)
    current = extract('for(const node of [<article quota={1}/>,<article quota={2}/>]) consume(node);')
    assert len(current['inputs']) == 2


def test_reused_var_iteration_binding_does_not_borrow_last_loop_rows():
    sidecar = extract('for(var node of [<article quota={1}/>]){consume(node);}'
                      'for(var node of [<article quota={2}/>]){consume(node);}')
    assert sidecar['inputs'] == []
    assert 'non_unique_iteration_binding' in reasons(sidecar)


@pytest.mark.parametrize('mutation', [
    '[rows[0]]=[<article quota={2}/>];',
    '({x:rows[0]}={x:<article quota={2}/>});',
    'delete rows[0];',
    'rows[0].mutate();',
    'for(rows[0] of others) {}',
])
def test_pattern_and_indirect_write_targets_make_original_table_unknown(mutation):
    sidecar = extract('const rows=[<article quota={1}/>];' + mutation +
                      'for(const node of rows){consume(node);}')
    assert sidecar['inputs'] == []
    assert 'written_or_method_used_input_binding' in reasons(sidecar)


def test_pattern_default_and_computed_key_reads_are_not_assignment_targets():
    sidecar = extract('const rows=[<article quota={1}/>]; let item;'
                      '({[rows.length]: item=rows}={});'
                      'for(const node of rows){consume(node);}')
    assert len(sidecar['inputs']) == 1


def test_complete_local_and_grafted_tree_share_key_and_json_roundtrip():
    host = extract("import {Unit as U} from './widgets.js'; consume(<U quota={3}/>);", path='/app/a.tsx')
    donor = extract("import {Unit as V} from './widgets.js'; consume(<article><V/><aside>end</aside></article>);",
                    path='/app/b.tsx')
    local = extract("import {Unit as W} from './widgets.js'; consume(<article><W quota={3}/><aside>end</aside></article>);",
                    path='/app/c.tsx')
    duplicate = extract("\n\nimport {Unit as Renamed} from './widgets.js'; consume(<article><Renamed quota={99}/><aside>end</aside></article>);",
                        path='/app/other.tsx')
    proposal, = graft(host, donor)
    same, = graft(host, duplicate)
    assert proposal['after_key'] == same['after_key'] == root(local)['key']
    restored, = graft(json.loads(json.dumps(host)), json.loads(json.dumps(donor)))
    assert restored['after_key'] == proposal['after_key']
    assert same['edit']['hole'] != proposal['edit']['hole']


def test_closed_free_constants_keep_namespaced_source_bindings():
    host = extract("const value=3; consume(<article quota={value}/>);", path='/app/a.tsx')
    donor = extract("const value=7; consume(<section quota={value}><article/></section>);", path='/app/b.tsx')
    local = extract("consume(<section quota={7}><article quota={3}/></section>);")
    proposal, = graft(host, donor)
    bindings = [row for row in proposal['binding_environment'] if row['source_binding']['kind'] == 'constant']
    assert len(bindings) == 2
    assert {row['source_binding']['name'] for row in bindings} == {'value'}
    assert len({row['binding'] for row in bindings}) == 2
    assert {row['program'] for row in bindings} == {host['program'], donor['program']}
    assert proposal['after_key'] == root(local)['key']


def test_shared_reference_constants_are_unknown_instead_of_value_equal_trees():
    shared = extract('const object={v:1}; consume(<article a={object} b={object}/>);')
    separate = extract('const x={v:1}; const y={v:1}; consume(<article a={x} b={y}/>);')
    literals = extract('consume(<article a={{v:1}} b={{v:1}}/>);')
    assert root(shared)['key'] is root(separate)['key'] is None
    assert root(literals)['key'] is not None
    assert 'nonprimitive_constant_binding' in reasons(shared)
    binding, = shared['bindings'].values()
    assert binding['name'] == 'object' and binding['value']['range'] == [13, 18]
    for value in ('[1, 2]', '<aside/>'):
        sidecar = extract(f'const object={value}; consume(<article a={{object}} b={{object}}/>);')
        assert root(sidecar)['key'] is None
    alias = extract('const x=-3; const y=x; consume(<article quota={y}/>);')
    literal = extract('consume(<article quota={-3}/>);')
    assert root(alias)['key'] == root(literal)['key']


def test_unknown_child_may_be_removed_but_unknown_retained_sibling_may_not():
    host = extract('consume(<article/>);')
    replaced = extract('consume(<section><article quota={missing}/><aside>known</aside></section>);')
    retained = extract('consume(<section><article/><aside>{missing}</aside></section>);')
    assert root(replaced)['key'] is None
    assert len(graft(host, replaced)) == 1
    assert graft(host, retained) == []
    assert 'non_unique_or_missing_input_definition' in reasons(retained)


@pytest.mark.parametrize('body,reason', [
    ('consume(<article {...options}/>);', 'spread_attribute'),
    ('const node=makeNode(); consume(node);', 'input_root_not_jsx:call_expression'),
    ('const opts={quota:1}; opts.quota=2; consume(<article data={opts}/>);', 'written_or_method_used_input_binding'),
    ('const opts={quota:1}; const alias=opts; alias.reset(); consume(<article data={opts}/>);', 'written_or_method_used_input_binding'),
    ('let node=<article/>; consume(node);', 'input_definition_not_const'),
    ('const rows=makeRows(); for(const node of rows) consume(node);', 'iteration_source_not_literal_array'),
])
def test_unclosed_dynamic_or_mutated_sources_are_explicit(body, reason):
    # Unrelated actual JSX avoids the cheap no-JSX census exit.
    sidecar = extract('const unused=<aside/>;' + body)
    assert reason in reasons(sidecar)
    assert not any(row['key'] is not None for row in sidecar['inputs'])


def test_source_catalog_does_not_supply_missing_values_and_type_imports_are_not_values():
    program, occurrences, sources = material('consume(<article quota={third}/>);')
    sources['third-material'] = {'text': 'const third=3;', 'sha256': 'irrelevant'}
    sidecar = extract_input_contexts(program, occurrences, sources)
    assert root(sidecar)['key'] is None
    assert 'non_unique_or_missing_input_definition' in reasons(sidecar)
    for code in ("import type {Unit} from './widgets.js'; consume(<Unit/>);",
                 "import {type Unit} from './widgets.js'; consume(<Unit/>);"):
        assert root(extract(code))['key'] is None


def test_source_receipts_map_utf8_and_discontiguous_owned_material_ranges():
    prefix = '// 原始\n'.encode()
    first = "import {Unit} from './widgets.js';".encode()
    gap = '\n// omitted\n'.encode()
    last = 'consume(<Unit label="中文"/>);'.encode()
    source = prefix + first + gap + last
    ranges = [[len(prefix), len(prefix) + len(first)], [len(prefix + first + gap), len(source)]]
    text = (first + b'\n' + last).decode()
    sidecar = extract(text, source_text=source.decode(), ranges=ranges)
    receipt = root(sidecar)['source']
    start, end = receipt['range']
    assert source[slice(*receipt['source_ranges'][0])] == text.encode()[start:end]
    binding, = sidecar['bindings'].values()
    assert binding['source']['source_ranges'] == [ranges[0]]


def test_unsupported_parse_and_material_alignment_remain_recorded():
    assert 'unsupported_host_language' in reasons(extract('consume(<article/>);', path='/app/a.py'))
    program, occurrences, sources = material('consume(<article/>);')
    program['text'] = 'consume(<aside/>);'
    with pytest.raises(ValueError, match='program_material_source_mismatch'):
        extract_input_contexts(program, occurrences, sources)
    program, _, sources = material('consume(<article>);')
    assert 'program_parse_error' in reasons(extract_input_contexts(program, [], sources))
