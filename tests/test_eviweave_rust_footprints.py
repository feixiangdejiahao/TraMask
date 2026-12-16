import hashlib
import shutil
import subprocess

import pytest
from eviweave.rust_footprints import RustFootprints, imports, source_footprints


def fixture(rename=False, ambiguous=False, configured_target=False):
    files = {
        'tree': '''use std::{cell::Cell, ops::Deref};
pub struct Core { pub link: Cell<Option<usize>> }
pub type Handle = Core;
pub struct Wrapper(pub Handle);
impl Deref for Wrapper { type Target = Handle; fn deref(&self) -> &Self::Target { &self.0 } }
impl Core {
    pub fn parent(&self) -> Option<usize> { self.link.get() }
    pub fn erase(&self) { self.link.take(); }
}
pub struct Unrelated { pub decoy: Cell<Option<usize>> }
impl Unrelated { pub fn erase(&self) { self.decoy.take(); } }
pub trait Walker { fn start(&self, n: &Wrapper) { self.enter(n); } fn enter(&self, n: &Wrapper); }
''',
        'tasks/mod': '''use crate::tree::Wrapper;
macro_rules! records {
    ($($name:ident: $job:ident,)+) => {
        $(mod $name;)+
        $(pub use self::$name::$job;)+
        #[derive(Deserialize)]
        pub struct Config { $(pub $name: Option<$job>),+ }
        impl Config { fn run(&self, n: &Wrapper) {
            $(if let Some(worker) = self.$name.as_ref() { worker.start(n); })+
        } }
    };
}
records! { filter: Consumer, }
''',
        'tasks/filter': '''use crate::tree::{Wrapper, Walker};
pub struct Consumer;
impl Walker for Consumer { fn enter(&self, n: &Wrapper) { n.erase(); } }
''',
        'target': '''use crate::tree::Wrapper;
pub fn inspect(n: &Wrapper) { n.parent(); }
''',
    }
    if ambiguous:
        files['tree'] += 'impl Core { pub fn erase(&self) { self.link.set(None); } }\n'
    if rename:
        files = {key: text.replace('Core', 'TreeCore').replace('Wrapper', 'Carrier').replace('link', 'edge')
                 for key, text in files.items()}
    target = 'target'
    if configured_target:
        files['tasks/mod'] = files['tasks/mod'].replace('filter: Consumer,', 'filter: Consumer, measure: Reader,')
        files['tasks/measure'] = '''use crate::tree::{Wrapper, Walker};
pub struct Reader;
impl Walker for Reader { fn enter(&self, n: &Wrapper) { n.parent(); } }
'''
        target = 'tasks/measure'
    sources = {key: {'path': '/synthetic/toy/src/' + key + '.rs', 'text': value,
                     'sha256': hashlib.sha256(value.encode()).hexdigest()}
               for key, value in files.items()}
    raw = files[target].encode()
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    path = 'src/' + target + '.rs'
    patch = (f'diff --git a/{path} b/{path}\nindex 0000000..' + blob + '\n'
             f'--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,3 @@\n' +
             '\n'.join('+' + line for line in files[target].splitlines()))
    return source_footprints(sources, patch)


@pytest.mark.parametrize('comment', ['/* neutral comment */', '/* 多字节 /* nested */ comment */', '// comment\n'])
def test_macro_parser_comments_preserve_binding_and_original_receipts(comment):
    source = '''macro_rules! records {
    ($($slot:ident: $kind:ident,)+) => {
        $(mod $slot;)+ $(pub use self::$slot::$kind;)+
        #[derive(Deserialize)]
        pub struct Options { $(pub $slot: Option<$kind>),+ }
        impl Options { fn fire(&self) {
            $(if let Some(job) = self.$slot.as_ref() { job.visit(); })+
        } }
    };
}
records! { alpha: Visitor, }
'''
    def extract(text):
        implementation = 'pub struct Visitor; impl Visitor { pub fn visit(&self) {} }'
        index = RustFootprints({'macro': {'path': '/synthetic/toy/src/options.rs', 'text': text,
                               'sha256': hashlib.sha256(text.encode()).hexdigest()},
                               'worker': {'path': '/synthetic/toy/src/options/alpha.rs', 'text': implementation,
                                          'sha256': hashlib.sha256(implementation.encode()).hexdigest()}}, '')
        assert not index.files['macro']['root'].has_error
        rows = index.config_bindings()
        assert not index.issues
        return rows[0]
    before = extract(source)
    changed = source.replace('pub struct', 'pub ' + comment + ' struct')
    after = extract(changed)
    for key in ('configuration_key', 'record', 'field', 'type', 'dispatch_methods'):
        assert before[key] == after[key]
    raw = changed.encode()
    assert raw[after['binding']['start']:after['binding']['end']] == b'alpha'
    type_receipt = after['binding']['type_receipt']
    assert raw[type_receipt['start']:type_receipt['end']] == b'Visitor'
    assert comment.encode() in raw[after['schema']['start']:after['schema']['end']]


@pytest.mark.parametrize('body, expected', [
    ('{ let b = A { flag: Cell::new(0) }; } b.flag.get();', {'app.B.flag'}),
    ('{ let b = A { flag: Cell::new(0) }; b.flag.get(); } b.flag.get();', {'app.A.flag', 'app.B.flag'}),
    ('if let Some(b) = Some(A { flag: Cell::new(0) }) { b.flag.get(); } else { b.flag.get(); }',
     {'app.A.flag', 'app.B.flag'}),
    ('for b in values { b.flag.get(); } b.flag.get();', {'app.A.flag', 'app.B.flag'}),
    ('let read = |b: &A| b.flag.get(); b.flag.get();', {'app.A.flag', 'app.B.flag'}),
])
def test_rust_lexical_scopes_restore_outer_receiver_and_preserve_inner_reads(body, expected):
    text = ('use std::cell::Cell; struct A { flag: Cell<u8> } struct B { flag: Cell<u8> } '
            'fn inspect(b: &B, values: Vec<A>) { ' + body + ' }')
    index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                 'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
    assert not index.issues
    key = next(key for key, row in index.functions.items() if row['name'] == 'inspect')
    result = index.function_effects(key)
    assert set(result['reads']) == expected
    for event in result['events']:
        if 'read' not in event['modes']:
            continue
        access = event['access']
        assert text.encode()[access['start']:access['end']] == b'b.flag.get()'
        assert event['field_definition']['field_owner'] == event['field'].removesuffix('.flag')


@pytest.mark.parametrize('value_type,pattern,read', [
    ('&A', 'b', 'b.flag.get()'),
    ('&A', 'ref b', 'b.flag.get()'),
    ('&A', 'b @ _', 'b.flag.get()'),
    ('Option<&A>', 'Some(b)', 'b.flag.get()'),
    ('Option<&A>', 'Some(b) if b.flag.get() > 0', 'b.flag.get()'),
    ('Option<&A>', 'b', 'b.unwrap().flag.get()'),
])
def test_match_pattern_binds_before_guard_and_body_and_restores_outer_type(value_type, pattern, read):
    text = ('use std::cell::Cell; struct A { flag: Cell<u8> } struct B { flag: Cell<u8> } '
            f'fn inspect(b: &B, value: {value_type}) {{ '
            f'match value {{ {pattern} => {{ {read}; }}, _ => {{}} }}; b.flag.get(); }}')
    index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                 'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
    assert not index.issues
    key = next(key for key, entry in index.functions.items() if entry['name'] == 'inspect')
    result = index.function_effects(key)
    assert set(result['reads']) == {'app.A.flag', 'app.B.flag'}
    inner = [event['access'] for event in result['events'] if event['field'] == 'app.A.flag']
    outer, = [event['access'] for event in result['events'] if event['field'] == 'app.B.flag']
    assert all(text.encode()[access['start']:access['end']].decode() == read for access in inner)
    assert text.encode()[outer['start']:outer['end']] == b'b.flag.get()'
    assert all(access['end'] < outer['start'] for access in inner)


def test_unresolved_match_destructuring_shadows_outer_receiver_instead_of_guessing():
    rows = []
    for binder in ('b', 'renamed'):
        text = ('use std::cell::Cell; struct A { flag: Cell<u8> } struct B { flag: Cell<u8> } '
                f'fn inspect(b: &B, value: (&A,)) {{ match value {{ ({binder},) => '
                f'{{ {binder}.flag.get(); }} }} }}')
        index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                     'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
        assert not index.issues
        key = next(key for key, entry in index.functions.items() if entry['name'] == 'inspect')
        result = index.function_effects(key)
        assert not result['reads']
        assert any(row['reason'] == 'member_definition_not_bound' and row['method'] == 'get'
                   for row in result['unresolved'])
        rows.append(result['reads'])
    assert rows[0] == rows[1]


@pytest.mark.skipif(shutil.which('rustc') is None, reason='rustc is required for the execution comparison')
def test_match_binding_rename_agrees_with_real_rust_reads(tmp_path):
    for binder in ('b', 'renamed'):
        text = ('use std::cell::Cell;\nstruct A { flag: Cell<u8> }\nstruct B { flag: Cell<u8> }\n'
                f'fn inspect(b: &B, a: &A) -> u8 {{ match a {{ {binder} => {binder}.flag.get() }} }}\n'
                'fn main() { let a=A { flag:Cell::new(7) }; let b=B { flag:Cell::new(2) }; '
                'println!("{}", inspect(&b, &a)); }\n')
        path, binary = tmp_path / (binder + '.rs'), tmp_path / binder
        path.write_text(text)
        subprocess.run(['rustc', '--edition=2021', str(path), '-o', str(binary)],
                       check=True, capture_output=True, text=True)
        executed = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
        assert executed.stdout == '7\n'
        index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                     'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
        key = next(key for key, entry in index.functions.items() if entry['name'] == 'inspect')
        result = index.function_effects(key)
        assert set(result['reads']) == {'app.A.flag'}


@pytest.mark.parametrize('text', [
    'fn f(){ let a = ; }', 'fn f( {',
    'use std::cell::Cell; struct A { flag: Cell<u8> } '
    'impl A { fn inspect(&self) { self.flag.get(); let a = ; } }',
])
def test_rust_parse_errors_preserve_source_identity_without_partial_function_facts(text):
    source = {'path': '/app/src/broken.rs', 'text': text,
              'sha256': hashlib.sha256(text.encode()).hexdigest()}
    index = RustFootprints({'broken': source}, '')
    assert not index.functions
    assert index.issues
    for issue in index.issues:
        assert (issue['source'], issue['path'], issue['sha256'], issue['kind']) == (
            'broken', source['path'], source['sha256'], 'source_parse_error')
        assert 0 <= issue['start'] <= issue['end'] <= len(text.encode())
        assert issue['syntax_kind'] == 'ERROR' or issue['missing']
    result = source_footprints({'broken': source}, '')
    assert not result['target_entry_definitions'] and not result['consumers']
    assert not result['target_footprint']['reads']
    assert result['source_binding_issues'] == index.issues


def test_broken_member_is_isolated_from_independent_methods_and_types():
    text = ('use std::cell::Cell; struct A { flag: Cell<u8> } impl A { '
            'fn read(&self) { self.flag.get(); } '
            'fn broken(&self) { self.flag.replace(1); let a = ; } '
            'fn write(&self) { self.flag.set(0); } '
            'fn dispatch(&self) { self.broken(); } } '
            'fn external(a: &A) { a.flag.get(); }')
    source = {'path': '/app/src/lib.rs', 'text': text,
              'sha256': hashlib.sha256(text.encode()).hexdigest()}
    index = RustFootprints({'s': source}, '')
    keys = {row['name']: key for key, row in index.functions.items()}
    assert set(keys) == {'read', 'write', 'dispatch', 'external'}
    assert set(index.function_effects(keys['read'])['reads']) == {'app.A.flag'}
    assert set(index.function_effects(keys['write'])['writes']) == {'app.A.flag'}
    assert set(index.function_effects(keys['external'])['reads']) == {'app.A.flag'}
    dispatch = index.function_effects(keys['dispatch'])
    assert not dispatch['reads'] and not dispatch['writes'] and not dispatch['edges']
    assert dispatch['unresolved'][0]['reason'] == 'member_definition_not_bound'
    issue, = index.issues
    excluded = issue['isolated_declaration']
    assert text.encode()[excluded['start']:excluded['end']].startswith(b'fn broken(')
    assert text.encode()[issue['start']:issue['end']] == b'='


@pytest.mark.parametrize('broken', [
    'impl Bad< { fn apparently_good(){ } }',
    'impl A { fn apparently_good(){ }',
])
def test_broken_owner_interface_or_delimiter_cannot_admit_nested_methods(broken):
    source = {'path': '/app/src/lib.rs', 'text': broken,
              'sha256': hashlib.sha256(broken.encode()).hexdigest()}
    index = RustFootprints({'s': source}, '')
    assert index.issues
    assert not index.functions


def test_valid_trait_member_keeps_owner_when_another_signature_is_broken():
    text = 'pub trait Visitor { fn good(&self); fn broken( ; fn another(&self); }'
    index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                 'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
    assert index.issues
    assert {(row['name'], row['owner']) for row in index.functions.values()} == {
        ('good', 'app.Visitor'), ('another', 'app.Visitor')}


@pytest.mark.parametrize('use, name, expected', [
    ('use quote::{quote, ToTokens};', 'quote::ToTokens', 'quote.ToTokens'),
    ('use quote::{quote, ToTokens};', 'ToTokens', 'quote.ToTokens'),
    ('use quote::{quote, ToTokens};', 'quote', 'quote.quote'),
    ('use external;', 'external::Trait', 'external.Trait'),
    ('use external as renamed;', 'renamed::Trait', 'external.Trait'),
    ('use external::{self, Trait};', 'external::Trait', 'external.Trait'),
    ('use std::fmt::{self, Display};', 'fmt::Formatter', 'std.fmt.Formatter'),
    ('use std::fmt::{self, Display};', 'self::Local', 'app.one.two.Local'),
    ('use std::fmt::{self as format, Display as Show};', 'Show', 'std.fmt.Display'),
    ('use std::fmt::{self as format}; use format::Display as Show;', 'Show', 'std.fmt.Display'),
    ('use crate::types::Record as Alias;', 'Alias', 'app.types.Record'),
    ('use self::Record as Alias;', 'Alias', 'app.one.two.Record'),
    ('use super::super::Record as Alias;', 'Alias', 'app.Record'),
    ('use ::external::Trait as Alias;', 'Alias', 'external.Trait'),
])
def test_use_paths_keep_origin_namespace_and_resolve_parent_imports_and_aliases(use, name, expected):
    source = {'path': '/app/src/one/two.rs', 'text': use,
              'sha256': hashlib.sha256(use.encode()).hexdigest()}
    index = RustFootprints({'s': source}, '')
    assert not index.issues
    assert index.canonical('s', name) == expected
    assert 'self' not in imports(use.encode(), index.files['s']['root'])


def test_same_spelling_macro_import_does_not_rewrite_external_trait_owner():
    text = ('use quote::{quote, ToTokens}; struct Local; '
            'impl quote::ToTokens for Local { fn emit(&self) {} }')
    index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                 'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
    assert not index.issues
    assert index.impl_traits['app.Local'] == {'quote.ToTokens'}
    entry, = index.functions.values()
    assert entry['trait'] == 'quote.ToTokens'


def test_true_import_alias_cycle_is_named_unresolved_source_evidence():
    text = 'use Beta as Alpha; use Alpha as Beta;'
    index = RustFootprints({'s': {'path': '/app/src/lib.rs', 'text': text,
                                 'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')
    assert index.canonical('s', 'Alpha') == '?'
    issue, = index.issues
    assert issue['kind'] == 'import_binding_cycle'
    assert issue['source'] == 's'
    assert issue['aliases'] == ('Alpha', 'Beta', 'Alpha')



@pytest.mark.parametrize('renamed', [False, True])
def test_field_overlap_follows_types_alias_and_deref_not_method_spelling(renamed):
    result = fixture(rename=renamed)
    assert len(result['consumers']) == 1
    row = result['consumers'][0]
    expected = 'toy.tree.TreeCore.edge' if renamed else 'toy.tree.Core.link'
    assert row['target_read_consumer_write_overlap'] == [expected]
    assert not any('decoy' in key for key in row['footprint']['writes'])
    assert any(edge['receiver_type_evidence'] for identity in row['footprint']['definitions']
               for edge in result['definition_summaries'][identity]['edges'])
    events = result['events']
    assert all(events[identity]['primitive_type'] == 'std.cell.Cell'
               for identity in row['footprint']['writes'][expected])


def test_ambiguous_method_is_retained_as_unresolved_instead_of_expanded():
    result = fixture(ambiguous=True)
    row = result['consumers'][0]
    assert not row['target_read_consumer_write_overlap']
    assert any(issue['reason'] == 'ambiguous_definition' and len(issue['candidates']) == 2
               for identity in row['footprint']['definitions']
               for issue in result['definition_summaries'][identity]['unresolved'])


def test_program_effects_bind_actual_configuration_to_changed_reader_and_typed_writer():
    from eviweave.program_search import program_profile
    from eviweave.program_ranking import (public_guidance, prepare_program_guidance,
                                         prepare_effect_guidance, pair_effect_guidance)
    programs = [{'name': 'probe', 'path': 'probe.js', 'text': text} for text in (
        'run(\'{"measure":{}}\');', 'run(\'{"filter":true}\');',
        'const unused=\'{"filter":true}\'; run(\'{"measure":{}}\');',
        'run(\'{"filter":false}\');')]
    guidance = public_guidance('Preserve tree relationships.', '')
    prepared, _ = prepare_program_guidance(programs, [program_profile(p) for p in programs], guidance)
    effects = prepare_effect_guidance(prepared, fixture(configured_target=True), guidance)
    a, b, unused, disabled = effects['programs']
    assert effects['targets'] == {'measure'}
    result = pair_effect_guidance(a, b, effects, collect_evidence=True)
    assert {key[3] for key in result['cells']} == {'toy.tree.Core.link'}
    assert result['matches'][0]['B_inputs'][0]['literal_ranges']
    assert not pair_effect_guidance(a, unused, effects)['cells']
    assert not pair_effect_guidance(a, disabled, effects)['cells']
    assert not pair_effect_guidance(b, a, effects)['cells']


@pytest.mark.parametrize('observer', ['inspect', 'audit_output'])
def test_configuration_fact_stays_with_its_source_consumer_not_result_observer(observer):
    from eviweave.program_search import program_profile
    from eviweave.program_ranking import public_guidance, prepare_effect_guidance
    from eviweave.uniform_search import prepare_port_sources

    program = {'name': 'probe', 'path': 'probe.js', 'text':
               'const result=run(\'{"measure":{}}\'); '
               + observer + '(result); '
               + observer + '(\'{"filter":true}\');'}
    guidance = public_guidance('The `run` operation preserves relationships.', '')
    analysis = program_profile(program)
    prepared = prepare_port_sources([program], [analysis], guidance)
    effects = prepare_effect_guidance(prepared, fixture(configured_target=True), guidance)
    measure, = effects['programs'][0]['measure']
    assert measure['api'] == 'run'
    independently_supplied, = effects['programs'][0]['filter']
    assert independently_supplied['api'] == observer
    start, end = independently_supplied['literal_ranges'][0]
    assert program['text'][start:end] == '\'{"filter":true}\''
