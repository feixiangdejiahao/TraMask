import copy
import hashlib
import subprocess

from eviweave.source_return_ports import recover_return_ports


def entry(path, text):
    return {'path': str(path), 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def committed(tmp_path, files):
    files = {'go.mod': 'module example.org/demo\n', **files}
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(tmp_path), '-c', 'user.name=Research', '-c',
                    'user.email=research@example.org', 'commit', '-qm', 'source snapshot'], check=True)
    sources = {name: entry(tmp_path / name, subprocess.check_output(
        ['git', '-C', str(tmp_path), 'show', 'HEAD:' + name], text=True)) for name in files}
    return sources, {s['path']: s['sha256'] for s in sources.values()}


def program(sources, source='probe_test.go', identity='A'):
    s = sources[source]
    return {'id': identity, 'source': source, 'path': s['path'], 'sha256': s['sha256'],
            'name': 'Probe', 'kind': 'formal_test', 'agent_eligible': True,
            'ranges': [[0, len(s['text'].encode())]], 'body_range': [0, len(s['text'].encode())],
            'text': s['text'], 'parts': [], 'carrier_ids': [], 'execution_actions': [],
            'support_sources': [source]}


def selected_text(p, sources):
    return '\n'.join(sources[part['source']]['text'].encode()[a:b].decode()
                     for part in [{'source': p['source'], 'ranges': p['ranges']}, *p['parts']]
                     for a, b in part['ranges'])


def declarations(p):
    return {(r['owner'], r['name']) for r in p['closure']['declaration_receipts']}


def test_scalar_seed_does_not_reference_an_unbuilt_object_graph(tmp_path):
    sources, submitted = committed(tmp_path, {'api.go': 'package demo\nfunc Count() int { return 1 }\n',
        'probe_test.go': 'package demo\nfunc Probe() { _ = Count() }\n'})
    result = recover_return_ports([program(sources)], sources, submitted)
    count, = [seed for seed in result['seeds'] if seed['callee']['name'] == 'Count']
    assert count['return_graph'] is None
    graphs = {graph['id'] for graph in result['state_graphs']}
    assert all(seed['return_graph'] is None or seed['return_graph'] in graphs for seed in result['seeds'])


def test_generic_receiver_return_slot_and_observer_closure_are_source_bound(tmp_path):
    api = '''//go:build analysis

package api
type Parser[G any] struct{}
func Build[G any](options any) (*Parser[G], error) { return &Parser[G]{}, nil }
type ConflictType int
const (
 FirstFirst ConflictType = iota
 Other
)
type Location struct { TypeName string }
type Conflict struct { Type ConflictType; Location Location }
type Report struct { Conflicts []Conflict }
func (p *Parser[G]) Analyze() (*Report, error) { return &Report{}, nil }
func (r *Report) Count(t ConflictType) int { n := 0; for _, c := range r.Conflicts { if c.Type == t { n++ } }; return n }
func (r *Report) HasType(t ConflictType) bool { return r.Count(t) > 0 }
func unrelated(t ConflictType) {}
'''
    sources, submitted = committed(tmp_path, {'api/api.go': api, 'probe_test.go': '''package demo_test
import "example.org/demo/api"
func Probe() { type Shape struct{}; p, err := api.Build[Shape](nil); _ = err; report, err := p.Analyze(); _ = report; _ = err }
'''})
    result = recover_return_ports([program(sources)], sources, submitted)
    edge, = [c for c in result['connections'] if c['producer']['declaration']['name'] == 'Analyze'
             and c['consumer']['declaration']['name'] == 'HasType']
    b, = [p for p in result['programs'] if p['id'] == edge['B']]
    assert edge['producer']['output_slot'] == 0
    assert {('Report', 'HasType'), ('Report', 'Count'), ('', 'Conflict'), ('', 'Location'),
            ('', 'FirstFirst')} <= declarations(b)
    assert 'TypeName string' in selected_text(b, sources)
    assert selected_text(b, sources).startswith('//go:build analysis\n\npackage api')
    assert 'func unrelated' not in selected_text(b, sources)
    assert not b['agent_eligible']


def test_lexical_multi_return_slot_and_shared_graph_keep_incoming_edges(tmp_path):
    sources, submitted = committed(tmp_path, {'api.go': '''package demo
type Bad struct{}
func (b *Bad) Wrong() int { return 0 }
type Good struct{}
func (g *Good) Read() int { return 1 }
func pair() (*Bad, *Good) { return &Bad{}, &Good{} }
func Result() interface{} { _, chosen := pair(); return chosen }
func shared() *Good { return &Good{} }
func left() *Good { return shared() }
func right() *Good { return shared() }
func Diamond(flag bool) interface{} { a := left(); b := right(); if flag { return a }; return b }
''', 'probe_test.go': 'package demo\nfunc Probe() { _ = Result(); _ = Diamond(true) }\n'})
    result = recover_return_ports([program(sources)], sources, submitted)
    result_edges = [c for c in result['connections'] if c['producer']['declaration']['name'] == 'Result']
    assert {c['consumer']['declaration']['owner'] for c in result_edges} == {'Good'}
    graph = next(g for g in result['state_graphs'] if any(n['id'] == g['root'] and
                 n['declaration']['name'] == 'Result' for n in g['nodes']))
    assert {n['output_slot'] for n in graph['nodes'] if n['declaration']['name'] == 'pair'} == {1}
    diamond = next(g for g in result['state_graphs'] if any(n['id'] == g['root'] and
                   n['declaration']['name'] == 'Diamond' for n in g['nodes']))
    incoming = [e for e in diamond['edges'] if e['callee']['name'] == 'shared']
    assert len(incoming) == 2 and sum(e['revisit'] for e in incoming) == 1
    assert len([n for n in diamond['nodes'] if n['declaration']['name'] == 'shared']) == 1


def test_two_instances_and_two_A_keep_independent_calls_with_one_B(tmp_path):
    sources, submitted = committed(tmp_path, {'api.go': '''package demo
type Report struct { Value int }
func New(n int) *Report { return &Report{Value:n} }
func (r *Report) Read() int { return r.Value }
''', 'probe_test.go': 'package demo\nfunc Probe() { _ = New(1); _ = New(2) }\n'})
    result = recover_return_ports([program(sources), program(sources, identity='A2')], sources, submitted)
    assert len(result['programs']) == 1
    edges = result['connections']
    assert len(edges) == 4 and {c['A'] for c in edges} == {'A', 'A2'}
    assert len({tuple(c['producer']['call']['range']) for c in edges}) == 2
    assert all(not c['dynamic_identity_proven'] for c in edges)
    assert all('argument_insensitive_may' in c['producer']['value_context'] for c in edges)
    assert all(not g['argument_values_substituted'] for g in result['state_graphs'])


def test_shadowed_generic_alias_and_same_named_foreign_type_are_not_guessed(tmp_path):
    sources, submitted = committed(tmp_path, {'api/api.go': '''package api
type Report struct{}
func Build[T any](x any) *Report { return &Report{} }
func (r *Report) Read() int { return 1 }
''', 'foreign/api.go': '''package api
type Report struct{}
func (r *Report) Wrong() int { return 2 }
''', 'probe_test.go': '''package demo_test
import a "example.org/demo/api"
func Probe(a interface{}) { _ = a.Build[int](nil) }
'''})
    result = recover_return_ports([program(sources)], sources, submitted)
    assert result['programs'] == []
    assert any(r['reason'] == 'call_target_not_exactly_bound' for r in result['unresolved'])
    sources['probe_test.go'] = entry(tmp_path / 'probe_test.go', '''package demo_test
import a "example.org/demo/api"
func Probe() { _ = a.Build[int](nil) }
''')
    result = recover_return_ports([program(sources)], sources, submitted)
    assert {p['name'] for p in result['programs']} == {'Read'}
    assert all(c['consumer']['declaration']['source'] == 'api/api.go' for c in result['connections'])


def test_current_git_source_is_B_while_historical_A_keeps_its_own_version(tmp_path):
    old = 'package demo\ntype Report struct{}\nfunc New() *Report { return &Report{} }\nfunc (r *Report) Read() int { return 1 }\n'
    sources, submitted = committed(tmp_path, {'api.go': old,
        'probe_test.go': 'package demo\nfunc Probe() { _ = New() }\n'})
    a = program(sources)
    sources['old-api'] = sources['api.go']
    current = old.replace('return 1', 'return 7')
    (tmp_path / 'api.go').write_text(current)
    subprocess.run(['git', '-C', str(tmp_path), 'add', 'api.go'], check=True)
    subprocess.run(['git', '-C', str(tmp_path), '-c', 'user.name=Research', '-c',
                    'user.email=research@example.org', 'commit', '-qm', 'new source state'], check=True)
    sources['api.go'] = entry(tmp_path / 'api.go', subprocess.check_output(
        ['git', '-C', str(tmp_path), 'show', 'HEAD:api.go'], text=True))
    submitted[sources['api.go']['path']] = sources['api.go']['sha256']
    result = recover_return_ports([a], sources, submitted)
    b, = result['programs']
    assert b['sha256'] == submitted[b['path']]
    assert 'return 7' in b['text'] and 'return 1' not in b['text']
    assert all(r['source'] != 'old-api' for r in b['closure']['declaration_receipts'])
    assert result['connections'][0]['producer']['call']['sha256'] == a['sha256']


def test_second_method_layer_stops_and_private_nested_fields_do_not_escape(tmp_path):
    sources, submitted = committed(tmp_path, {'api.go': '''package demo
type Third struct{}
func (x *Third) TooFar() int { return 1 }
type Second struct{}
func (x *Second) Next() *Third { return &Third{} }
type First struct { private struct { Hidden *Third } }
func (x *First) View() *Second { return &Second{} }
func New() *First { return &First{} }
''', 'probe_test.go': 'package demo\nfunc Probe() { _ = New() }\n'})
    result = recover_return_ports([program(sources)], sources, submitted)
    b, = result['programs']
    assert {('First', 'View'), ('Second', 'Next')} <= declarations(b)
    assert ('Third', 'TooFar') not in declarations(b)
    assert {c['consumer']['declaration']['owner'] for c in result['connections']} == {'First'}


def test_same_typed_public_fields_preserve_both_incoming_source_proofs(tmp_path):
    sources, submitted = committed(tmp_path, {'api.go': '''package demo
type Child struct{}
func (c *Child) Read() int { return 1 }
type Report struct { Left *Child; Right *Child }
func New() *Report { return &Report{} }
''', 'probe_test.go': 'package demo\nfunc Probe() { _ = New() }\n'})
    result = recover_return_ports([program(sources)], sources, submitted)
    edge, = result['connections']
    origins = edge['consumer']['receiver_origins']
    assert len(origins) == 2
    raw = sources['api.go']['text'].encode()
    assert {raw[slice(*r['origin']['field']['range'])].decode() for r in origins} == {
        'Left *Child', 'Right *Child'}
    assert not edge['dynamic_identity_proven'] and len(result['programs']) == 1


def test_raw_payload_uses_only_explicit_submitted_registry_identity_metadata(tmp_path):
    sources, submitted = committed(tmp_path, {'impl/fs.go': '''package impl
type Entry interface{}
type Store struct{}
func (s Store) List(name string) ([]Entry, error) { return s.list(name), nil }
func (s Store) list(name string) []Entry { entries := make([]Entry, 1); entries[0] = &Item{}; return entries }
type Item struct { size int64 }
func (i *Item) Info() (interface{}, error) { return &Details{size:i.size}, nil }
type Details struct { size int64 }
func (d *Details) Size() int64 { return d.size }
''', 'sdk/sdk.go': '''package sdk
import ("reflect"; "example.org/demo/impl")
var Registry = map[string]map[string]reflect.Value{}
func init() { Registry["virtual/virtual"] = map[string]reflect.Value{"Store": reflect.ValueOf((*impl.Store)(nil))} }
''', 'probe_test.go': '''package demo_test
import "example.org/demo/sdk"
func Probe() { _ = sdk.Registry; _ = `package main
import "virtual"
var store virtual.Store
func main() { entries, _ := store.List("x"); _ = entries }
` }
'''})
    original = copy.deepcopy(sources)
    assert recover_return_ports([program(sources)], sources, submitted, sdk_registry_sources=())['programs'] == []
    result = recover_return_ports([program(sources), program(sources, identity='A2')], sources, submitted)
    info = [c for c in result['connections'] if c['consumer']['declaration']['name'] == 'Info']
    assert {c['A'] for c in info} == {'A', 'A2'}
    edge = info[0]
    b, = [p for p in result['programs'] if p['id'] == edge['B']]
    assert ('Details', 'Size') in declarations(b)
    assert {r['source'] for r in b['closure']['declaration_receipts']} == {'impl/fs.go'}
    assert b['parts'] == []
    assert edge['seed']['source_context_certainty'] == 'raw_payload_static_candidate_not_proven_loaded'
    assert edge['A'] == 'A' and not edge['dynamic_identity_proven']
    assert result['sdk_bindings'] and all(not r['material_body'] for r in result['sdk_bindings'])
    assert all(not r['registry_installation_proven'] and not r['namespace_decoder_proven']
               for r in result['sdk_bindings'])
    assert sources == original and result['derived_sources']
    assert all(set(e) == {'path', 'text', 'sha256'} for e in result['derived_sources'].values())
    old_registry = sources['sdk/sdk.go']
    sources['old-registry'] = old_registry
    submitted[old_registry['path']] = 'new-unavailable-source-version'
    missing = recover_return_ports([program(sources)], sources, submitted,
                                   sdk_registry_sources=('old-registry',))
    assert missing['programs'] == []
    assert any(r['reason'] == 'sdk_registry_source_not_submitted_production' for r in missing['unresolved'])


def test_parse_failure_and_known_owner_field_are_unknown_references(tmp_path):
    sources, submitted = committed(tmp_path, {'api.go': '''package demo
type Report struct { value interface{} }
func New() *Report { return &Report{} }
func (r *Report) View() interface{} { return r.value }
''', 'probe_test.go': 'package demo\nfunc Probe() { _ = New() }\n',
        'broken_test.go': 'package demo\nfunc Broken() {\n'})
    result = recover_return_ports([program(sources), program(sources, 'broken_test.go', 'broken')],
                                  sources, submitted)
    reasons = {r['reason'] for r in result['unresolved']}
    assert {'exact_source_parse_error', 'returned_field_concrete_value_outside_model'} <= reasons
    assert all('text' not in r and 'spelling' not in r for r in result['unresolved'])
    assert all(all(0 <= i < len(result['references']) for i in r['references']) for r in result['unresolved'])
