from eviweave.directed_index import queries_from_sources, search_materials


def source(identity, text, path=None, context='execution-1'):
    return {'id': identity, 'path': path or identity, 'raw': text.encode(),
            'kind': 'file', 'context': context, 'origin': f'pool#{identity}'}


def query(*names, owners=(), fields=(), paths=(), seeds=()):
    return {'names': set(names), 'owners': set(owners), 'fields': set(fields),
            'paths': set(paths), 'seed_sources': set(seeds)}


def keys(result):
    return {(h['source'], h['start'], h['end'], h['kind'], h['name']) for h in result['hits']}


def test_computed_producer_has_a_named_leaf_or_an_explicit_unresolved_record():
    sources = [source('probe.py', 'r=factory().build()\nr.read()\ns=functions[index]()\ns.read()\n')]
    result = search_materials(sources, query('build', 'read'))
    reads = [hit for hit in result['hits'] if hit['kind'] == 'call' and hit['name'] == 'read']
    assert reads[0]['receiver_producers'][0]['producer'] == 'build'
    assert reads[1]['receiver_producers'] == []
    assert any(issue['kind'] == 'receiver_producer_unresolved' for issue in result['issues'])


def test_directed_and_eager_find_short_interface_chain_and_alias_calls():
    sources = [source('api.py', '''class FileInfo:
 def Size(self) -> int: return 3
class DirEntry:
 def Info(self) -> FileInfo: return FileInfo()
def ReadDir() -> DirEntry: return DirEntry()
'''), source('/tmp/probe.py', '''from api import ReadDir as list_files
entry=list_files()
entry.Info().Size()
'''), source('unrelated.py', 'def unrelated(): return 12\n')]
    request = query('ReadDir', seeds=['/tmp/probe.py'])
    eager = search_materials(sources, request, mode='eager')
    directed = search_materials(sources, request)
    assert keys(eager) == keys(directed)
    assert directed['metrics']['parsed_contents'] == 2
    assert eager['metrics']['parsed_contents'] == 3
    assert 'FileInfo' in directed['queries']['owners']
    assert {'list_files', 'Info', 'Size'} <= {h['name'] for h in directed['hits'] if h['source'] == '/tmp/probe.py'}
    assert all(h['context'] == 'execution-1' for h in directed['hits'])


def test_same_bytes_share_syntax_but_keep_path_and_history_context():
    text = 'def check():\n value=ReadDir()\n return value.Info()\n'
    sources = [source('old', text, '/tmp/probe.py', 'before-delete'),
               source('other', text, '/repo/test_probe.py', 'other-execution')]
    result = search_materials(sources, query('ReadDir'))
    assert result['metrics']['parsed_contents'] == 1
    assert result['metrics']['parsed_source_versions'] == 2
    assert {(h['source'], h['context'], h['path']) for h in result['hits']} == {
        ('old', 'before-delete', '/tmp/probe.py'),
        ('other', 'other-execution', '/repo/test_probe.py')}


def test_direct_value_flow_finds_differently_named_consumers():
    sources = [source('probe.py', '''zone=parse_zone()
serialize(zone)
use(parse_zone())
parse_zone().metadata()
''')]
    result = search_materials(sources, query('parse_zone'))
    hits = {h['name']: h for h in result['hits']}
    assert 'argument_from_requested_producer' in hits['serialize']['basis']
    assert 'argument_from_requested_producer' in hits['use']['basis']
    assert 'receiver_from_requested_producer' in hits['metadata']['basis']


def test_registry_bridge_finds_language_builtin_implementation_without_shared_name():
    sources = [source('dispatch.py', 'builtins={"errtype": classify_error}\n'),
               source('classifier.py', 'def classify_error(value): return value.category\n'),
               source('unrelated.py', 'def arbitrary(value): return value\n')]
    result = search_materials(sources, query('errtype'))
    assert 'classify_error' in result['queries']['names']
    assert any(h['source'] == 'classifier.py' and h['kind'] == 'declaration' for h in result['hits'])
    assert not any(h['source'] == 'unrelated.py' for h in result['hits'])
    assert any(e['basis'] == 'explicit_registration' for e in result['expansions'])


def test_input_file_is_a_resource_candidate_not_an_executed_operation():
    sources = [source('history-old', '{"a": 304}', '/tmp/history.json', 'recorded'),
               source('history-new', '{"a": 0}', '/tmp/history.json', 'rebuilt'),
               source('reader.py', 'with open("/tmp/history.json") as f:\n consume(f.read())\n')]
    result = search_materials(sources, query(paths=['history.json']))
    resources = [h for h in result['hits'] if h['kind'] == 'material']
    assert {(h['source'], h['context']) for h in resources} == {('history-old', 'recorded'), ('history-new', 'rebuilt')}
    assert all(h['certainty'] == 'path_candidate' for h in resources)
    assert any(h['kind'] == 'input_string' for h in result['hits'])


def test_queries_use_selected_operation_and_fields_not_all_locals():
    text = '''def test_stream():
 payload="x"
 response=Response(payload)
 response.iter_multipart()
 assert response.is_closed
'''
    sources = [source('/tmp/test_stream.py', text)]
    result = queries_from_sources(sources, [{'source': '/tmp/test_stream.py', 'start': 0, 'end': len(text.encode())}])
    assert {'Response', 'iter_multipart'} <= result['names']
    assert result['fields'] == {'is_closed'}
    assert 'payload' not in result['names'] | result['owners'] | result['fields']


def test_missing_consumer_is_not_invented_from_an_owner_name():
    sources = [source('api.py', 'class Entry:\n def Name(self): return "x"\n'),
               source('check.py', 'entries=ReadDir()\n')]
    result = search_materials(sources, query('ReadDir', owners=['Entry']))
    assert 'Info' not in result['queries']['names']
    assert 'Size' not in result['queries']['names']
    assert not any(h['name'] in {'Info', 'Size'} for h in result['hits'])


def test_unknown_receiver_and_captured_cell_are_not_typed_as_concrete_api():
    sources = [source('closures.py', '''def make():
 n=0
 def writer():
  nonlocal n
  n+=1
 def reader():
  return n
 return writer, reader
def test_unknown():
 value=dynamic_factory()
 value.Clone()
''')]
    result = search_materials(sources, query('Clone'))
    hit = next(h for h in result['hits'] if h['name'] == 'Clone')
    assert hit['certainty'] == 'syntactic_candidate'
    assert hit['basis'] == ['nominal_operation']
    assert 'n' not in result['queries']['owners']
    # The candidate keeps the full enclosing function range for later slicing.
    raw = sources[0]['raw'][hit['unit_start']:hit['unit_end']]
    assert b'dynamic_factory' in raw


def test_go_interface_members_and_return_types_expand_without_building_cfg():
    sources = [source('api.go', '''package p
type FileInfo interface { Size() int64 }
type DirEntry interface { Info() (FileInfo,error) }
func ReadDir() []DirEntry { return nil }
'''), source('check.go', 'package p\nfunc test(){ entries:=ReadDir(); _=entries }\n')]
    result = search_materials(sources, query('ReadDir'))
    assert 'DirEntry' in result['queries']['owners']
    assert any(h['name'] == 'Info' and h['kind'] == 'declaration' for h in result['hits'])


def test_parse_errors_are_research_data_and_do_not_hide_other_candidates():
    sources = [source('broken.py', 'def check(:\n use(1)\n')]
    result = search_materials(sources, query('use'))
    assert any(i['kind'] == 'source_parse_error' for i in result['issues'])
    assert any(h['name'] == 'use' for h in result['hits'])


def test_named_arrow_helpers_and_explicit_register_call_are_discoverable():
    sources = [source('dispatch.ts', 'register("inspect", inspectValue);\n'),
               source('helpers.ts', 'const inspectValue = (value: Item): Result => value.result;\n')]
    result = search_materials(sources, query('inspect'))
    assert any(h['source'] == 'helpers.ts' and h['name'] == 'inspectValue' for h in result['hits'])


def test_source_input_program_yields_call_hints_without_all_its_variables():
    text = 'package p\nfunc test(){ expr.Compile(`try { fail() } catch e { errtype(e) }`) }\n'
    sources = [source('probe.go', text)]
    result = queries_from_sources(sources, [{'source': 'probe.go', 'start': 0, 'end': len(text.encode())}])
    assert {'Compile', 'fail', 'errtype'} <= result['names']
    assert 'e' not in result['names'] | result['owners'] | result['fields']


def test_test_class_scope_is_not_mistaken_for_receiver_interface():
    text = 'class Validation:\n def test(self):\n  response=Client()\n  self.assertEqual(response.status,200)\n'
    sources = [source('tests.py', text)]
    request = queries_from_sources(sources, [{'source': 'tests.py', 'start': 0, 'end': len(text.encode())}])
    assert 'Validation' not in request['owners']


def test_constructor_interface_finds_differently_named_receiver_operation():
    sources = [source('api.py', 'class Thing:\n def send(self): return 1\n'),
               source('test.py', 'obj=Thing()\nobj.send()\n')]
    result = search_materials(sources, query('Thing'))
    assert 'Thing' in result['queries']['owners']
    assert any(h['name'] == 'send' and h['source'] == 'test.py' for h in result['hits'])


def test_go_record_registry_and_embedded_call_find_distinct_language_layers():
    sources = [source('builtin.go', '''package p
var funcs=[]Func{{Name:"errtype",Fast:ErrType}}
func ErrType(value any) any { return value }
'''), source('test.go', 'package p\nfunc test(){Compile(`try { fail() } catch e { errtype(e) }`)}\n')]
    request = query('errtype')
    directed, eager = search_materials(sources, request), search_materials(sources, request, mode='eager')
    assert keys(directed) == keys(eager)
    assert 'ErrType' in directed['queries']['names']
    assert any(h['kind'] == 'declaration' and h['name'] == 'ErrType' for h in directed['hits'])
    assert any(h['kind'] == 'input_string' and h['certainty'] == 'source_input_candidate'
               for h in directed['hits'] if h['source'] == 'test.go')


def test_generic_return_types_do_not_admit_all_unrelated_producers():
    sources = [source('fs.go', '''package p
type DirEntry interface { Info() (FileInfo,error) }
type FileInfo interface { Size() int64 }
func ReadDir() (entries []DirEntry, err error) { return nil,nil }
'''), source('network.go', 'package p\nfunc Dial() error { return nil }\n')]
    result = search_materials(sources, query('ReadDir'))
    assert not {'error', 'int64', 'entries', 'err'} & set(result['queries']['owners'])
    assert not any(h['source'] == 'network.go' for h in result['hits'])
    declaration = next(h for h in result['hits'] if h['kind'] == 'declaration' and h['name'] == 'ReadDir')
    assert 'error' in declaration['result_interfaces']
    # A real API called str remains searchable; this is not an API whitelist.
    explicit = search_materials([source('test.py', 'str(value)\n')], query('str'))
    assert any(h['name'] == 'str' for h in explicit['hits'])


def test_bare_method_leaf_does_not_expand_every_rust_owner():
    sources = [source('jobs.rs', '''struct GenericJob;
struct NativeJob;
struct State;
struct Noise;
struct Free;
impl GenericJob { fn new(state: State) -> Self { GenericJob } }
impl NativeJob { fn new(noise: Noise) -> Self { NativeJob } }
fn new(free: Free) -> Free { free }
fn check() { GenericJob::new(state); NativeJob::new(noise); }
''')]
    result = search_materials(sources, query('new', 'GenericJob::new'))
    assert {'State', 'GenericJob', 'Free'} <= set(result['queries']['owners'])
    assert not {'Noise', 'NativeJob'} & set(result['queries']['owners'])
    assert any(h['name'] == 'new' and h['target'] == 'NativeJob.new' for h in result['hits'] if h['kind'] == 'call')
    assert not any(e['basis'] == 'declaration_interface' and e['value'] == 'Noise' for e in result['expansions'])


def test_computed_receiver_does_not_turn_call_text_into_api_name():
    text = 'make("bad input: unexpected argument").send(3);\n'
    sources = [source('test.js', text)]
    request = queries_from_sources(sources, [{'source': 'test.js', 'start': 0, 'end': len(text)}])
    assert request['names'] == {'make', 'send'}
    result = search_materials(sources, request)
    send = next(h for h in result['hits'] if h['kind'] == 'call' and h['name'] == 'send')
    assert send['target'] == 'send'
    assert send['target_resolution'] == 'computed_receiver'
    assert 'receiver_from_requested_producer' in send['basis']


def test_logging_and_ordinary_config_do_not_introduce_registry_aliases():
    sources = [source('config.py', '''def handler(value): return value
data = make_data()
log("invalid request / unexpected punctuation!", handler)
print("error occurred", handler)
config={"operation": handler, "not-a-function": data}
builtins={"inspect": handler, "ordinary_value": data}
''')]
    result = search_materials(sources, query('handler', 'data'))
    assert 'inspect' in result['queries']['names']
    assert not {'operation', 'ordinary_value', 'invalid request / unexpected punctuation!', 'error occurred'} & set(result['queries']['names'])
    assert all(not any(c.isspace() for c in name) for name in result['queries']['names'])


def test_rust_generic_target_is_qualified_without_generic_argument_text():
    text = 'fn check() { GenericJob::<State>::new(value); }\n'
    sources = [source('test.rs', text)]
    request = queries_from_sources(sources, [{'source': 'test.rs', 'start': 0, 'end': len(text)}])
    assert 'GenericJob.new' in request['names']
    assert not any('<' in name or '(' in name for name in request['names'])


def test_interface_derivation_is_retained_when_another_request_already_knows_the_type():
    sources = [source('api.py', '''class FileInfo:
 def Size(self) -> int: return 1
class DirEntry:
 def Info(self) -> FileInfo: return FileInfo()
def ReadDir() -> DirEntry: return DirEntry()
''')]
    result = search_materials(sources, query('ReadDir', owners=['DirEntry']))
    assert any(e['from'] == 'ReadDir' and e['value'] == 'DirEntry' for e in result['expansions'])
    assert any(e['from'] == 'DirEntry' and e['value'] == 'FileInfo' for e in result['expansions'])


def test_root_resource_path_does_not_turn_empty_literal_into_a_match():
    sources = [source('empty.js', "export default () => '';\n"),
               source('root.js', "const root = '/';\n")]
    request = query()
    request['paths'].add('/')
    eager = search_materials(sources, request, mode='eager')
    directed = search_materials(sources, request)
    assert keys(eager) == keys(directed)
    assert not any(hit['source'] == 'empty.js' for hit in eager['hits'])
    assert any(hit['name'] == '/' for hit in eager['hits'])


def test_nameless_jsx_fragment_query_has_identical_directed_and_eager_hits():
    sources = [source('fragment.tsx', 'const node = <></>;\n')]
    request = queries_from_sources(sources, [{'source': 'fragment.tsx', 'start': 0,
                                            'end': len(sources[0]['raw'])}])
    directed = search_materials(sources, request)
    eager = search_materials(sources, request, mode='eager')
    assert keys(directed) == keys(eager)
    assert any(hit['kind'] == 'jsx_element' and hit['name'] == '<fragment>' for hit in directed['hits'])
