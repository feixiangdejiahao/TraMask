"""Real Go parser/material ownership controls for returned value providers."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

from eviweave.anchors import _parser
from eviweave.program_search import analyze_programs, program_profile
from eviweave.returned_consumer_proposals import ReturnedConsumerProposals
from eviweave.returned_value_projection import ReturnedValueProjection
from eviweave.source_return_ports import recover_return_ports
from eviweave.source_return_shapes import SourceReturnShapes
from eviweave.material_behavior import MaterialBehaviorBridge
from eviweave.program_ranking import public_guidance
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources
from test_eviweave_source_return_ports import committed, program
from test_eviweave_returned_consumer_proposals import setup as report_setup, API as REPORT_API


API = '''package api
type Output struct { Enabled bool }
type Handlers map[string]func(string) string
func New(flag bool) *Output { return &Output{Enabled:flag} }
func Decorate(s string) string { return "[" + s + "]" }
func Wrap(f func(string) string, flag bool) func(string) string {
 return func(value string) string { if flag { return f(value) }; return value }
}
func Factory(flag bool) Handlers {
 unused := Handlers{"Unrelated":func(v string) string { return "unused" }}
 _ = unused
 return Handlers{"Render":Wrap(Decorate, flag)}
}
func FactoryAlias(flag bool) Handlers { return Factory(flag) }
func (o *Output) Handlers() Handlers { return Factory(o.Enabled) }
'''


def setup(tmp_path, body='handlers := o.Handlers(); Consume(handlers)', api=API):
    host = ('package host\nimport "example.org/demo/api"\n'
            'func Probe() { o := api.New(true); ' + body + ' }\n')
    sources, submitted = committed(tmp_path, {'api/api.go': api, 'probe_test.go': host})
    A = program(sources)
    root = _parser('.go').parse(host.encode()).root_node
    entry, = [n for n in root.named_children if n.type == 'function_declaration']
    A['body_range'] = [entry.start_byte, entry.end_byte]
    recovery = recover_return_ports([A], sources, submitted)
    programs = [A, *recovery['programs']]
    analyses, _, _ = analyze_programs(programs)
    model = ReturnedConsumerProposals(programs, analyses, recovery, sources)
    connection = next(c for c in recovery['connections'] if c['kind'] == 'returned_object_consumer_declaration'
                      and c['consumer']['declaration']['name'] == 'Handlers')
    B = next(p for p in programs if p['id'] == connection['B'])
    projection = ReturnedValueProjection(model.source_shapes, recovery, model._owned_source)
    return sources, programs, model, projection, B, connection['consumer']['declaration']


def test_owned_map_factory_callable_and_capture_have_one_source_scope_context(tmp_path):
    sources, programs, model, projection, B, declaration = setup(tmp_path)
    ref = projection.project(B, declaration, 0)
    assert ref is not None
    result = projection.projections[ref]
    content = repr(result['shape'])
    assert '"Render"' in content and '"Unrelated"' not in content
    assert 'callable_value' in content and 'source_callable_target' in content
    assert 'source_capture' in content and 'invocation_not_established' in content
    assert 'receiver_reference' in content
    assert result['certainty'] == 'owned_source_values_not_execution_or_difference'
    for sid, refs in result['references'].items():
        owned = model._owned_source(B, sid)
        assert all(set(values) <= owned[kind] for kind, values in refs.items())
    seed, = [s for s in model.recovery['seeds'] if s['callee']['name'] == 'Handlers']
    bindings = projection.consumer_inputs(programs[0], seed['A_call'], 0,
                                          model._owned_source(programs[0], programs[0]['source']))
    assert len(bindings['consumers']) == 1
    assert bindings['consumers'][0]['input_slot'] == 'positional:0'


def test_reassigned_and_unrelated_actual_inputs_do_not_bind_provider_result(tmp_path):
    for name, body in [('reassigned', 'handlers := o.Handlers(); handlers = nil; Consume(handlers)'),
                       ('unrelated', 'handlers := o.Handlers(); other := 1; Consume(other); _ = handlers')]:
        _, programs, model, projection, B, declaration = setup(tmp_path / name, body)
        assert projection.project(B, declaration, 0) is not None
        seed, = [s for s in model.recovery['seeds'] if s['callee']['name'] == 'Handlers']
        binding = projection.consumer_inputs(programs[0], seed['A_call'], 0,
                                            model._owned_source(programs[0], programs[0]['source']))
        assert binding['consumers'] == []


def test_partial_B_retains_unknown_instead_of_reading_helper_body(tmp_path):
    _, _, model, projection, B, declaration = setup(tmp_path)
    partial = deepcopy(B)
    partial['id'] = 'partial'
    partial['ranges'] = [declaration['range']]
    partial['parts'] = []
    raw = model.bridge.sources[partial['source']]['text'].encode()
    partial['text'] = b'\n'.join(raw[a:b] for a, b in partial['ranges']).decode()
    assert projection.project(partial, declaration, 0) is None
    assert any(r['B'] == 'partial' and r['reason'] == 'provider_fact_not_supplied_by_B'
               for r in projection.unresolved)


def test_same_key_changed_callable_body_differs_and_unrelated_body_does_not(tmp_path):
    shapes = []
    changed = API.replace('return f(value)', 'return "constant"')
    unrelated = API.replace('return "unused"', 'return "not returned"')
    for name, api in [('base', API), ('changed', changed), ('unrelated', unrelated)]:
        _, _, _, projection, B, declaration = setup(tmp_path, api=api)
        ref = projection.project(B, declaration, 0)
        assert ref is not None
        shapes.append(projection.projections[ref]['shape'])
    assert shapes[0] != shapes[1]
    assert shapes[0] == shapes[2]


def test_transparent_factory_alias_adds_no_content_or_metadata_credit(tmp_path):
    shapes = []
    for source in [API, API.replace('return Factory(o.Enabled)', 'return FactoryAlias(o.Enabled)')]:
        _, _, _, projection, B, declaration = setup(tmp_path, api=source)
        ref = projection.project(B, declaration, 0)
        assert ref is not None
        shapes.append(projection.projections[ref]['shape'])
        renamed = deepcopy(B)
        renamed['id'] = 'different-material-receipt'
        ref = projection.project(renamed, declaration, 0)
        assert projection.projections[ref]['shape'] == shapes[-1]
    assert shapes[0] == shapes[1]


def test_grouped_provider_formals_bind_the_second_actual_value(tmp_path):
    api = API.replace('return Handlers{"Render":Wrap(Decorate, flag)}',
                      'return FactoryPair(false, flag)')
    api += '\nfunc FactoryPair(unused, flag bool) Handlers { return Handlers{"Render":Wrap(Decorate, flag)} }\n'
    values = []
    for source in [api, api.replace('unused, flag bool', 'unused bool, flag bool'),
                   api.replace('FactoryPair(false, flag)', 'FactoryPair(flag, false)')]:
        _, _, model, projection, B, declaration = setup(tmp_path, api=source)
        ref = projection.project(B, declaration, 0)
        assert ref is not None
        result = projection.projections[ref]
        values.append(result['shape'])
        scope, = [s for s in model.bridge.source_graph('api/api.go').scopes if s['name'] == 'FactoryPair']
        parameter = f'api/api.go:parameter:{scope["id"]}:flag'
        assert parameter in result['references']['api/api.go']['definition_refs']
    assert values[0] == values[1]
    assert values[0] != values[2]


def test_provider_formals_and_lambda_shadowing_are_alpha_normalized_in_their_own_scope(tmp_path):
    shapes = []
    renamed = API.replace('flag', 'enabled').replace('Wrap(f func', 'Wrap(apply func')
    renamed = renamed.replace('f(value)', 'apply(o)').replace('func(value string)', 'func(o string)')
    renamed = renamed.replace('return value }', 'return o }')
    for api in [API, renamed]:
        _, _, _, projection, B, declaration = setup(tmp_path, api=api)
        ref = projection.project(B, declaration, 0)
        assert ref is not None
        shapes.append(projection.projections[ref]['shape'])
    assert shapes[0] == shapes[1]


def test_method_value_reference_does_not_borrow_its_unowned_method_body(tmp_path):
    api = API.replace('func Factory(flag bool) Handlers {',
        'type Style struct { Prefix string }\n'
        'func (s Style) Decorate(v string) string { return s.Prefix + v }\n'
        'func Factory(flag bool) Handlers { style := Style{Prefix:"["}')
    api = api.replace('Wrap(Decorate, flag)', 'Wrap(style.Decorate, flag)')
    shapes = []
    for source in [api, api.replace('s.Prefix + v', 'v + s.Prefix')]:
        _, _, model, projection, B, declaration = setup(tmp_path, api=source)
        assert not any(d['owner'] == 'Style' and d['name'] == 'Decorate'
                       for d in B['closure']['declaration_receipts'])
        ref = projection.project(B, declaration, 0)
        assert ref is not None
        result = projection.projections[ref]
        shapes.append(result['shape'])
        method = next(s for s in model.bridge.source_graph('api/api.go').scopes
                      if s['name'] == 'Decorate' and s['ast'].type == 'method_declaration')
        assert method['id'] not in result['references']['api/api.go']['scope_refs']
    assert shapes[0] == shapes[1]


def test_uninitialized_capture_keeps_type_and_ignores_unrelated_local_or_formatting(tmp_path):
    base = API.replace('package api', 'package api\nimport "fmt"')
    base = base.replace('return func(value string)', 'var extra string\n return func(value string)')
    base = base.replace('return value }', 'return fmt.Sprint(extra) }')
    unrelated = base.replace('var extra string', 'unused := 7; _ = unused\n var extra string')
    formatted = base.replace('var extra string', 'var   extra /* source comment */ string')
    changed = base.replace('var extra string', 'var extra int')
    renamed = base.replace('extra', 'suffix')
    values = []
    for source in [base, unrelated, formatted, changed, renamed]:
        _, _, _, projection, B, declaration = setup(tmp_path, api=source)
        ref = projection.project(B, declaration, 0)
        assert ref is not None
        values.append(projection.projections[ref]['shape'])
    assert values[0] == values[1] == values[2] == values[4]
    assert values[0] != values[3]


def test_generic_callee_keeps_bound_nominal_and_static_types_and_unbound_syntax(tmp_path):
    api = REPORT_API + '''
func HelperA[T any](x int,y int) int { return x+y }
func HelperB[T any](x int,y int) int { return x-y }
func (r *Report) GenericA() int { return HelperA[int](r.Value,1) }
func (r *Report) GenericB() int { return HelperB[int](r.Value,1) }
func (r *Report) GenericType() int { return HelperA[int32](r.Value,1) }
'''
    sources, _, programs, _, _, model, _ = report_setup(tmp_path,
        'package host\nimport "example.org/demo/api"\nfunc Probe(){ _ = api.New(7) }\n',
        extra={'api/api.go': api})
    templates = {t['declaration']['name']: t for t in model.templates}
    assert templates['GenericA']['shape'] != templates['GenericB']['shape']
    assert templates['GenericA']['shape'] != templates['GenericType']['shape']
    for name in ['GenericA', 'GenericB', 'GenericType']:
        assert 'callee_nominal_binding_not_established' not in templates[name]['unresolved_syntax']
        assert 'static_type_arguments' in repr(templates[name]['shape'])
        assert "('source_interface', None)" not in repr(templates[name]['shape'])
        unbound = SourceReturnShapes(MaterialBehaviorBridge(sources)).receiver(templates[name]['declaration'], 0)
        assert 'callee_nominal_binding_not_established' in unbound['unresolved_syntax']
        assert 'source_callee_syntax' in repr(unbound['shape'])
    connection = deepcopy(next(c for c in model.recovery['connections']
                               if c['consumer']['declaration']['name'] == 'GenericA'))
    original = next(p for p in programs if p['id'] == connection['B'])
    partial = deepcopy(original)
    partial['id'] = 'generic-callee-body-not-supplied'
    partial['ranges'] = [connection['consumer']['declaration']['range']]
    partial['parts'] = []
    raw = sources[partial['source']]['text'].encode()
    partial['text'] = b'\n'.join(raw[a:b] for a, b in partial['ranges']).decode()
    connection['B'] = partial['id']
    recovery = {**model.recovery, 'connections': [connection], 'programs': [partial]}
    narrow = ReturnedConsumerProposals([programs[0], partial], [{}, {}], recovery, sources)
    template, = [t for t in narrow.templates if t['declaration']['name'] == 'GenericA']
    assert template['shape'] == templates['GenericA']['shape']
    assert narrow.proposals


def test_generic_type_argument_comments_preserve_ports_profiles_and_shapes(tmp_path):
    variants = [('int', 'int, string'),
                ('/* leading */ int /* trailing */', '/* first */ int, /* second */ string /* end */'),
                ('// leading\nint', 'int, // second\nstring'),
                ('\n    int', '\n int,\n string')]
    results = []
    for number, (single, pair) in enumerate(variants):
        api = REPORT_API + '''
func Single[T any](v int) int { return v }
func GenericPair[T, U any](x int, y int) int { return x+y }
func (r *Report) GenericSingle() int { return Single[''' + single + '''](r.Value) }
func (r *Report) GenericMulti() int { return GenericPair[''' + pair + '''](r.Value,1) }
'''
        sources, _, _, _, _, model, _ = report_setup(tmp_path / str(number),
            'package host\nimport "example.org/demo/api"\nfunc Probe(){ _ = api.New(7) }\n',
            extra={'api/api.go': api})
        h = program_profile(program(sources, source='api/api.go'), call_sites=model.recovery['call_sites'])
        profiles = {name: profiles for name, profiles in h['operations'].items()
                    if name.endswith(('.Single', '.GenericPair'))}
        facts = model.bridge.shared_source('api/api.go')['behavior']
        calls = {call['name']: call for call in facts['operations']
                 if call['kind'] == 'call' and call['name'] in {'Single', 'GenericPair'}}
        ports = {name: [(p['kind'], p['text']) for p in call['type_arguments']]
                 for name, call in calls.items()}
        assert all(call['receiver'] is None for call in calls.values())
        assert all(not any(read['text'] in {'int', 'string'} for port in [*call['arguments'], call['callee']]
                           for read in port.get('reads', ())) for call in calls.values())
        assert all(expression['slot'] not in {'receiver', 'callable'}
                   for occurrence in h['occurrences'] if occurrence['api'] in profiles
                   for expression in occurrence['input_expressions'])
        assert ports == {'Single': [('static_type_argument', 'int')],
                         'GenericPair': [('static_type_argument', 'int'), ('static_type_argument', 'string')]}
        shapes = {t['declaration']['name']: t['shape'] for t in model.templates
                  if t['declaration']['name'] in {'GenericSingle', 'GenericMulti'}}
        assert len(shapes) == 2
        results.append((profiles, ports, shapes))
    assert all(result == results[0] for result in results)


def test_local_and_formal_callee_alpha_renaming_does_not_change_shape(tmp_path):
    api = REPORT_API + '''
func (r *Report) FormalA(f func(int) int) int { return f(r.Value) }
func (r *Report) FormalB(g func(int) int) int { return g(r.Value) }
func (r *Report) LocalA() int { f := func(v int) int { return v }; return f(r.Value) }
func (r *Report) LocalB() int { g := func(v int) int { return v }; return g(r.Value) }
func (r *Report) IndexA(f []func(int) int, i int) int { return f[i](r.Value) }
func (r *Report) IndexB(g []func(int) int, j int) int { return g[j](r.Value) }
'''
    *_, model, _ = report_setup(tmp_path,
        'package host\nimport "example.org/demo/api"\nfunc Probe(){ _ = api.New(7) }\n',
        extra={'api/api.go': api})
    shapes = {t['declaration']['name']: t['shape'] for t in model.templates}
    assert shapes['FormalA'] == shapes['FormalB']
    assert shapes['LocalA'] == shapes['LocalB']
    assert shapes['IndexA'] == shapes['IndexB']


def test_provider_replaces_content_in_same_after_frame_and_current_targets(tmp_path):
    _, programs, model, _, B, _ = setup(tmp_path)
    guidance = public_guidance('Support `Handlers`.', '')
    prepared = prepare_port_sources(programs, model.analyses, guidance)
    view = project_material_ports(programs, model.analyses, guidance, prepared=prepared)
    pairs = [{'a': 0, 'b': i, 'common': [], 'bytes': 1000} for i in range(1, len(programs))]
    original = model._provider_use
    model._provider_use = lambda *args: None
    before = model.frame_offers(pairs, view)
    model._provider_use = original
    after = model.frame_offers(pairs, view)
    assert set(before['pair_frames']) == set(after['pair_frames'])
    assert any(row['receipt']['returned_provider'] is not None
               for rows in after['pair_frames'].values() for row in rows)
    for index, rows in after['pair_frames'].items():
        assert len(rows) == len(before['pair_frames'][index])
        assert [row['targets'] for row in rows] == [row['targets'] for row in before['pair_frames'][index]]
    removed = deepcopy(view)
    for rows in removed['programs'][0].values():
        for row in rows:
            row['targets'] = ()
    assert not model.frame_offers(pairs, removed)['pair_frames']


def test_other_output_receiver_is_not_bound_to_this_producer_frame(tmp_path):
    _, programs, model, _, B, _ = setup(tmp_path,
        'other := api.New(false); handlers := other.Handlers(); Consume(handlers); _ = o')
    proposal = next(p for p in model.proposals if p['B'] == B['id'])
    connection = model.recovery['connections'][proposal['connection_ref']]
    # The first New result is o; the actual method's receiver is other.
    assert model._provider_use(0, programs.index(B), proposal, connection['producer']) is None


def test_missing_return_call_target_and_multiple_result_binding_stay_unknown(tmp_path):
    api = API.replace('return Factory(o.Enabled)', 'return foreign.Factory(o.Enabled)')
    _, _, _, projection, B, declaration = setup(tmp_path / 'foreign', api=api)
    assert projection.project(B, declaration, 0) is None
    assert any(r['reason'] == 'provider_call_target_not_source_bound' for r in projection.unresolved)
    api = API + '\nfunc (o *Output) Pair() (Handlers, Handlers) { return Factory(false), Factory(o.Enabled) }\n'
    _, programs, model, projection, _, _ = setup(tmp_path / 'pair',
        '_, handlers := o.Pair(); Consume(handlers)', api=api)
    seed, = [s for s in model.recovery['seeds'] if s['callee']['name'] == 'Pair' and s['output'] == 1]
    binding = projection.consumer_inputs(programs[0], seed['A_call'], 1,
                                        model._owned_source(programs[0], programs[0]['source']))
    assert not binding['consumers'] and binding['reason'] == 'provider_result_slot_definition_unresolved'


def test_local_canonical_order_is_stable_across_process_hash_seeds_and_renames(tmp_path):
    code = '''
import json,sys
from pathlib import Path
sys.path.insert(0, 'tests')
from test_eviweave_returned_consumer_proposals import setup, API
path=Path(sys.argv[1])
left,right=('a','b') if sys.argv[2]=='base' else ('z','a')
api=API+'\\nfunc (r *Report) Together() int { '+left+','+right+' := r.Value,r.Other; return '+left+' + '+right+' }\\n'
*_,model,_=setup(path,'package host\\nimport "example.org/demo/api"\\nfunc Probe(){ _ = api.New(7) }\\n',extra={'api/api.go':api})
print(json.dumps(next(t['shape'] for t in model.templates if t['declaration']['name']=='Together')))
'''
    root = Path(__file__).resolve().parents[1]
    code_root = Path(sys.modules[SourceReturnShapes.__module__].__file__).resolve().parents[1]
    outputs = []
    for seed in ['1', '7', '99']:
        for rename in ['base', 'renamed']:
            env = {**os.environ, 'PYTHONHASHSEED': seed, 'PYTHONPATH': str(code_root)}
            completed = subprocess.run([sys.executable, '-c', code, str(tmp_path), rename],
                                       cwd=root, env=env, check=True, text=True, capture_output=True)
            outputs.append(json.loads(completed.stdout))
    assert all(output == outputs[0] for output in outputs)
