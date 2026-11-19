from eviweave.anchors import _call_name, _parser
from eviweave.callback_material_closure import callback_material_closure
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
    bindings = GoBindings(raw, root)
    calls = [{'node': node, 'api': _call_name(raw, node), 'domain': True,
              'argument_nodes': list(node.child_by_field_name('arguments').named_children)}
             for node in nodes if node.type == 'call_expression']
    relations = [row for rows in callback_relations(raw, nodes, bindings, calls).values()
                 for row in rows if row['consumer'] == 'Consume']
    occurrences = [{'range': [call['node'].start_byte, call['node'].end_byte], 'observations': []}
                   for call in calls]
    return raw, callback_material_closure(raw, nodes, bindings, relations, occurrences)


def test_collects_literal_and_factory_argument_without_claiming_execution():
    raw, result = analyze('''package p
import atom "sync/atomic"
func probe() {
    var saved atom.Int64
    client := Factory(7, &Options{OnDone: func(event Message) { saved.Store(event.Ticket) }})
    client.Consume(saved.Load())
}''')
    plan, = result['plans']
    assert plan['material_carrier_status'] == 'closed'
    carrier, = plan['carriers']
    assert carrier['argument_index'] == 1
    assert carrier['callback_field_path'] == ['OnDone']
    assert plan['carrier_result_receiver_matches'] == [{'carrier_call': carrier['call'], 'return_slot': 0}]
    assert raw[slice(*result['entities'][plan['cell_declaration']]['range'])] == b'var saved atom.Int64'.removeprefix(b'var ')
    assert raw[slice(*result['entities'][plan['callback_parameter']]['range'])] == b'event Message'
    assert 'production_callback_activation_not_analyzed' in plan['unknown']
    assert result['entities'][plan['read_value']]['kind'] == 'read_occurrence'
    assert result['entities'][plan['read_value']]['snapshot_binding'] is None


def test_unregistered_other_event_and_shadowed_carrier_are_unknown():
    _, result = analyze('''package p
import "sync/atomic"
func probe() {
    var saved atomic.Int64
    unused := func(other OtherInfo) { saved.Store(other.Ticket) }
    { unused := func() {}; Factory(unused) }
    _ = unused
    Consume(saved.Load())
}''')
    plan, = result['plans']
    assert plan['material_carrier_status'] == 'unknown'
    assert not plan['carriers']


def test_single_definition_alias_keeps_real_event_field_and_ignores_other_field_mutation():
    _, result = analyze('''package p
func probe() {
    var saved int
    opts := &Options{Listener: &Listener{TableCreated: func(event TableInfo) { saved = event.FileNum }}}
    opts.Size = 5
    alias := opts
    client := Factory(alias)
    client.Consume(saved)
}''')
    plan, = result['plans']
    assert plan['material_carrier_status'] == 'closed'
    carrier, = plan['carriers']
    assert carrier['callback_field_path'] == ['Listener', 'TableCreated']
    assert len(carrier['flow']) == 2
    assert plan['relation']['field'] == ('FileNum',)


def test_reassigned_callback_field_does_not_close_the_original_carrier():
    _, result = analyze('''package p
func probe() {
    var saved int
    opts := &Options{OnDone: func(event Message) { saved = event.Ticket }}
    opts.OnDone = nil
    Factory(opts)
    Consume(saved)
}''')
    plan, = result['plans']
    assert plan['material_carrier_status'] == 'unknown'
    assert any(row['reason'] == 'callback_carrier_field_is_written' for row in plan['unsupported_value_flow'])


def test_read_occurrences_keep_their_loop_placement_and_callback_activation():
    _, result = analyze('''package p
import "sync/atomic"
func probe() {
    var saved atomic.Int64
    Factory(func(event Message) { saved.Store(event.Ticket) })
    Consume(saved.Load())
    for i := 0; i < 3; i++ { Consume(saved.Load()) }
    Consume(saved.Load())
}''')
    before, inside, after = result['plans']
    assert len({plan['read_value'] for plan in result['plans']}) == 3
    assert len({plan['cell'] for plan in result['plans']}) == 1
    assert [plan['read_placement']['loops'][0]['phase'] for plan in result['plans']] == ['before', 'body', 'after']
    assert before['write_placement']['activation_range'] != before['read_placement']['activation_range']
    assert after['read_placement']['loops'] == after['consumer_placement']['loops']
