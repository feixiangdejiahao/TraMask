"""Map profiles use source snapshots at the actual caller's identifier reads."""
from pathlib import Path

from eviweave.anchors import _parser
from eviweave.go_map_snapshots import map_snapshots
from eviweave.program_search import program_profile
from test_eviweave_program_search import program


def syntax(raw):
    root = _parser('.go').parse(raw).root_node
    assert not root.has_error
    pending, nodes = [root], []
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(reversed(node.named_children))
    return root, nodes


def states(text, variable):
    raw = text.encode()
    root, nodes = syntax(raw)
    reads = []
    for call in nodes:
        if call.type == 'call_expression':
            for node in call.child_by_field_name('arguments').named_children:
                if node.type == 'identifier' and raw[node.start_byte:node.end_byte].decode() == variable:
                    reads.append((node.start_byte, node.end_byte))
    return {tuple(row['read_range']): row for row in map_snapshots(raw, root, reads)['snapshots']}


def test_later_write_is_owned_by_its_read_and_intervening_call_does_not_restore_old_value():
    text = '''package p
func f(){m:=map[string]string{"k":"Old()"};First(m);m["k"]="New()";Second(m);Third(m)}'''
    p = program('map', text, 'm.go')
    read_states = states(text, 'm')
    result = program_profile(p, map_read_states=read_states)
    first, second, third = (repr(result['operations'][name]) for name in ['First', 'Second', 'Third'])
    assert 'Old' in first and 'New' not in first
    assert 'New' in second and 'Old' not in second
    assert 'map_at_read' in third and 'unknown_key' in third and 'map_call_effect_unknown' in third
    assert 'Old' not in third and 'New' not in third
    last = result['map_read_states'][-1]['entries'][0]['last_explicit']['value_range']
    assert text.encode()[slice(*last)] == b'"New()"'


def test_absent_static_key_has_no_invented_zero_value_source():
    text = 'package p\nfunc f(){m:=map[string]string{};_=m["missing"]}'
    raw = text.encode()
    root, nodes = syntax(raw)
    node, = [n for n in nodes if n.type == 'identifier' and raw[n.start_byte:n.end_byte] == b'm'
             and n.parent.type == 'index_expression']
    extracted = map_snapshots(raw, root, [(node.start_byte, node.end_byte)])['snapshots'][0]
    # The map identifier is a direct subexpression of target's argument.
    wrapped = text.replace('_=m["missing"]', 'Target(m["missing"])')
    raw2, root2 = wrapped.encode(), _parser('.go').parse(wrapped.encode()).root_node
    pending, nodes2 = [root2], []
    while pending:
        item = pending.pop(); nodes2.append(item); pending.extend(reversed(item.named_children))
    use, = [n for n in nodes2 if n.type == 'identifier' and raw2[n.start_byte:n.end_byte] == b'm'
            and n.parent.type == 'index_expression']
    state = map_snapshots(raw2, root2, [(use.start_byte,use.end_byte)])['snapshots'][0]
    result = program_profile(program('absent',wrapped,'m.go'), map_read_states={tuple(state['read_range']):state})
    assert 'absent_key' in repr(result['operations']['Target'])
    assert not extracted['entries'][0]['present']


def test_unknown_contents_keep_the_nonliteral_producer_connection():
    text = 'package p\nfunc f(){m:=MakeMap();m["k"]="New()";Read(m)}'
    result = program_profile(program('unknown',text,'m.go'),map_read_states=states(text,'m'))
    read = repr(result['operations']['Read'])
    assert 'New' in read and 'MakeMap' in read and 'initial_contents_not_established' in read


def test_helper_parameter_recurses_to_real_caller_read_without_claiming_activation():
    text = (Path(__file__).parent/'fixtures/go_map_retry.go.txt').read_text()
    snapshots = states(text,'env')
    result = program_profile(program('retry',text,'m.go'),map_read_states=snapshots)
    run, = [api for api in result['operations'] if api.endswith('expr.Run')]
    assert 'map_at_read' in repr(result['operations'][run])
    assert any('panic("always")' in text[slice(*e['source_value_range'])]
               for s in snapshots.values() for e in s['entries'] if e['known'] and e['present'])
    assert any(not e['known'] for s in snapshots.values() for e in s['entries'])
