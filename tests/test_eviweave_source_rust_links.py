import hashlib
import json

from eviweave.anchors import _parser
from eviweave.source_rust_links import link_rust_program_sources
from eviweave.validation_programs import recover_validation_programs


def fixture(files, entry_path, name='check'):
    sources = {path: {'path': path, 'text': text,
                      'sha256': hashlib.sha256(text.encode()).hexdigest()} for path, text in files.items()}
    raw = files[entry_path].encode()
    root = _parser('.rs').parse(raw).root_node
    node = next(n for n in root.named_children if n.type == 'function_item'
                and n.child_by_field_name('name').text.decode() == name)
    carrier = {'id': 'entry', 'source': entry_path, 'name': name, 'start': node.start_byte,
               'end': node.end_byte, 'kind': 'formal_test', 'execution_actions': []}
    programs = recover_validation_programs([carrier], {
        path: {'path': path, 'raw': row['text'].encode()} for path, row in sources.items()})['programs']
    return programs, sources, {path: row['sha256'] for path, row in sources.items()}


def part_text(program, sources, path):
    part = next(part for part in program['parts'] if sources[part['source']]['path'] == path)
    raw = sources[part['source']]['text'].encode()
    return '\n'.join(raw[a:b].decode() for a, b in part['ranges'])


def test_imported_receiver_constructor_and_impl_closure_keep_source_envelope():
    files = {
        '/pkg/tests/suite.rs': '''mod support;
use crate::support::Sandbox as Fixture;
#[test]
fn check() { let item = Fixture::make(); item.observe(); }
''',
        '/pkg/tests/support/mod.rs': '''pub struct Sandbox { value: i32 }
impl Sandbox {
    pub fn make() -> Self { Self { value: 3 } }
    pub fn observe(&self) -> i32 { self.read() }
    fn read(&self) -> i32 { normalize(self.value) }
    fn unrelated(&self) { panic!("must stay out"); }
}
fn normalize(value: i32) -> i32 { value }
''',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    assert result['programs'][0]['id'] == programs[0]['id']
    text = part_text(result['programs'][0], sources, '/pkg/tests/support/mod.rs')
    assert 'impl Sandbox {' in text and 'fn read' in text and 'fn normalize' in text
    assert 'unrelated' not in text
    assert not _parser('.rs').parse(text.encode()).root_node.has_error
    connection = result['connections'][0]
    assert {e['definition']['name'] for e in connection['entry_calls']} == {'make', 'observe'}
    assert connection['import_bindings'] and connection['module_bindings']
    assert connection['max_internal_call_depth'] == 2


def test_imported_harness_keeps_nested_forwarder_and_cross_module_api_leaf():
    files = {
        '/pkg/src/lib.rs': '''mod engine;
mod checks;
use crate::engine::Machine;
pub struct Action(&'static str);
impl Action { pub fn text(source: &'static str) -> Self { Self(source) } }
pub fn consume(actions: &[Action]) { consume_with(actions, &mut Machine); }
fn consume_with(actions: &[Action], engine: &mut Machine) {
    fn forward(engine: &mut Machine, source: &str) { engine.eval(source); }
    for action in actions { forward(engine, action.0); }
}
''',
        '/pkg/src/engine.rs': '''pub struct Machine;
impl Machine { pub fn eval(&mut self, source: &str) { internal(source); } }
fn internal(source: &str) { panic!("beyond public boundary"); }
''',
        '/pkg/src/checks.rs': '''use crate::{consume, Action};
#[test]
fn check() { consume(&[Action::text(opaque! { "actual input" })]); }
''',
    }
    programs, sources, submitted = fixture(files, '/pkg/src/checks.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    text = part_text(result['programs'][0], sources, '/pkg/src/lib.rs')
    assert 'fn consume_with' in text and 'fn forward' in text and 'engine.eval(source)' in text
    assert 'impl Action' in text
    assert 'actual input' in result['programs'][0]['text']
    assert not any(p['source'] == '/pkg/src/engine.rs' for p in result['programs'][0]['parts'])
    assert any(e['definition']['name'] == 'eval' for e in result['connections'][0]['public_leaf_calls'])
    constructor = next(e for e in result['connections'][0]['entry_calls'] if e['definition']['name'] == 'text')
    assert constructor['ports']['bindings'][0]['macro_opaque_input']
    assert constructor['ports']['bindings'][0]['slot'] == 0
    assert constructor['definition']['id']
    assert 'beyond public boundary' not in text


def test_local_receiver_shadow_does_not_bind_outer_nominal_type():
    files = {
        '/pkg/tests/suite.rs': '''mod support; use crate::support::Fixture;
#[test]
fn check() {
    let item = Fixture::new();
    { let item = unknown(); item.missing(); }
    item.read();
}
''',
        '/pkg/tests/support.rs': '''pub struct Fixture;
impl Fixture {
    pub fn new() -> Self { Self }
    pub fn read(&self) {}
    pub fn missing(&self) { panic!("shadowed receiver"); }
}
''',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    text = part_text(result['programs'][0], sources, '/pkg/tests/support.rs')
    assert 'fn read' in text and 'fn missing' not in text
    assert any(r['reason'] == 'member_definition_not_bound' and r['method'] == 'missing'
               for r in result['unresolved'])


def test_ambiguous_import_and_method_are_not_guessed():
    for ambiguous in ('imports', 'method'):
        files = {
            '/pkg/tests/suite.rs': 'mod a; mod b; use crate::a::Thing;\n'
                + ('use crate::b::Thing;\n' if ambiguous == 'imports' else '')
                + '#[test]\nfn check() { Thing::make(); }',
            '/pkg/tests/a.rs': 'pub struct Thing; impl Thing { pub fn make() -> Self { Self } }'
                + ('impl Thing { pub fn make() -> Self { Self } }' if ambiguous == 'method' else ''),
            '/pkg/tests/b.rs': 'pub struct Thing; impl Thing { pub fn make() -> Self { Self } }',
        }
        programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
        result = link_rust_program_sources(programs, sources, submitted)
        assert not result['connections']
        assert result['programs'] == programs
        assert any(row.get('reason') == ('ambiguous_import_alias' if ambiguous == 'imports' else 'ambiguous_definition')
                   for row in result['unresolved'])


def test_local_callable_shadow_does_not_resolve_imported_function():
    files = {
        '/pkg/tests/suite.rs': '''mod support; use crate::support::consume;
#[test]
fn check() { let consume = || 2; consume(); }
''',
        '/pkg/tests/support.rs': 'pub fn consume() { panic!("wrong function"); }',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    assert not result['connections']


def test_entry_version_remains_exact_and_dependency_uses_submitted_version():
    files = {
        '/pkg/tests/suite.rs': 'mod support; use crate::support::consume;\nfn check() { consume("old entry"); }',
        '/pkg/tests/support.rs': 'pub fn consume(source: &str) { println!("submitted helper"); }',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    old = 'pub fn consume(source: &str) { panic!("old helper"); }'
    sources['old_helper'] = {'path': '/pkg/tests/support.rs', 'text': old,
                             'sha256': hashlib.sha256(old.encode()).hexdigest()}
    result = link_rust_program_sources(programs, sources, submitted)
    assert result['programs'][0]['source'] == '/pkg/tests/suite.rs'
    assert 'old entry' in result['programs'][0]['text']
    text = part_text(result['programs'][0], sources, '/pkg/tests/support.rs')
    assert 'submitted helper' in text and 'old helper' not in text


def test_inline_reexport_glob_keeps_type_binding_and_public_leaf_receipts():
    files = {
        '/pkg/src/lib.rs': '''mod engine; mod checks;
pub mod prelude { pub use crate::engine::Machine; }
pub use prelude::*;
pub fn consume(machine: &mut Machine, input: &str) { machine.eval(input); }
''',
        '/pkg/src/engine.rs': 'pub struct Machine; impl Machine { pub fn eval(&mut self, input: &str) {} }',
        '/pkg/src/checks.rs': 'use crate::{consume, Machine}; fn check() { consume(&mut Machine, "input"); }',
    }
    programs, sources, submitted = fixture(files, '/pkg/src/checks.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    connection = result['connections'][0]
    leaf = next(e for e in connection['public_leaf_calls'] if e['definition']['name'] == 'eval')
    assert len(leaf['receiver_type_evidence']) >= 2
    text = part_text(result['programs'][0], sources, '/pkg/src/lib.rs')
    assert 'pub mod prelude {' in text and 'pub use crate::engine::Machine;' in text
    assert not _parser('.rs').parse(text.encode()).root_node.has_error


def test_local_import_shadow_is_reported_without_binding_wrong_constructor():
    files = {
        '/pkg/tests/suite.rs': '''mod a; mod b; use crate::a::Thing;
fn check() { use crate::b::Thing; Thing::make(); }
''',
        '/pkg/tests/a.rs': 'pub struct Thing; impl Thing { pub fn make() -> Self { Self } }',
        '/pkg/tests/b.rs': 'pub struct Thing; impl Thing { pub fn make() -> Self { Self } }',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    assert not result['connections']
    assert any(r.get('reason') == 'local_import_shadows_file_alias' for r in result['unresolved'])


def test_nested_glob_import_and_explicit_self_argument_keep_formal_slots():
    files = {
        '/pkg/tests/suite.rs': '''mod support; use crate::{support::*};
fn check() { Fixture::observe(&Fixture, "input"); }
''',
        '/pkg/tests/support.rs': 'pub struct Fixture; impl Fixture { pub fn observe(&self, input: &str) {} }',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    edge = result['connections'][0]['entry_calls'][0]
    assert [(b['slot'], b['argument_position']) for b in edge['ports']['bindings']] == [('receiver', 0), (0, 1)]
    assert edge['ports']['same_arity']


def test_serialized_edge_references_keep_their_shared_owner_and_skip_comments():
    files = {
        '/pkg/tests/suite.rs': '''mod support; use crate::support::Fixture;
fn check(item: Fixture) { let unused=|| { item.observe(/* input */ "value"); }; }
''',
        '/pkg/tests/support.rs': 'pub struct Fixture; impl Fixture { pub fn observe(&self, /* formal */ input: &str) {} }',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = json.loads(json.dumps(link_rust_program_sources(programs, sources, submitted)))
    edge, = result['connections'][0]['entry_calls']
    summary = result['definition_summaries'][edge['caller']]
    activation = edge['activation']
    assert activation['definition'] == summary['definition']['id']
    assert summary['control']['frames'][activation['frame']]['kind'] == 'callable'
    assert summary['control']['unsupported'][activation['unsupported'][0]]['reason'] == 'invocation_not_established'
    assert edge['ports']['same_arity']
    explicit = next(binding for binding in edge['ports']['bindings'] if binding['slot'] == 0)
    argument = explicit['argument']
    assert sources[argument['source']]['text'][argument['start']:argument['end']] == '"value"'
    receiver = next(binding for binding in edge['ports']['bindings'] if binding['slot'] == 'receiver')
    binding = receiver['argument_reference']['bindings'][0]['binding']
    assert summary['bindings'][binding]['kind'] == 'formal'
    assert 'control' not in edge


def test_other_compilation_unit_cannot_supply_an_external_receiver_method():
    files = {
        '/pkg/tests/suite.rs': 'use external::Thing; fn check(value: Thing) { value.observe(); }',
        '/separate/src/lib.rs': 'impl external::Thing { pub fn observe(&self) {} }',
    }
    programs, sources, submitted = fixture(files, '/pkg/tests/suite.rs')
    result = link_rust_program_sources(programs, sources, submitted)
    assert not result['connections']
    assert any(r.get('reason') == 'member_definition_not_bound' for r in result['unresolved'])
    assert result['index_stats']['typed_file_visits'] == 1


def test_historical_overlay_reuses_unchanged_syntax_without_reusing_source_identity():
    files = {
        '/pkg/src/lib.rs': 'mod first; mod second; pub fn consume(value: &str) {}',
        '/pkg/src/first.rs': 'use crate::consume; fn check() { consume("first"); }',
        '/pkg/src/second.rs': 'use crate::consume; fn check() { consume("second"); }',
    }
    first, sources, submitted = fixture(files, '/pkg/src/first.rs')
    second, _, _ = fixture(files, '/pkg/src/second.rs')
    old_text = files['/pkg/src/first.rs'].replace('"first"', '"historical"')
    old_files = {**files, '/pkg/src/first.rs': old_text}
    old, _, _ = fixture(old_files, '/pkg/src/first.rs')
    old[0].update({'id': 'old-entry', 'source': 'historical'})
    sources['historical'] = {'path': '/pkg/src/first.rs', 'text': old_text,
                             'sha256': hashlib.sha256(old_text.encode()).hexdigest()}
    result = link_rust_program_sources([*first, *second, *old], sources, submitted)
    assert result['index_stats'] == {'source_views': 2, 'index_contexts': 2,
                                     'typed_file_visits': 6, 'parsed_file_versions': 4}
    assert len(result['connections']) == 3
    assert result['programs'][-1]['source'] == 'historical'
    assert 'historical' in result['programs'][-1]['text']
