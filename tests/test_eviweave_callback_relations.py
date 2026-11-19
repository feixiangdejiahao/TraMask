from eviweave.anchors import _call_name, _parser
from eviweave.callback_relations import callback_relations
from eviweave.program_bindings import GoBindings


def analyze(source):
    raw = source.encode()
    root = _parser('.go').parse(raw).root_node
    assert not root.has_error
    nodes, pending = [], [root]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(reversed(node.named_children))
    calls = [{'node': node, 'api': _call_name(raw, node), 'domain': True,
              'argument_nodes': list(node.child_by_field_name('arguments').named_children)}
             for node in nodes if node.type == 'call_expression']
    result = callback_relations(raw, nodes, GoBindings(raw, root), calls)
    return raw, [row for rows in result.values() for row in rows]


def test_callback_field_passes_through_typed_atomic_cell_to_renamed_consumer():
    raw, rows = analyze('''package p
import atom "sync/atomic"
func probe() {
    // 中文坐标
    var saved atom.Int64
    client := Open(Options{OnDone: func(event Message) { saved.Store(int64(event.Ticket)) }})
    client.Accept(int(saved.Load()))
}''')
    row, = [row for row in rows if row['consumer'] == 'Accept']
    assert row['field'] == ('Ticket',)
    assert row['storage'] == 'sync/atomic'
    assert row['certainty'] == 'static_may_flow'
    assert row['consumer_port'] == 'arg0'
    expected = {
        'cell_range': b'saved',
        'parameter_range': b'event',
        'field_range': b'event.Ticket',
        'write_range': b'saved.Store(int64(event.Ticket))',
        'read_range': b'saved.Load()',
        'input_range': b'int(saved.Load())',
        'consumer_range': b'client.Accept(int(saved.Load()))',
    }
    assert {name: raw[slice(*row[name])] for name in expected} == expected


def test_profile_exposes_the_callback_condition_and_keeps_original_witness():
    from eviweave.program_search import program_profile
    from eviweave.program_relations import program_relations
    program = {'path': 'probe.go', 'text': '''package p
import "sync/atomic"
func probe() {
    var saved atomic.Int64
    Register(func(event Message) { saved.Store(event.Ticket) })
    Consume(saved.Load())
}'''}
    analysis = program_profile(program)
    row, = program_relations(program, analysis)['Consume']
    assert ('callback_shared_input', 'arg0', 'sync/atomic', ('Ticket',)) in row['input_conditions']
    witness, = [link for link in analysis['callback_links'] if link['consumer'] == 'Consume']
    assert program['text'].encode()[slice(*witness['write_range'])] == b'saved.Store(event.Ticket)'


def test_plain_shared_assignments_keep_each_parameter_field_and_consumed_slot():
    _, rows = analyze('''package p
func probe() {
    var first, second int
    Register(func(event Message) { first, second = event.Meta.Token, event.Count })
    Consume(second, first)
}''')
    assert [(row['consumer_port'], row['field'], row['storage'])
            for row in rows if row['consumer'] == 'Consume'] == [
        ('arg0', ('Count',), 'variable'),
        ('arg1', ('Meta', 'Token'), 'variable'),
    ]


def test_atomic_shadow_and_other_cells_do_not_inherit_a_callback_write():
    _, rows = analyze('''package p
import "sync/atomic"
func probe() {
    var saved, unrelated atomic.Int64
    Register(func(event Message) { saved.Store(event.Ticket) })
    {
        var saved atomic.Int64
        Wrong(saved.Load())
    }
    Wrong(unrelated.Load())
    Correct(saved.Load())
}''')
    assert [row['consumer'] for row in rows] == ['Correct']


def test_user_methods_with_atomic_spellings_are_not_assumed_to_be_storage():
    _, rows = analyze('''package p
func probe() {
    var saved Custom
    Register(func(event Message) { saved.Store(event.Ticket) })
    Consume(saved.Load())
}''')
    assert rows == []


def test_callback_locals_and_callback_parameter_shadowing_are_not_outer_cells():
    _, rows = analyze('''package p
func probe() {
    var saved int
    Register(func(event Message) {
        var saved int
        saved = event.Ticket
        Consume(saved)
    })
    Register(func(event Message) {
        { var event Message; saved = event.Ticket }
    })
    Consume(saved)
}''')
    assert rows == []


def test_nested_callbacks_retain_the_actual_parameter_owner_and_skip_callback_inputs():
    _, rows = analyze('''package p
func probe() {
    var saved int
    Register(func(outer Message) {
        Nested(func(inner Message) { saved = inner.Value })
    })
    Consume(saved)
}''')
    row, = rows
    assert row['consumer'] == 'Consume'
    assert row['field'] == ('Value',)


def test_package_variable_consumer_can_read_a_declared_shared_cell():
    _, rows = analyze('''package p
var saved int
var registration = Register(func(event Message) { saved = event.Value })
var output = Consume(saved)
''')
    row, = rows
    assert row['consumer'] == 'Consume'


def test_composite_literal_field_names_do_not_read_a_same_spelled_shared_cell():
    _, rows = analyze('''package p
func probe() {
    var token int
    Register(func(event Message) { token = event.Value })
    Wrong(Payload{token: 0})
    Correct(Payload{value: token})
}''')
    assert [row['consumer'] for row in rows] == ['Correct']
