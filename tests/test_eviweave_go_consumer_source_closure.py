import hashlib
import copy
import os
from pathlib import Path
import subprocess

from eviweave.go_consumer_source_closure import consumer_source_closure
from eviweave.source_declaration_links import _File
from eviweave.source_parameter_relations import _nodes


def captured(texts):
    return {sid: {'path': path, 'text': text,
                  'sha256': hashlib.sha256(text.encode()).hexdigest()}
            for sid, (path, text) in texts.items()}


def consumer(sources, *, source='test', ids=None):
    file = _File(source, sources[source])
    declaration = next(d for d in file.declarations if d['name'] == 'TestConsumer')
    start, end = declaration['node'].start_byte, declaration['node'].end_byte
    unit = {'id': 'observed-test', 'source': source, 'path': file.path,
            'sha256': file.sha, 'name': 'TestConsumer', 'body_range': [start, end],
            'ranges': [[start, end]], 'parts': [], 'helper_dependencies': []}
    execution = {'producer_repository_sources': list(sources) if ids is None else ids,
                 'executable_version': {'path': '/tmp/consumer.test', 'sha256': 'actual-binary-version'}}
    return unit, execution


def cross_package_sources():
    return captured({
        'module': ('/app/go.mod', 'module example.org/closure\n\ngo 1.20\n'),
        'test': ('/app/consumer_test.go', '''package closure
import (
    "testing"
    "example.org/closure/helper"
)
func TestConsumer(t *testing.T) {
    cfg := helper.Config{Value: helper.Default}
    t.Run("nested", func(t *testing.T) { cfg.Run(t) })
}
'''),
        'historical': ('/app/helper/helper.go', '''package helper
import "testing"
const Default = 7
type Config struct { Value int }
var calls int
func (cfg Config) Run(t *testing.T) { first(cfg.Value) }
func first(value int) { calls++; second(value) }
func second(value int) { if value < 0 { first(value + 1) } }
func Unused() {}
func init() { calls = 100 }
'''),
    })


def test_real_go_cross_package_callback_cycles_and_historical_snapshot(tmp_path):
    sources = cross_package_sources()
    later = sources['historical']['text'].replace('const Default = 7', 'const Default = 999')
    sources.update(captured({'submitted': ('/app/helper/helper.go', later)}))
    unit, execution = consumer(sources, ids=['module', 'test', 'historical'])
    cache = {}
    result = consumer_source_closure(unit, execution, sources, cache=cache)
    names = {d['name'] for d in result['declarations']}
    assert {'TestConsumer', 'Config', 'Default', 'Run', 'first', 'second', 'calls'} <= names
    assert not {'Unused', 'init'} & names
    assert len(result['declarations']) == len({(d['source'], tuple(d['range']), d['name'])
                                               for d in result['declarations']})
    pairs = {(e['from']['name'], e['to']['name']) for e in result['edges']}
    assert ('first', 'second') in pairs and ('second', 'first') in pairs
    run = next(e for e in result['edges'] if e['relation'] == 'named_call_source_context'
               and e['to']['name'] == 'Run')
    assert run['location_context'] == 'inline_callback_body'
    assert run['arguments'][0]['formal']['text'] == 't'
    assert run['arguments'][0]['actuals'][0]['text'] == 't'
    assert run['binding_trace'][0]['basis'] == 'executable_producer_go_module_path'
    assert run['binding_trace'][0]['raw_index_basis'] == 'submitted_go_module_path'
    assert not any(e['dynamic_execution_claim'] for e in result['edges'])
    assert 'submitted' not in {p['source'] for p in result['parts']}
    assert 'const Default = 7' in next(p['text'] for p in result['parts'] if p['source'] == 'historical')
    assert consumer_source_closure(unit, execution, sources, cache=cache)['cache_hit'] is True
    assert result['cache_hit'] is False and len(cache) == 1

    # Execute this actual historical Go module, without external dependencies.
    for sid in execution['producer_repository_sources']:
        entry = sources[sid]
        destination = tmp_path / Path(entry['path']).relative_to('/app')
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(entry['text'])
    completed = subprocess.run(['go', 'test', '-run', '^TestConsumer$', './...'], cwd=tmp_path,
        env={**os.environ, 'GOPROXY': 'off', 'GOCACHE': str(tmp_path / 'go-cache'),
             'GOMODCACHE': str(tmp_path / 'go-mod-cache')},
        text=True, capture_output=True, check=True, timeout=90)
    assert 'ok' in completed.stdout


def test_conflicting_producer_versions_are_unknown_without_picking_latest():
    sources = cross_package_sources()
    sources.update(captured({'later': ('/app/helper/helper.go',
        sources['historical']['text'].replace('const Default = 7', 'const Default = 999'))}))
    unit, execution = consumer(sources)
    result = consumer_source_closure(unit, execution, sources)
    conflict, = [i for i in result['unresolved'] if i['reason'] == 'producer_source_version_conflict']
    assert set(conflict['source_ids_by_sha256']) == {sources['historical']['sha256'], sources['later']['sha256']}
    assert result['binding_status'] == 'unknown'
    assert 'Run' not in {d['name'] for d in result['declarations']}
    assert not {'historical', 'later'} & {p['source'] for p in result['parts']}
    assert any(i['reason'] == 'consumer_call_binding_unresolved' and i['function'] == 'cfg.Run'
               for i in result['unresolved'])


def test_interface_and_callback_values_do_not_invent_concrete_method_binding():
    sources = captured({'test': ('/app/consumer_test.go', '''package closure
import "testing"
type Runner interface { Run() }
type Concrete struct{}
func (Concrete) Run() {}
func apply(callback func()) { callback() }
func side() {}
func TestConsumer(t *testing.T) {
    var dynamic Runner
    dynamic.Run()
    apply(func() { side() })
}
''')})
    unit, execution = consumer(sources)
    result = consumer_source_closure(unit, execution, sources)
    assert 'side' in {d['name'] for d in result['declarations']}
    assert not any(d['name'] == 'Run' for d in result['declarations'])
    assert not any(e['to']['name'] == 'Run' for e in result['edges'])
    unknown = {i['function'] for i in result['unresolved'] if i['reason'] == 'consumer_call_binding_unresolved'}
    assert {'dynamic.Run', 'callback'} <= unknown
    side = next(e for e in result['edges'] if e['to']['name'] == 'side')
    assert side['location_context'] == 'inline_callback_body'


def test_snapshot_cache_distinguishes_same_id_with_new_source_digest():
    sources = cross_package_sources()
    unit, execution = consumer(sources)
    cache = {}
    before = consumer_source_closure(unit, execution, sources, cache=cache)
    later = dict(sources)
    later.update(captured({'historical': ('/app/helper/helper.go',
        sources['historical']['text'].replace('const Default = 7', 'const Default = 11'))}))
    after = consumer_source_closure(unit, execution, later, cache=cache)
    assert len(cache) == 2 and not before['cache_hit'] and not after['cache_hit']
    assert next(p['sha256'] for p in before['parts'] if p['source'] == 'historical') != next(
        p['sha256'] for p in after['parts'] if p['source'] == 'historical')


def test_missing_producer_text_and_parse_failure_keep_source_reasons():
    sources = cross_package_sources()
    sources.update(captured({'broken': ('/app/helper/broken.go', 'package helper\nfunc broken( {\n')}))
    unit, execution = consumer(sources, ids=[*sources, 'uncaptured-source'])
    result = consumer_source_closure(unit, execution, sources)
    assert {'reason': 'producer_source_text_not_recovered', 'source': 'uncaptured-source'} in result['unresolved']
    assert any(i['reason'] == 'source_parse_error' and i['source'] == 'broken' for i in result['unresolved'])
    assert 'Run' in {d['name'] for d in result['declarations']}


def test_actual_helper_argument_receipt_is_preserved_only_in_producer_snapshot():
    sources = captured({
        'test': ('/app/consumer_test.go', 'package closure\nfunc TestConsumer() { Helper(7) }\n'),
        'helper': ('/app/helper_test.go', 'package closure\nfunc Helper(value int) {}\n'),
        'later': ('/app/helper_test.go', 'package closure\nfunc Helper(value string) {}\n'),
    })
    unit, execution = consumer(sources, ids=['test', 'helper'])
    caller, target = _File('test', sources['test']), _File('helper', sources['helper'])
    call = next(n for n in _nodes(caller.root) if n.type == 'call_expression')
    declaration = target.declarations[0]['node']
    parameter = declaration.child_by_field_name('parameters').named_children[0]
    actual = call.child_by_field_name('arguments').named_children[0]
    arguments = [{'formal': target.receipt(parameter.children_by_field_name('name')[0]),
                  'parameter': target.receipt(parameter), 'actuals': [caller.receipt(actual)],
                  'kind': 'positional'}]
    edge = {'reference': caller.receipt(call.child_by_field_name('function')),
            'invocation': caller.receipt(call), 'declaration': target.receipt(declaration),
            'basis': 'same_source_explicit_helper_fixture', 'arguments': arguments}
    span = edge['declaration']['range']
    unit['parts'] = [{'source': 'helper', 'ranges': [span]}]
    unit['helper_dependencies'] = [edge]
    result = consumer_source_closure(unit, execution, sources)
    bound = next(e for e in result['edges'] if e['relation'] == 'named_call_source_context'
                 and e['to']['name'] == 'Helper')
    assert bound['arguments'] == arguments
    assert bound['binding_trace'][0]['basis'] == edge['basis']
    assert bound['to']['source'] == 'helper'

    unit['helper_dependencies'] = [{**edge, 'declaration': {**edge['declaration'], 'source': 'later'}}]
    result = consumer_source_closure(unit, execution, sources)
    assert any(i['reason'] == 'bound_helper_not_in_executable_producer' for i in result['unresolved'])
    assert 'later' not in {p['source'] for p in result['parts']}


def test_optional_adapter_context_changes_only_material_and_shared_receipts():
    from eviweave.execution_input_ports import execution_input_materials

    sources = cross_package_sources()
    unit, producer = consumer(sources)
    unit.update(kind='formal_test', text=sources['test']['text'].encode()[slice(*unit['body_range'])].decode(),
                support_sources=['test'], execution_refs=[])
    fixtures = []
    for sid, name in [('left', 'Left'), ('right', 'Right')]:
        sources.update(captured({sid: (f'/app/testdata/{sid}.go', f'package fixture\nvar {name} = 7\n')}))
        entry = sources[sid]
        entry['origin'] = {'kind': 'observed_input'}
        fixtures.append({'id': sid, 'source': sid, 'path': entry['path'], 'sha256': entry['sha256'],
            'name': '<input>', 'text': entry['text'], 'kind': 'validation_input',
            'ranges': [[0, len(entry['text'].encode())]], 'parts': [],
            'support_sources': [sid], 'execution_refs': ['read']})
    execution = {**producer, 'argv': ['/tmp/consumer.test', '-test.run=TestConsumer'],
        'action': 'read-action', 'cwd': '/app', 'executable_producer': 'build',
        'executable_producer_root': 'build-root', 'repository_linked': True, 'build_execution': False,
        'input_bindings': [{'source': p['source'], 'sha256': p['sha256'], 'argument_bindings': []}
                           for p in fixtures]}
    programs, cache = [*fixtures, unit], {}
    off = execution_input_materials(programs, {'read': execution}, sources)
    on = execution_input_materials(programs, {'read': execution}, sources,
                                  consumer_source_context=True, consumer_source_cache=cache)
    assert off['consumer_source_contexts'] == {}
    assert len(cache) == len(on['consumer_source_contexts']) == 1
    assert on['source_programs'] is programs
    projected = copy.deepcopy(on['projection'])
    for operations in projected['programs']:
        for rows in operations.values():
            for row in rows:
                for named in row['receipt']['consumer_units']:
                    named.pop('source_context')
    assert projected == off['projection']
    assert [(p['a'], p['b'], p['common']) for p in on['candidate_pairs']] == [
        (p['a'], p['b'], p['common']) for p in off['candidate_pairs']]
    assert all(after['bytes'] > before['bytes'] for after, before in zip(
        on['candidate_pairs'], off['candidate_pairs'], strict=True))
    context_id, = on['consumer_source_contexts']
    assert all('text' not in part for part in on['consumer_source_contexts'][context_id]['parts'])
    for index in range(2):
        assert on['programs'][index]['text'] == programs[index]['text']
        assert on['programs'][index]['ranges'] == programs[index]['ranges']
        assert on['programs'][index]['consumer_source_contexts'] == [context_id]
        parts = [p for p in on['programs'][index]['parts'] if p['kind'] == 'execution_consumer_source_context']
        assert len([p for p in parts if p['source'] == 'test']) == 1
        assert all(p['source'] in execution['producer_repository_sources'] and not p['dynamic_execution_claim']
                   for p in parts)
