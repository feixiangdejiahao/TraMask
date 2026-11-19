import hashlib

import pytest

from eviweave.anchors import _parser
from eviweave.rust_footprints import RustFootprints, _macro_projection, source_footprints


def dispatch_sources(configuration, *, start='self.step(node);'):
    texts = {
        'config': 'use crate::worker::{Alias, Unit};\n' + configuration,
        'worker': '''use crate::tree::Node;
pub struct Unit;
pub type Alias = Unit;
pub type Maybe = Option<Alias>;
pub trait Worker {
    fn run(&self, node: &Node) { START }
    fn step(&self, node: &Node);
    fn unused(&self, node: &Node) {}
}
impl Worker for Unit {
    fn step(&self, node: &Node) { node.link.set(None); }
    fn unused(&self, node: &Node) { node.decoy.set(None); }
}
'''.replace('START', start),
        'tree': '''use std::cell::Cell;
pub struct Node { pub link: Cell<Option<usize>>, pub decoy: Cell<Option<usize>> }
''',
        'target': 'use crate::tree::Node;\npub fn inspect(node: &Node) { node.link.get(); }\n',
    }
    sources = {name: {'path': '/app/src/' + name + '.rs', 'text': text,
                       'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for name, text in texts.items()}
    raw = texts['target'].encode()
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    patch = ('diff --git a/src/target.rs b/src/target.rs\nindex 0000000..' + blob +
             '\n--- a/src/target.rs\n+++ b/src/target.rs\n@@ -0,0 +1,2 @@\n' +
             '\n'.join('+' + line for line in texts['target'].splitlines()))
    return sources, patch


MACRO = '''macro_rules! options {
    ($record:ident; $($field:ident : $kind:ty),+ $(,)?) => {
        #[derive(serde::Deserialize)]
        #[serde(rename_all = "camelCase")]
        struct $record { $($field: $kind,)+ }
        impl $record { fn drive(&self, node: &crate::tree::Node) {
            $(if let Some(value) = self.$field.as_ref() { value.run(node); })+
        } }
    };
}
options!(Options; work_item: Option<Alias>, backup: Option<Unit>,);
'''

EXPANDED = '''#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct Options { work_item: Option<Alias>, backup: Option<Unit> }
impl Options { fn drive(&self, node: &crate::tree::Node) {
    if let Some(value) = self.work_item.as_ref() { value.run(node); }
    if let Some(value) = self.backup.as_ref() { value.run(node); }
} }
'''


def test_macro_and_handwritten_fields_share_typed_dispatch_without_module_layout_template():
    results = []
    for text in [MACRO, EXPANDED]:
        sources, patch = dispatch_sources(text)
        result = source_footprints(sources, patch)
        assert not result['source_binding_issues']
        rows = result['consumers']
        assert {row['configuration_key'] for row in rows} == {'workItem', 'backup'}
        assert {row['type'] for row in rows} == {'app.worker.Unit'}
        for row in rows:
            assert row['dispatch_methods'] == ['run']
            assert row['target_read_consumer_write_overlap'] == ['app.tree.Node.link']
            assert set(row['footprint']['writes']) == {'app.tree.Node.link'}
            assert not any(item['name'] == 'unused' for item in row['entry_definitions'])
            binding = row['binding']
            raw = sources[binding['source']]['text'].encode()
            assert raw[binding['start']:binding['end']].decode() == row['field']
            assert row['dispatch_calls']
        results.append([(row['configuration_key'], row['type'], row['dispatch_methods'],
                         row['target_read_consumer_write_overlap'], sorted(row['footprint']['writes']))
                        for row in rows])
    assert results[0] == results[1]


def test_configuration_footprints_share_definition_and_event_tables():
    result = source_footprints(*dispatch_sources(EXPANDED))
    first, second = result['consumers']
    assert first['footprint']['events'] == second['footprint']['events']
    assert first['footprint']['definitions'] == second['footprint']['definitions']
    for consumer in result['consumers']:
        footprint = consumer['footprint']
        assert 'summaries' not in footprint and 'edges' not in footprint
        for identity in footprint['events']:
            event = result['events'][identity]
            summary = result['definition_summaries'][event['definition']]
            assert identity in summary['events']
            assert event['activation']['definition'] == summary['definition']['id']
    assert len(result['events']) == 2  # one target read and one shared worker write


@pytest.mark.parametrize('body, expected_frame', [
    ('if node.link.get().is_some() { self.step(node); }', 0),
    ('let unused=|| { self.step(node); };', 1),
])
def test_concrete_trait_dispatch_keeps_caller_guard_and_does_not_make_callee_a_root(body, expected_frame):
    result = source_footprints(*dispatch_sources(EXPANDED, start=body))
    for consumer in result['consumers']:
        roots = consumer['footprint']['roots']
        assert [result['definition_summaries'][key]['definition']['name'] for key in roots] == ['run']
        edge, = consumer['dispatch_overrides']
        assert edge['definition']['name'] == 'step'
        assert edge['definition']['id'] not in roots
        summary = result['definition_summaries'][edge['caller']]
        activation = edge['activation']
        assert activation['frame'] == expected_frame
        if expected_frame == 0:
            assert summary['control']['dag'][activation['activation_ref']]['kind'] == 'predicate'
        else:
            assert activation['unsupported']
            assert summary['control']['dag'][activation['activation_ref']]['kind'] == 'unknown'
        for binding in edge['ports']['bindings']:
            assert all(use['binding'] in summary['bindings'] for use in binding['argument_reference']['bindings'])


def test_type_alias_and_deserialization_rename_bind_the_actual_field():
    text = '''use crate::worker::Maybe;
#[derive(serde::Deserialize)]
#[serde(rename_all = "kebab-case")]
struct Options {
    #[serde(rename(serialize = "output", deserialize = "input"))]
    work_item: Maybe,
    backup_item: Unit,
    #[serde(skip)] ignored: Unit,
}
impl Options { fn drive(&self, node: &crate::tree::Node) {
    if let Some(value) = self.work_item.as_ref() { value.run(node); }
    self.backup_item.run(node);
    self.ignored.run(node);
} }
'''
    result = source_footprints(*dispatch_sources(text))
    assert not result['source_binding_issues']
    assert {row['configuration_key']: row['type'] for row in result['consumers']} == {
        'input': 'app.worker.Unit', 'backup-item': 'app.worker.Unit'}
    assert all(row['target_read_consumer_write_overlap'] == ['app.tree.Node.link']
               for row in result['consumers'])


def test_trait_method_without_a_call_cannot_activate_unrelated_implementation_methods():
    result = source_footprints(*dispatch_sources(EXPANDED, start=''))
    assert len(result['consumers']) == 2
    for row in result['consumers']:
        assert row['dispatch_methods'] == ['run']
        assert [entry['name'] for entry in row['entry_definitions']] == ['run']
        assert not row['footprint']['writes']
        assert not row['target_read_consumer_write_overlap']


@pytest.mark.parametrize('prelude, expected', [
    ('{ let active = other; active.run(node); }', {'workItem'}),
    ('{ active = other; }', set()),
    ('if flag { active = other; }', set()),
])
def test_dispatch_aliases_respect_shadowing_and_outer_reassignments(prelude, expected):
    text = '''#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct Options { work_item: Option<Alias> }
impl Options { fn drive(&self, node: &crate::tree::Node, other: &Unit, flag: bool) {
    let mut active = self.work_item.as_ref().unwrap();
    PRELUDE
    active.run(node);
} }
'''.replace('PRELUDE', prelude)
    result = source_footprints(*dispatch_sources(text))
    assert {row['configuration_key'] for row in result['consumers']} == expected


def test_doc_string_is_not_a_serde_configuration_contract():
    text = '''#[doc = "serde(rename_all = camelCase)"]
struct Options { work_item: Unit }
impl Options { fn drive(&self, node: &crate::tree::Node) { self.work_item.run(node); } }
'''
    assert not source_footprints(*dispatch_sources(text))['consumers']


@pytest.mark.parametrize('literal, expected', [
    ('r#"skip"#', 'skip'), ('"work\\u{49}tem"', 'workItem'), ('""', ''),
])
def test_serde_literals_keep_decoded_key_identity(literal, expected):
    text = '''#[derive(serde::Deserialize)]
struct Options { #[serde(rename = LITERAL)] field: core::option::Option<Unit> }
impl Options { fn drive(&self, node: &crate::tree::Node) {
    if let Some(value) = self.field.as_ref() { value.run(node); }
} }
'''.replace('LITERAL', literal)
    result = source_footprints(*dispatch_sources(text))
    assert not result['source_binding_issues']
    row, = result['consumers']
    assert row['configuration_key'] == expected
    assert row['target_read_consumer_write_overlap'] == ['app.tree.Node.link']


def test_unsupported_macro_matcher_is_named_source_evidence():
    text = '''macro_rules! record { ($value:expr) => { struct Options { value: Unit } }; }
record!(1 + 2);
'''
    sources, patch = dispatch_sources(text)
    index = RustFootprints(sources, patch)
    assert not index.config_bindings()
    issue, = index.issues
    assert issue['kind'] == 'declarative_macro_pattern_not_supported'
    assert sources['config']['text'].encode()[issue['start']:issue['end']] == b'record!(1 + 2)'


def macro_projection(text):
    raw = text.encode()
    root = _parser('.rs').parse(raw).root_node
    assert not root.has_error
    projected, segments, expansions, unresolved = _macro_projection(raw, root)
    assert all(projected[a:b] == raw[c:d] for a, b, c, d in segments)
    return projected, expansions, unresolved


def test_macro_definition_must_precede_the_textual_invocation():
    text = '''make! {Before}
macro_rules! make { ($name:ident) => { struct $name; }; }
make! {After}
'''
    projected, expansions, unresolved = macro_projection(text)
    assert [projected[start:end].strip() for start, end, _, _ in expansions] == [b'struct After;']
    invocation, reason = unresolved[0]
    assert len(unresolved) == 1 and reason == 'declarative_macro_not_yet_visible'
    assert text.encode()[invocation.start_byte:invocation.end_byte] == b'make! {Before}'


def test_macro_redefinition_only_changes_later_invocations():
    text = '''macro_rules! make { () => { struct First; }; }
make! {}
macro_rules! make { () => { struct Second; }; }
make! {}
'''
    projected, expansions, unresolved = macro_projection(text)
    assert not unresolved
    assert [projected[start:end].strip() for start, end, _, _ in expansions] == [b'struct First;', b'struct Second;']
    assert all(definition.end_byte <= invocation.start_byte for _, _, invocation, definition in expansions)


def test_unsupported_first_arm_is_not_treated_as_a_mismatch():
    text = '''macro_rules! make {
    ($value:expr) => { struct First; };
    ($value:tt) => { struct Second; };
}
make! {token}
'''
    _, expansions, unresolved = macro_projection(text)
    assert not expansions
    assert [reason for _, reason in unresolved] == ['declarative_macro_pattern_not_supported']


def test_supported_matching_arm_does_not_require_later_unsupported_arms():
    text = '''macro_rules! make {
    ($value:ident) => { struct $value; };
    ($value:expr) => { struct Other; };
}
make! {Selected}
'''
    projected, expansions, unresolved = macro_projection(text)
    assert not unresolved
    start, end, _, _ = expansions[0]
    assert projected[start:end].strip() == b'struct Selected;'


@pytest.mark.parametrize('pattern, invocation', [
    ('($($i:ident)* $j:ident)', 'Name'),
    ('($($i:ident)* end)', 'end'),
    ('($($i:tt)* (end))', '(end)'),
    ('($(a)* $(a)*)', 'a'),
])
def test_ambiguous_macro_matches_remain_unresolved(pattern, invocation):
    text = 'macro_rules! make { ' + pattern + ' => { struct Selected; }; }\nmake! {' + invocation + '}\n'
    _, expansions, unresolved = macro_projection(text)
    assert not expansions
    assert [reason for _, reason in unresolved] == ['declarative_macro_match_ambiguous']


def test_duplicate_macro_binding_is_not_silently_overwritten():
    text = 'macro_rules! make { ($x:ident $x:ident) => { struct $x; }; }\nmake! {First Second}\n'
    _, expansions, unresolved = macro_projection(text)
    assert not expansions
    assert [reason for _, reason in unresolved] == ['declarative_macro_pattern_not_supported']


def test_match_arm_pattern_shadows_outer_configuration_alias():
    for name in ('active', 'unrelated'):
        text = '''#[derive(serde::Deserialize)]
struct Options { work: Option<Unit> }
impl Options { fn drive(&self, node: &crate::tree::Node, other: &Unit) {
    let active = self.work.as_ref().unwrap();
    match other { NAME => NAME.run(node) }
} }
'''.replace('NAME', name)
        result = source_footprints(*dispatch_sources(text))
        assert not result['consumers']


def test_composed_macro_type_retains_all_origin_ranges():
    text = '''macro_rules! config { ($name:ident, $kind:ty) => {
    #[derive(serde::Deserialize)]
    struct $name<'a> { work: &'a $kind }
    impl<'a> $name<'a> { fn drive(&self, node: &crate::tree::Node) { self.work.run(node); } }
}; }
config! {Options, Unit}
'''
    sources, patch = dispatch_sources(text)
    row, = source_footprints(sources, patch)['consumers']
    binding = row['binding']
    receipt = binding['type_receipt']
    raw = sources[receipt['source']]['text'].encode()
    assert b''.join(raw[start:end] for start, end in receipt['origin_ranges']).decode() == binding['type_name']
    call = receipt['expansion_call']
    assert raw[call['start']:call['end']] == b'config! {Options, Unit}'


def test_repeated_macro_template_fields_keep_distinct_expansion_calls():
    text = '''macro_rules! config { ($name:ident) => {
    #[derive(serde::Deserialize)]
    struct $name { work: Unit }
    impl $name { fn drive(&self, node: &crate::tree::Node) { self.work.run(node); } }
}; }
config! {First}
config! {Second}
'''
    sources, patch = dispatch_sources(text)
    rows = source_footprints(sources, patch)['consumers']
    assert {row['record'] for row in rows} == {'First', 'Second'}
    assert len({(row['binding']['start'], row['binding']['end']) for row in rows}) == 1
    calls = [row['binding']['expansion_call'] for row in rows]
    assert {sources[call['source']]['text'].encode()[call['start']:call['end']] for call in calls} == {
        b'config! {First}', b'config! {Second}'}
