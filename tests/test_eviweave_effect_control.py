"""Control identities checked with real Rust/Go syntax and captured methods."""
from itertools import product
from pathlib import Path
import shutil
import subprocess

import pytest

from eviweave.anchors import _parser
from eviweave.effect_control import extract_effect_control


FIXTURES = Path(__file__).parent / 'fixtures' / 'effect_control'


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def extract(code, suffix):
    raw = code.encode()
    tree = _parser(suffix).parse(raw)
    assert not tree.root_node.has_error
    function = next(n for n in walk(tree.root_node) if n.type in
                    {'function_item', 'function_declaration', 'method_declaration'})
    body = function.child_by_field_name('body')
    text = lambda n: raw[n.start_byte:n.end_byte].decode()
    control = extract_effect_control(body, text)
    assert set(control['contexts']) == {node.id for node in walk(body)}
    return body, text, control


def call(body, text, source):
    return next(n for n in walk(body) if n.type == 'call_expression' and text(n) == source)


def evaluate(control, ref, values):
    """Only tests supply truth values; production never evaluates predicates."""
    node = control['dag'][ref]
    kind = node['kind']
    if kind in {'true', 'false'}:
        return kind == 'true'
    if kind == 'predicate':
        return values[node['text']]
    if kind == 'not':
        return not evaluate(control, node['arg'], values)
    if kind in {'and', 'or'}:
        left, right = (evaluate(control, arg, values) for arg in node['args'])
        return left and right if kind == 'and' else left or right
    raise AssertionError('The tested supported path must contain no unknown activation')


def active(control, node, values):
    return evaluate(control, control['contexts'][node.id]['activation_ref'], values)


@pytest.mark.parametrize('suffix,source', [
    ('.rs', 'fn f(enabled: bool) { if !enabled { return; } a.write(); b.write(); }'),
    ('.go', 'package p\nfunc f(enabled bool) { if !enabled { return }; a.write(); b.write() }'),
])
def test_early_return_polarity_survives_to_both_receiver_writes(suffix, source):
    body, text, control = extract(source, suffix)
    writes = [call(body, text, item) for item in ('a.write()', 'b.write()')]
    assert not control['unsupported']
    assert len({control['contexts'][n.id]['activation_ref'] for n in writes}) == 1
    for enabled in (False, True):
        assert [active(control, n, {'enabled': enabled}) for n in writes] == [enabled] * 2


@pytest.mark.parametrize('suffix,source', [
    ('.rs', 'fn f(a: bool, b: bool) { if a { left(); return; } else if b { middle(); } else { right(); return; } after(); }'),
    ('.go', 'package p\nfunc f(a, b bool) { if a { left(); return } else if b { middle() } else { right(); return }; after() }'),
])
def test_branch_paths_remain_exclusive_and_only_normal_tail_reaches_after(suffix, source):
    body, text, control = extract(source, suffix)
    nodes = [call(body, text, s + '()') for s in ('left', 'middle', 'right', 'after')]
    for a, b in product((False, True), repeat=2):
        assert [active(control, n, {'a': a, 'b': b}) for n in nodes] == [
            a, not a and b, not a and not b, not a and b]


def test_exhaustive_returns_leave_unreachable_calls_in_material_but_no_activation():
    body, text, control = extract('fn f(a: bool) { if a { return; } else { return; } dead(); }', '.rs')
    assert control['contexts'][call(body, text, 'dead()').id]['activation_ref'] == 0
    assert control['normal_exit_ref'] == 0


def test_operand_early_return_gates_the_outer_call_and_later_statement():
    code = 'fn f(a: bool) { consume(if a { return; } else { make() }); after(); }'
    body, text, control = extract(code, '.rs')
    consume = next(n for n in walk(body) if n.type == 'call_expression' and text(n).startswith('consume('))
    assert control['contexts'][consume.id]['entry_ref'] == 1
    for a in (False, True):
        assert active(control, consume, {'a': a}) == (not a)
        assert active(control, call(body, text, 'after()'), {'a': a}) == (not a)


def test_short_circuit_operand_is_conditional_and_boolean_syntax_is_shared():
    code = 'fn f(a: bool) { if a /* left */ && /* right */ check() { yes(); } after(); }'
    body, text, control = extract(code, '.rs')
    for a, check in product((False, True), repeat=2):
        values = {'a': a, 'check()': check}
        assert active(control, call(body, text, 'check()'), values) == a
        assert active(control, call(body, text, 'yes()'), values) == (a and check)
        assert active(control, call(body, text, 'after()'), values)


def test_uninvoked_closure_return_does_not_exit_its_creator():
    body, text, control = extract('fn f(a: bool) { let callback = || { if a { return; } inside(); }; outside(); }', '.rs')
    inside, outside = (control['contexts'][call(body, text, name).id] for name in ('inside()', 'outside()'))
    assert outside['activation_ref'] == 1 and outside['frame'] == 0
    assert outside['unsupported'] == ()
    assert inside['frame'] != 0 and inside['unsupported']
    assert control['frames'][inside['frame']]['kind'] == 'callable'
    assert control['unsupported'][inside['unsupported'][0]]['reason'] == 'invocation_not_established'


@pytest.mark.parametrize('keyword', ['go', 'defer'])
def test_go_deferred_call_captures_operands_in_caller_frame(keyword):
    body, text, control = extract(
        f'package p\nfunc f() {{ {keyword} getConsumer()(cell.Take()); outside() }}', '.go')
    for expression in ('getConsumer()', 'cell.Take()', 'outside()'):
        ctx = control['contexts'][call(body, text, expression).id]
        assert ctx['activation_ref'] == 1 and ctx['frame'] == 0
        assert not ctx['unsupported']
    deferred = control['contexts'][call(body, text, 'getConsumer()(cell.Take())').id]
    assert deferred['frame'] != 0 and deferred['unsupported']
    assert control['frames'][deferred['frame']]['creation_activation_ref'] == 1
    assert control['dag'][deferred['activation_ref']]['role'] == 'invocation'


@pytest.mark.skipif(shutil.which('go') is None, reason='Go is required for the execution comparison')
def test_go_defer_operand_timing_agrees_with_real_execution(tmp_path):
    source = '''package main
import "fmt"
func take() int { fmt.Println("take"); return 7 }
func use(value int) { fmt.Println("use", value) }
func main() { defer use(take()); fmt.Println("after") }
'''
    path = tmp_path / 'main.go'
    path.write_text(source)
    result = subprocess.run(['go', 'run', path], check=True, capture_output=True, text=True)
    assert result.stdout.splitlines() == ['take', 'after', 'use 7']
    body, text, control = extract(
        'package p\nfunc f() { defer use(take()); outside() }', '.go')
    assert control['contexts'][call(body, text, 'take()').id]['frame'] == 0
    assert control['contexts'][call(body, text, 'use(take())').id]['frame'] != 0


@pytest.mark.parametrize('fragment,reason', [
    ('while flag { if flag { return; } inside(); }', 'iteration_and_control_transfer'),
    ('let value = attempt()?;', 'exception_or_error_continuation'),
    ('match flag { true => { inside(); }, false => {} }', 'branch_selection'),
    ('some_macro!(inside());', 'macro_expansion'),
    ('let Some(value) = maybe_value else { return; };', 'pattern_else_continuation'),
])
def test_unsupported_control_keeps_explicit_unknown_continuation(fragment, reason):
    body, text, control = extract('fn f(flag: bool) { ' + fragment + ' after(); }', '.rs')
    after = control['contexts'][call(body, text, 'after()').id]
    assert reason in {control['unsupported'][i]['reason'] for i in after['unsupported']}
    assert control['dag'][after['activation_ref']]['kind'] == 'unknown'
    assert control['dag'][after['activation_ref']]['role'] == 'normal_continuation'


def test_rust_let_chain_does_not_claim_later_guard_call_is_unconditional():
    body, text, control = extract(
        'fn f(value: Option<i32>) { if let Some(x) = value && ready(x) { use_it(x); } after(); }', '.rs')
    for source in ('ready(x)', 'use_it(x)', 'after()'):
        ctx = control['contexts'][call(body, text, source).id]
        assert ctx['unsupported']
        assert {control['unsupported'][i]['reason'] for i in ctx['unsupported']} == {
            'pattern_condition_short_circuit'}


def test_rust_question_mark_evaluates_operand_before_unknown_continuation():
    body, text, control = extract(
        'fn f(flag: bool) { if flag { let x = attempt()?; use_it(x); } after(); }', '.rs')
    attempt = control['contexts'][call(body, text, 'attempt()').id]
    assert attempt['frame'] == 0 and not attempt['unsupported']
    assert active(control, call(body, text, 'attempt()'), {'flag': True})
    assert not active(control, call(body, text, 'attempt()'), {'flag': False})
    for source in ('use_it(x)', 'after()'):
        ctx = control['contexts'][call(body, text, source).id]
        assert ctx['frame'] == 0
        assert {control['unsupported'][i]['reason'] for i in ctx['unsupported']} == {
            'exception_or_error_continuation'}


@pytest.mark.skipif(shutil.which('rustc') is None, reason='Rust is required for the execution comparison')
def test_rust_question_mark_operand_timing_agrees_with_real_execution(tmp_path):
    function = 'fn run(fail: bool) -> Result<(), ()> { let value = attempt(fail)?; record(value); Ok(()) }'
    source = '''fn attempt(fail: bool) -> Result<i32, ()> {
    println!("attempt"); if fail { Err(()) } else { Ok(7) }
}
fn record(value: i32) { println!("record {}", value); }
''' + function + '''
fn main() { let _ = run(false); println!("next"); let _ = run(true); }
'''
    path = tmp_path / 'probe.rs'
    path.write_text(source)
    binary = tmp_path / 'probe'
    subprocess.run(['rustc', path, '-o', binary], check=True, capture_output=True, text=True)
    result = subprocess.run([binary], check=True, capture_output=True, text=True)
    assert result.stdout.splitlines() == ['attempt', 'record 7', 'next', 'attempt']
    body, text, control = extract(function, '.rs')
    attempt = control['contexts'][call(body, text, 'attempt(fail)').id]
    assert attempt['activation_ref'] == 1 and not attempt['unsupported']
    record = control['contexts'][call(body, text, 'record(value)').id]
    assert record['unsupported']


def test_sequential_branch_graph_is_linear_without_enumerating_paths():
    count = 100
    code = 'fn f() { ' + ' '.join(f'if c{i} {{ yes(); }} else {{ no(); }}' for i in range(count)) + ' after(); }'
    body, text, control = extract(code, '.rs')
    assert control['contexts'][call(body, text, 'after()').id]['activation_ref'] == 1
    assert len(control['dag']) <= 3 * count + 2


def test_real_node_remove_preserves_ten_write_sites_and_conditional_receiver_routes():
    body, text, control = extract((FIXTURES / 'node_remove.rs').read_text(), '.rs')
    writes = [n for n in walk(body) if n.type == 'call_expression' and
              ('.set(' in text(n) or text(n).endswith('.take()'))]
    assert len(writes) == 10
    assert all(not control['contexts'][n.id]['unsupported'] for n in writes)
    for parent, previous, following in product((False, True), repeat=3):
        values = {'let Some(parent) = parent': parent,
                  'let Some(previous_sibling) = previous_sibling': previous,
                  'let Some(next_sibling) = next_sibling': following}
        actual = {text(n) for n in writes if active(control, n, values)}
        expected = {'self.parent.take()', 'self.previous_sibling.take()', 'self.next_sibling.take()'}
        if previous:
            if following:
                expected.add('next_sibling.previous_sibling.set(Some(previous_sibling))')
            elif parent:
                expected.add('parent.last_child.set(Some(previous_sibling))')
            expected.add('previous_sibling.next_sibling.set(next_sibling)')
        elif following:
            expected.add('next_sibling.previous_sibling.set(None)')
            if parent:
                expected.add('parent.first_child.set(Some(next_sibling))')
        elif parent:
            expected.update({'parent.first_child.set(None)', 'parent.last_child.set(None)'})
        assert actual == expected
    assert {r['reason'] for r in control['unsupported']} == {'macro_expansion'}


def test_real_go_register_locked_append_requires_all_early_exit_complements():
    body, text, control = extract((FIXTURES / 'register_locked.go').read_text(), '.go')
    append = next(n for n in walk(body) if n.type == 'call_expression' and text(n).startswith('append('))
    increment = next(n for n in walk(body) if n.type == 'inc_statement')
    assert not control['unsupported']
    for durable, errored, closed, pending, full in product((False, True), repeat=5):
        values = {'seqNum <= t.highestDurableSeqNum': durable, 't.firstErr != nil': errored,
                  't.closed': closed, 'pending': pending,
                  'len(t.notifiers) >= maxDurabilityNotifiers': full}
        reaches = not durable and not errored and not closed and (pending or not full)
        assert active(control, append, values) == reaches
        assert active(control, increment, values) == (reaches and pending)
    assert control['normal_exit_ref'] == 0  # All paths explicitly return, not dead code.
