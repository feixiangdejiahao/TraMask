"""Current Rust call receipts retain exact owners across source-module edges."""
from eviweave.rust_source_port_adapter import FormalOccurrenceIndex, source_paths
from eviweave.source_rust_links import link_rust_program_sources
from test_eviweave_source_rust_links import fixture


def test_source_paths_follow_caller_definition_ids_across_internal_and_leaf_calls():
    files = {
        '/pkg/src/lib.rs': '''mod checks; mod engine;
use crate::engine::evaluate;
pub fn consume(source: &str) { forward(source); }
fn forward(source: &str) { evaluate(source); }
''',
        '/pkg/src/engine.rs': '''pub fn evaluate(source: &str) { inspect(source); }
fn inspect(source: &str) { let _ = source; }
''',
        '/pkg/src/checks.rs': '''use crate::consume;
#[test]
fn check() { consume("actual input"); }
''',
    }
    programs, sources, submitted = fixture(files, '/pkg/src/checks.rs')
    linked = link_rust_program_sources(programs, sources, submitted)
    connection, = linked['connections']
    paths, unresolved = source_paths(connection, FormalOccurrenceIndex(sources))
    assert unresolved == []
    names = {path['consumer']['name'] for path in paths}
    assert names == {'consume', 'forward', 'evaluate', 'inspect'}
    inspected, = [path for path in paths if path['consumer']['name'] == 'inspect']
    assert [edge['definition']['name'] for edge in inspected['edges']] == [
        'consume', 'forward', 'evaluate', 'inspect']
    assert inspected['entry_argument_position'] == 0
    for before, after in zip(inspected['edges'], inspected['edges'][1:]):
        assert after['caller'] == before['definition']['id']
