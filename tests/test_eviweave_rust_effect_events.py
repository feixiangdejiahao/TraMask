import hashlib
import shutil
import subprocess

import pytest

from eviweave.rust_footprints import RustFootprints


def index(text):
    return RustFootprints({'s': {'path': '/toy/src/lib.rs', 'text': text,
                                  'sha256': hashlib.sha256(text.encode()).hexdigest()}}, '')


def function(model, name):
    key = next(key for key, entry in model.functions.items() if entry['name'] == name)
    return key, model.function_effects(key)


def active(summary, event, flag):
    """Interpret only the public boolean DAG for these finite test inputs."""
    values = []
    for node in summary['control']['dag']:
        kind = node['kind']
        if kind in {'false', 'true'}:
            values.append(kind == 'true')
        elif kind == 'predicate':
            assert node['text'] == 'enabled'
            values.append(flag)
        elif kind == 'not':
            values.append(not values[node['arg']])
        elif kind == 'and':
            values.append(all(values[ref] for ref in node['args']))
        elif kind == 'or':
            values.append(any(values[ref] for ref in node['args']))
        else:
            raise AssertionError(kind)
    return values[event['activation']['activation_ref']]


def test_same_type_objects_retain_every_update_and_old_value_binding(tmp_path):
    text = '''use std::cell::Cell;
struct Node { link: Cell<u32> }
fn edit(a: &Node, b: &Node, enabled: bool) -> u32 {
    if !enabled { return 0; }
    let old = a.link.replace(3);
    b.link.set(old);
    a.link.take()
}
fn main() {
    for enabled in [false, true] {
        let a=Node {link:Cell::new(7)};
        let b=Node {link:Cell::new(2)};
        let returned=edit(&a,&b,enabled);
        println!("{} {} {}",a.link.get(),b.link.get(),returned);
    }
}
'''
    model = index(text)
    _, summary = function(model, 'edit')
    replace, write, take = summary['events']
    assert len(summary['writes']['toy.Node.link']) == 3
    assert len(summary['reads']['toy.Node.link']) == 2
    assert [event['primitive_method'] for event in summary['events']] == ['replace', 'set', 'take']
    assert [summary['bindings'][event['receiver']['bindings'][0]['binding']]['slot']
            for event in summary['events']] == [0, 1, 0]
    old_binding = summary['bindings'][write['update']['source']['bindings'][0]['binding']]
    assert old_binding['value']['result_event'] == replace['id']
    assert replace['returned'] == {'kind': 'old_value', 'event': replace['id']}
    assert take['returned'] == {'kind': 'old_value', 'event': take['id']}
    assert take['update']['kind'] == 'default_value'
    assert all(not active(summary, event, False) and active(summary, event, True)
               for event in summary['events'])
    assert model.function_effects(next(key for key, entry in model.functions.items()
                                       if entry['name'] == 'edit')) is summary
    if shutil.which('rustc') is not None:
        path, binary = tmp_path / 'probe.rs', tmp_path / 'probe'
        path.write_text(text)
        subprocess.run(['rustc', '--edition=2021', str(path), '-o', str(binary)],
                       check=True, capture_output=True, text=True)
        executed = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
        assert executed.stdout == '7 2 0\n0 7 3\n'


def test_branch_exit_keeps_polarity_and_all_same_field_sites():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
fn edit(a:&Node,b:&Node,enabled:bool) {
    if enabled { a.link.set(1); return; } else { b.link.set(2); }
    a.link.set(3);
}'''
    _, summary = function(index(text), 'edit')
    assert len(summary['events']) == 3
    assert [active(summary, event, True) for event in summary['events']] == [True, False, False]
    assert [active(summary, event, False) for event in summary['events']] == [False, True, True]


def test_call_binding_swap_retains_shared_callee_summary_and_caller_guard():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
impl Node { fn copy(&self, other:&Node) { self.link.set(other.link.get()); } }
fn drive(a:&Node,b:&Node,enabled:bool) {
    if !enabled { return; }
    a.copy(b); b.copy(a);
}'''
    model = index(text)
    key, local = function(model, 'drive')
    graph = model.closure([key])
    assert len(graph['summaries']) == 2
    assert len(graph['events']) == 2
    assert len(graph['edges']) == 2
    for edge, expected in zip(graph['edges'], [('a', 'b'), ('b', 'a')], strict=True):
        assert edge['kind'] == 'direct_call'
        assert edge['caller'] == local['definition']['id'] == edge['activation']['definition']
        assert not active(local, edge, False) and active(local, edge, True)
        ports = {binding['slot']: binding for binding in edge['ports']['bindings']}
        assert [text[ports[slot]['argument']['start']:ports[slot]['argument']['end']]
                for slot in ('receiver', 0)] == list(expected)
        assert text[ports['receiver']['parameter']['start']:ports['receiver']['parameter']['end']] == '&self'
        assert text[ports[0]['parameter']['start']:ports[0]['parameter']['end']] == 'other:&Node'


def test_deferred_closure_effect_does_not_terminate_or_activate_in_caller():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
fn drive(a:&Node) { let deferred=|| { a.link.set(1); return; }; a.link.set(2); }
'''
    _, summary = function(index(text), 'drive')
    inside, outside = summary['events']
    assert inside['activation']['frame'] != outside['activation']['frame']
    assert inside['activation']['unsupported']
    assert outside['activation']['frame'] == 0
    assert outside['activation']['activation_ref'] == 1
    assert not outside['activation']['unsupported']


def test_local_reassignment_is_not_an_asserted_single_value_origin():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
fn drive(a:&Node,b:&Node) { let mut chosen=a; chosen=b; chosen.link.set(1); }
'''
    _, summary = function(index(text), 'drive')
    event, = summary['events']
    binding = summary['bindings'][event['receiver']['bindings'][0]['binding']]
    assert binding['reassignments']
    assert any(row['reason'] == 'mutable_binding_flow_unresolved' for row in summary['unresolved'])


def test_ufcs_self_argument_keeps_callee_formal_slots():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
impl Node { fn copy(&self, other:&Node) { self.link.set(other.link.get()); } }
fn drive(a:&Node,b:&Node) { Node::copy(a,b); }
'''
    model = index(text)
    _, summary = function(model, 'drive')
    edge, = summary['edges']
    assert [(binding['slot'], binding['argument_position'])
            for binding in edge['ports']['bindings']] == [('receiver', 0), (0, 1)]
    callee = model.function_effects(edge['target'])
    assert {binding['slot'] for binding in callee['bindings'].values()} == {'receiver', 0}


def test_nested_operand_access_precedes_enclosing_write():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
fn drive(a:&Node,b:&Node) { a.link.set(b.link.get()+1); }
'''
    _, summary = function(index(text), 'drive')
    assert [event['primitive_method'] for event in summary['events']] == ['get', 'set']


def test_if_let_binder_is_not_a_read_of_same_named_outer_parameter():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
fn drive(a:Option<&Node>,b:&Node) { if let Some(b)=a { b.link.set(1); } }
'''
    _, summary = function(index(text), 'drive')
    predicate, = [node for node in summary['control']['dag'] if node['kind'] == 'predicate']
    uses = predicate['source_reference']['bindings']
    assert [summary['bindings'][use['binding']]['slot'] for use in uses] == [0]
    event, = summary['events']
    receiver = summary['bindings'][event['receiver']['bindings'][0]['binding']]
    assert receiver['kind'] == 'pattern'
    assert [summary['bindings'][use['binding']]['slot']
            for use in receiver['value']['bindings']] == [0]


def test_cell_comment_is_not_an_update_operand():
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
fn drive(a:&Node,b:&Node) { a.link.set(/* update */ b.link.get()); }
'''
    _, summary = function(index(text), 'drive')
    read, write = summary['events']
    assert write['update']['source']['result_event'] == read['id']
    source = write['update']['source']['expression']
    assert text[source['start']:source['end']] == 'b.link.get()'


def test_pattern_initializer_references_are_captured_before_all_new_binders():
    _, summary = function(index('fn drive(a:u32,b:u32) { let (a,b)=(b,a); }'), 'drive')
    local = [binding for binding in summary['bindings'].values() if binding['kind'] == 'local']
    assert len(local) == 2
    assert local[0]['value'] is local[1]['value']
    for binding in local:
        assert [summary['bindings'][use['binding']]['slot']
                for use in binding['value']['bindings']] == [1, 0]


def test_async_call_is_future_creation_and_keeps_body_activation_unproved(tmp_path):
    text = '''use std::cell::Cell; struct Node { link: Cell<u32> }
async fn edit(a:&Node) { a.link.set(1); }
fn drive(a:&Node) { let future=edit(a); drop(future); }
fn main() { let a=Node {link:Cell::new(0)}; drive(&a); println!("{}",a.link.get()); }
'''
    model = index(text)
    _, caller = function(model, 'drive')
    edge, = caller['edges']
    assert edge['kind'] == 'async_future_creation'
    assert edge['definition']['entry_requirement'] == 'future_poll'
    local = model.function_effects(edge['target'])
    assert len(local['events']) == 1
    assert any(row['reason'] == 'async_body_requires_poll' for row in local['unresolved'])
    assert model.return_type(edge['target'])[0] == 'std.future.Future'
    if shutil.which('rustc') is not None:
        source, binary = tmp_path / 'async.rs', tmp_path / 'async'
        source.write_text(text)
        subprocess.run(['rustc', '--edition=2021', str(source), '-o', str(binary)],
                       check=True, capture_output=True, text=True)
        assert subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout == '0\n'
