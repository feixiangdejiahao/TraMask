"""Concrete returned observers, real source binding and unchanged frame units."""
import hashlib
from copy import deepcopy

import pytest
from test_eviweave_source_return_ports import committed, program

from eviweave.anchors import _parser
from eviweave.behavior_paths import Uses
from eviweave.operation_contexts import operation_sites
from eviweave.program_ranking import public_guidance
from eviweave.program_search import analyze_programs, search_program_pairs
from eviweave.returned_consumer_proposals import ReturnedConsumerProposals
from eviweave.rust_footprints import source_footprints
from eviweave.source_parameter_relations import source_parameter_model
from eviweave.source_return_ports import recover_return_ports
from eviweave.uniform_material_selection import (
    project_material_ports,
    rank_uniform_materials,
)
from eviweave.uniform_search import prepare_port_sources
from eviweave.validation_use import candidate_rows

API = '''package api
type Report struct { Value int; Other int }
func New(n int) *Report { return &Report{Value:n} }
func (r *Report) Read() int { return r.Value }
func (q *Report) ReadAlias() int { return q.Value }
func (r *Report) ReadOther() int { return r.Other }
func (r *Report) Constant() int { return 1 }
func (r *Report) Ignored() int { _ = r; return 1 }
func (r *Report) Reassigned(t int) int { r = &Report{}; return r.Value + t }
func (r *Report) Pair() (int, int) { x := r.Value; return 1, x }
func (r *Report) ViaRead() int { return r.Read() }
func (r *Report) ViaOther() int { return r.ReadOther() }
type Detail struct { Value int }
func (r *Report) Detail() *Detail { return &Detail{Value:r.Value} }
func (d *Detail) Read() int { return d.Value }
func (d *Detail) Mutate(n int) *Detail { d.Value = n; return d }
func (r *Report) Callback() any { if r.Value != 0 { return func(r int) int { return r + 1 } }; return nil }
func (r *Report) CallbackAlias() any { if r.Value != 0 { return func(q int) int { return q + 1 } }; return nil }
'''
PAYLOAD = 'package main\nimport "example.org/demo/api"\nfunc main() { _ = api.New(7) }\n'


def setup(tmp_path, host, *, extra=None, public='New', parts=()):
    sources, submitted = committed(tmp_path, {'api/api.go': API, 'probe_test.go': host,
                                             **({} if extra is None else extra)})
    p = program(sources)
    ast = _parser('.go').parse(host.encode()).root_node
    entry, = [node for node in ast.named_children if node.type == 'function_declaration'
               and node.child_by_field_name('name').text == b'Probe']
    p['body_range'] = [entry.start_byte, entry.end_byte]
    p['parts'] = [{'source': sid, 'ranges': [[0, len(sources[sid]['text'].encode())]]} for sid in parts]
    recovery = recover_return_ports([p], sources, submitted)
    programs = [p, *recovery['programs']]
    analyses, rows, _ = analyze_programs(programs)
    guidance = public_guidance('Support `' + public + '`.', '')
    prepared = prepare_port_sources(programs, analyses, guidance, relation_rows=rows)
    projection = project_material_ports(programs, analyses, guidance, prepared=prepared)
    model = ReturnedConsumerProposals(programs, analyses, recovery, sources)
    indices = {p['id']: i for i, p in enumerate(programs)}
    pairs = [{'a': 0, 'b': indices[b], 'common': [], 'bytes': 1000}
             for b in dict.fromkeys(c['B'] for c in recovery['connections'])]
    return sources, submitted, programs, analyses, projection, model, pairs


def test_native_shared_shapes_preserve_fields_calls_slots_and_reject_unrelated_receiver_reads(tmp_path):
    result = setup(tmp_path, 'package host\nimport "example.org/demo/api"\n'
                   'func Probe() { report := api.New(7); if report.Value != 7 { panic("bad") } }\n')
    _, _, programs, _, projection, model, pairs = result
    shapes = {t['declaration']['name']: t['shape'] for t in model.templates}
    assert shapes['Read'] == shapes['ReadAlias']
    assert shapes['Read'] != shapes['ReadOther']
    assert shapes['ViaRead'] != shapes['ViaOther']
    assert shapes['Callback'] == shapes['CallbackAlias']
    assert all('nested_callable_body_not_projected' in t['unresolved_syntax'] for t in model.templates
               if t['declaration']['name'] in {'Callback', 'CallbackAlias'})
    assert not ({'Constant', 'Ignored', 'Reassigned'} & shapes.keys())
    assert 'Mutate' not in shapes
    assert {t['output_slot'] for t in model.templates if t['declaration']['name'] == 'Pair'} == {1}
    offers = model.frame_offers(pairs, projection)
    assert offers['pair_frames']
    assert all(frame['api'].endswith('.New') and frame['targets'] == (frame['api'],)
               for frames in offers['pair_frames'].values() for frame in frames)
    for proposal in model.proposals:
        B = next(p for p in programs if p['id'] == proposal['B'])
        assert all(model._supplied(B, model.templates[t]['declaration']) for t in proposal['template_refs'])
    before = rank_uniform_materials(programs, [0], pairs, projection, budget=20)
    after = rank_uniform_materials(programs, [0], pairs, projection,
                                   pair_frames=offers['pair_frames'], budget=20)
    assert after['summary']['relation_cells'] > before['summary']['relation_cells']
    assert not any(atom[0] in {'source_definition', 'source_caller'} for atom in after['atom_table'])
    # Current-view target survival, rather than a stored original target.
    removed = deepcopy(projection)
    for rows in removed['programs'][0].values():
        for row in rows:
            row['targets'] = ()
    assert not model.frame_offers(pairs, removed)['pair_frames']


@pytest.mark.parametrize('location', ['local', 'global', 'global_after', 'helper'])
def test_embedded_carrier_uses_entry_or_supplied_helper_path_not_literal_definition_scope(tmp_path, location):
    if location == 'local':
        host = 'package host\nfunc Probe() { code := `' + PAYLOAD + '`; Run(code, 11) }\n'
    elif location == 'global':
        host = 'package host\nconst code = `' + PAYLOAD + '`\nfunc Probe() { Run(code, 11) }\n'
    elif location == 'global_after':
        host = 'package host\nfunc Probe() { Run(code, 11) }\nconst code = `' + PAYLOAD + '`\n'
    else:
        host = 'package host\nfunc helper() { Run(`' + PAYLOAD + '`, 11) }\nfunc Probe() { helper() }\n'
    _, _, programs, analyses, projection, model, pairs = setup(tmp_path, host)
    offers = model.frame_offers(pairs, projection)
    assert offers['pair_frames']
    for frames in offers['pair_frames'].values():
        for frame in frames:
            assert frame['api'] == 'Run' and frame['targets'] == ('embedded:New',)
            before = dict(next(row for row in projection['programs'][0]['Run']
                               if row['profile'] == frame['profile'])['ports'])
            after = dict(frame['ports'])
            assert after.get('result') == before.get('result')
            assert after['arg0'] != before['arg0']
            proof = frame['receipt']['source_binding']
            assert proof['source_producer_binding']['declaration']['name'] == 'New'
            assert proof['carrier_paths'] and all('basis' in step or 'helper_binding_ref' in step
                                                 for path in proof['carrier_paths'] for step in path)
    ranked = rank_uniform_materials(programs, [0], pairs, projection,
                                    relation_unit='context_pair', record_contexts=True,
                                    pair_frames=offers['pair_frames'], budget=1)
    assert ranked['summary']['candidate_AB'] > 0
    prior = candidate_rows(programs, ranked['choices'], ranked['evidence'])
    assert prior[0]['source_frames']
    workspace = {'uses': [dict(programs[0], label='U1')], 'indices': [0], 'neighbors': []}
    index = Uses(workspace, programs, [operation_sites(a) for a in analyses], prior, '', {})
    # The embedded New call does not consume a return of the host Run call.
    assert not index.dependencies


def test_return_projection_keeps_external_conditions_and_ignores_unrelated_locals(tmp_path):
    api = API + '''
const LimitA = 1
const LimitAlias = 1
const LimitB = 2
func (r *Report) AboveA() bool { return r.Value > LimitA }
func (r *Report) AboveAlias() bool { return r.Value > LimitAlias }
func (r *Report) AboveB() bool { return r.Value > LimitB }
func (r *Report) LocalA() int { x := r.Value; return x }
func (r *Report) LocalB() int { unused := 999; _ = unused; renamed := r.Value; return renamed }
type TagA int
type TagB string
func (r *Report) MakeA() any { return struct { X TagA; Y int }{Y:r.Value} }
func (r *Report) MakeB() any { return struct { X TagB; Y int }{Y:r.Value} }
'''
    *_, model, _ = setup(tmp_path,
        'package host\nimport "example.org/demo/api"\n'
        'func Probe() { report := api.New(7); if report.Value != 7 { panic("bad") } }\n',
        extra={'api/api.go': api})
    shapes = {t['declaration']['name']: t['shape'] for t in model.templates}
    assert shapes['AboveA'] == shapes['AboveAlias']
    assert shapes['AboveA'] != shapes['AboveB']
    assert shapes['LocalA'] == shapes['LocalB']
    assert shapes['MakeA'] != shapes['MakeB']
    assert all(t['dependency_statement_refs'] and t['dependency_definition_refs']
               for t in model.templates if t['declaration']['name'].startswith('Above'))


def test_native_joined_operation_does_not_borrow_another_occurrences_source_binding(tmp_path):
    host = ('package host\nimport "example.org/demo/api"\n'
            'func Probe() { _ = api.New(/* removed */7) }\n'
            'func helper() { _ = api.New(7) }\n')
    sources, submitted, original, *_ = setup(tmp_path, host)
    p = deepcopy(original[0])
    left, right = host.index('/*'), host.index('*/') + 2
    p['ranges'] = [[0, left], [right, len(host.encode())]]
    p['text'] = '\n'.join(host[a:b] for a, b in p['ranges'])
    recovery = recover_return_ports([p], sources, submitted)
    programs = [p, *recovery['programs']]
    analyses, rows, _ = analyze_programs(programs)
    guidance = public_guidance('Support `New`.', '')
    projection = project_material_ports(programs, analyses, guidance,
        prepared=prepare_port_sources(programs, analyses, guidance, relation_rows=rows))
    model = ReturnedConsumerProposals(programs, analyses, recovery, sources)
    pairs = [{'a': 0, 'b': i, 'common': [], 'bytes': 1000} for i in range(1, len(programs))]
    offers = model.frame_offers(pairs, projection)
    assert model.proposals and not offers['pair_frames']
    assert any('native_profile_contains_joined_source_mapping' in row['details']
               for row in offers['unrooted'])


def test_same_named_external_declarations_retain_changed_source_conditions(tmp_path):
    api = API + '''
const Limit = 1
var GlobalLimit = 1
type Base int
type Tag Base
type Link struct { Next *Link }
func (r *Report) Above() bool { return r.Value > Limit }
func (r *Report) AboveGlobal() bool { return r.Value > GlobalLimit }
func (r *Report) Tagged() any { return struct { X Tag; Y int }{Y:r.Value} }
func (r *Report) LocalTagged() any { type Tag string; return struct { X Tag; Y int }{Y:r.Value} }
func (r *Report) Linked() any { return struct { X Link; Y int }{Y:r.Value} }
'''
    host = ('package host\nimport "example.org/demo/api"\n'
            'func Probe() { report := api.New(7); if report.Value != 7 { panic("bad") } }\n')
    shapes = []
    changed = api.replace('Limit = 1', 'Limit = 2').replace('Base int', 'Base string')
    formatted = changed.replace('var GlobalLimit = 2', 'var   GlobalLimit /* space */ =   2')
    formatted = formatted.replace('Next *Link', 'Next   /* space */ * Link')
    for source in [api, changed, formatted]:
        *_, model, _ = setup(tmp_path, host, extra={'api/api.go': source})
        shapes.append({t['declaration']['name']: t['shape'] for t in model.templates})
    assert shapes[0]['Read'] == shapes[1]['Read']
    assert shapes[0]['Above'] != shapes[1]['Above']
    assert shapes[0]['AboveGlobal'] != shapes[1]['AboveGlobal']
    assert shapes[0]['Tagged'] != shapes[1]['Tagged']
    assert shapes[0]['LocalTagged'] == shapes[1]['LocalTagged']
    assert shapes[1] == shapes[2]


def test_qualified_type_is_not_bound_to_a_same_spelled_local_declaration(tmp_path):
    api = API.replace('package api', 'package api\nimport "example.org/demo/other"') + '''
type Tag int
func (r *Report) Qualified() any { return struct { X other.Tag; Y int }{Y:r.Value} }
'''
    shapes = []
    for source in [api, api.replace('type Tag int', 'type Tag string')]:
        *_, model, _ = setup(tmp_path,
            'package host\nimport "example.org/demo/api"\nfunc Probe() { _ = api.New(7) }\n',
            extra={'api/api.go': source, 'other/types.go': 'package other\ntype Tag int\n'})
        template = next(t for t in model.templates if t['declaration']['name'] == 'Qualified')
        assert 'qualified_type_not_source_bound' in template['unresolved_syntax']
        assert any(model.templates[t]['declaration']['name'] == 'Qualified'
                   for proposal in model.proposals for t in proposal['template_refs'])
        shapes.append(template['shape'])
    assert shapes[0] == shapes[1]


@pytest.mark.parametrize('foreign', ['foreign.New(8)', 'foreign.New[int](8)'])
def test_same_leaf_foreign_unbound_call_and_multiple_entry_consumers_remain_unrooted(tmp_path, foreign):
    payload = PAYLOAD.replace('_ = api.New(7)', '_ = api.New(7); _ = ' + foreign)
    host = 'package host\nfunc Probe() { Run(`' + payload + '`) }\n'
    *_, projection, model, pairs = setup(tmp_path, host)
    assert model.proposals and not model.frame_offers(pairs, projection)['pair_frames']


def test_multiple_static_entry_owners_do_not_create_multiple_after_frame_credit(tmp_path):
    host = 'package host\nfunc Probe() { code := `' + PAYLOAD + '`; First(code); Second(code) }\n'
    *_, projection, model, pairs = setup(tmp_path, host)
    assert model.proposals
    offers = model.frame_offers(pairs, projection)
    assert offers['pair_frames'] == {}
    assert all(row['reason'] == 'host_or_target_not_unique' for row in offers['unrooted'])


def test_external_fixture_literal_keeps_source_proposal_when_primary_h_root_is_not_represented(tmp_path):
    fixture = 'package host\nconst code = `' + PAYLOAD + '`\n'
    *_, projection, model, pairs = setup(tmp_path,
        'package host\nfunc Probe() { Run(code, 11) }\n',
        extra={'fixture_test.go': fixture}, parts=('fixture_test.go',))
    assert model.proposals
    offers = model.frame_offers(pairs, projection)
    assert offers['pair_frames'] == {} and offers['unrooted']
    exported = model.export()
    frame, = exported['material_views'][0]['derived_input_frames']
    assert frame['origin_piece_refs'] == [1] and frame['output_bindings']
    assert exported['material_refs'][0]['parts'][0]['source'] == 'fixture_test.go'


def test_atom_pair_empty_edit_or_metadata_receipt_has_zero_new_credit(tmp_path):
    _, _, programs, _, projection, model, pairs = setup(tmp_path,
        'package host\nimport "example.org/demo/api"\nfunc Probe() { _ = api.New(7) }\n')
    frames = model.frame_offers(pairs, projection)['pair_frames']
    for rows in frames.values():
        for row in rows:
            row['ports'] = next(host['ports'] for host in projection['programs'][0][row['api']]
                                if host['profile'] == row['profile'])
            row['receipt']['metadata_only'] = {'connection_id': 'new', 'method_count': 999, 'path': '/different'}
    before = rank_uniform_materials(programs, [0], pairs, projection, budget=10)
    after = rank_uniform_materials(programs, [0], pairs, projection, pair_frames=frames, budget=10)
    assert before['choices'] == after['choices']
    assert before['summary']['relation_cells'] == after['summary']['relation_cells']
    assert before['summary']['objective'] == after['summary']['objective']
    assert before['summary']['targets'] == after['summary']['targets']


def test_atom_pair_keeps_absent_result_port_boundary_while_context_pair_can_compare_after_view(tmp_path):
    _, _, programs, _, projection, model, pairs = setup(tmp_path,
        'package host\nimport "example.org/demo/api"\nfunc Probe() { _ = api.New(7) }\n')
    frames = model.frame_offers(pairs, projection)['pair_frames']
    assert frames
    base = rank_uniform_materials(programs, [0], pairs, projection, budget=10)
    atoms = rank_uniform_materials(programs, [0], pairs, projection, pair_frames=frames, budget=10)
    assert base['summary']['relation_cells'] == atoms['summary']['relation_cells']
    contexts = rank_uniform_materials(programs, [0], pairs, projection, pair_frames=frames,
                                      relation_unit='context_pair', budget=10)
    assert contexts['summary']['candidate_AB'] > 0


def test_public_search_does_not_put_returned_b_in_global_peer_postings(tmp_path, monkeypatch):
    import eviweave.uniform_search as uniform

    host = 'package host\nimport "example.org/demo/api"\nfunc Probe() { _ = api.New(7) }\n'
    sources, submitted, programs, *_ = setup(tmp_path, host)
    other_text = 'package host\nfunc Other() { Read() }\n'
    # This material has no bound New call; its Read spelling overlaps a real
    # source observer's internal API but is not a returned-object connection.
    sources['other_test.go'] = {'path': str(tmp_path / 'other_test.go'), 'text': other_text,
                                'sha256': hashlib.sha256(other_text.encode()).hexdigest()}
    other = program(sources, 'other_test.go', 'other')
    captured = {}
    original = uniform.rank_uniform_materials

    def record(actual, agents, pairs, projection, **kwargs):
        captured['programs'], captured['pairs'] = actual, deepcopy(pairs)
        return original(actual, agents, pairs, projection, **kwargs)

    monkeypatch.setattr(uniform, 'rank_uniform_materials', record)
    issue = 'Support `New`.'
    result = search_program_pairs([programs[0], other], [], selection='uniform_relations', budget=10,
        guidance=public_guidance(issue, ''), source_effects=source_footprints({}, ''),
        parameter_relations=source_parameter_model(issue, '', {}), sources=sources, submitted_sha=submitted)
    returned = {p['id'] for p in result['programs'] if p['kind'] == 'production_return_observer'}
    assert returned
    assert all(not (captured['programs'][pair['a']]['id'] == 'other'
                    and captured['programs'][pair['b']]['id'] in returned) for pair in captured['pairs'])


@pytest.mark.parametrize('view', ['partial', 'empty', 'expanded'])
def test_second_method_requires_material_owned_f_scope_ports_and_observer_admission(tmp_path, view):
    sources, _, programs, _, _, original, _ = setup(tmp_path,
        'package host\nimport "example.org/demo/api"\nfunc Probe() { _ = api.New(7) }\n')
    connection = deepcopy(next(c for c in original.recovery['connections']
                               if c['consumer']['declaration']['name'] == 'Detail'))
    B = deepcopy(next(p for p in programs if p['id'] == connection['B']))
    read = next(d for d in connection['second_layer_methods'] if d['name'] == 'Read')
    mutate = next(d for d in connection['second_layer_methods'] if d['name'] == 'Mutate')
    assert read['observer_candidate'] and not mutate['observer_candidate']
    assert mutate['observer_filter'] == 'direct_receiver_write'
    raw = sources[B['source']]['text'].encode()
    B['id'] = view + '-B'
    if view == 'partial':
        a, z = read['range']
        B['ranges'] = [piece for left, right in B['ranges'] for piece in
                       ([[left, a], [z, right]] if left <= a < z <= right else [[left, right]])
                       if piece[0] < piece[1]]
    elif view == 'empty':
        B['ranges'] = []
    else:
        B['ranges'] = [[0, len(raw)]]
    B['text'] = b'\n'.join(raw[a:b] for a, b in B['ranges']).decode()
    connection['B'] = B['id']
    recovery = {**original.recovery, 'programs': [B], 'connections': [connection]}
    current = [programs[0], B]
    analyses, _, _ = analyze_programs(current)
    model = ReturnedConsumerProposals(current, analyses, recovery, sources)
    names = {t['declaration']['name'] for t in model.templates}
    if view == 'empty':
        assert not names and not model.proposals
        assert model.unresolved[0]['reason'] == 'receiver_method_not_supplied_by_B'
        return
    assert 'Detail' in names
    assert ('Read' in names) == (view == 'expanded')
    assert 'Mutate' not in names
    consumer = model.export()['consumer_material_views'][0]
    owned = next(piece['owned'] for piece in consumer['pieces'] if piece['source'] == B['source'])
    for proposal in model.proposals:
        for ref in proposal['template_refs']:
            template = model.templates[ref]
            assert template['receiver_parameter'] in owned['definition_refs']
            for path in template['return_paths']:
                assert set(path['statement_refs']) <= set(owned['statement_refs'])
                assert all({'operation': r['operation'], 'role': r['port_role']} in owned['port_refs']
                           for r in path['receiver_reads'])
