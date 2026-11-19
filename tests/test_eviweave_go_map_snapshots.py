from pathlib import Path

import pytest

from eviweave.anchors import _parser
from eviweave.go_map_snapshots import map_snapshots


def nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def parsed(text):
    raw = text.encode()
    root = _parser('.go').parse(raw).root_node
    assert not root.has_error
    return raw, root


def read_in(raw, root, fragment, name='m'):
    start = raw.index(fragment.encode())
    end = start + len(fragment.encode())
    read, = [node for node in nodes(root) if node.type == 'identifier'
             and start <= node.start_byte < node.end_byte <= end
             and raw[node.start_byte:node.end_byte].decode() == name]
    return read.start_byte, read.end_byte


def entry(snapshot, key):
    wanted = ('string_bytes', key.encode().hex())
    return next(item for item in snapshot['entries'] if item['key'] == wanted)


def test_strong_update_recovers_one_key_after_a_real_prior_call_and_keeps_history():
    text = '''package p
func f(){
 m:=map[string]any{"k":func(){First()},"other":1}
 Before(m)
 m["k"]=func(){Second()}
 During(m)
 After(m)
}'''
    raw, root = parsed(text)
    result = map_snapshots(raw, root, [read_in(raw, root, fragment) for fragment in ['Before(m)', 'During(m)', 'After(m)']])
    before, during, after = result['snapshots']
    assert entry(before, 'k')['known'] and b'First()' in raw[slice(*entry(before, 'k')['source_value_range'])]
    current = entry(during, 'k')
    assert current['known'] and raw[slice(*current['source_value_range'])] == b'func(){Second()}'
    assert not entry(during, 'other')['known']
    assert not entry(after, 'k')['known']
    assert entry(after, 'k')['last_explicit']['value_range'] == current['source_value_range']
    assert [item['reason'] for item in entry(after, 'k')['unknown']] == ['map_call_effect_unknown']
    original = next(item for item in after['initial_entries'] if item['key'] == current['key'])
    assert raw[slice(*original['value_range'])] == b'func(){First()}'


@pytest.mark.parametrize('change,reason', [
    ('if flag {m["k"]=2}', 'controlled_map_write'),
    ('for i:=0;i<n;i++ {m["k"]=2}', 'controlled_map_write'),
    ('m[key]=2', 'key_is_not_a_supported_literal'),
    ('Mutate(m)', 'map_call_effect_unknown'),
    ('m["k"]++', 'map_write_value_not_direct'),
    ('m=other', 'whole_map_redefined'),
    ('alias:=m; _=alias', 'map_alias_or_escape'),
    ('go Mutate(m)', 'nonsequential_map_call'),
])
def test_intervening_unmodeled_writes_and_ownership_changes_remain_unknown(change, reason):
    raw, root = parsed('package p\nfunc f(){m:=map[string]int{"k":1};' + change + ';Read(m["k"])}')
    result = map_snapshots(raw, root, [read_in(raw, root, 'Read(m["k"])')])
    item = entry(result['snapshots'][0], 'k')
    assert not item['known'] and item['source_value_range'] is None
    assert reason in {unknown['reason'] for unknown in item['unknown']}
    assert raw[slice(*item['last_explicit']['value_range'])] == b'1'


def test_unknown_initial_contents_do_not_block_a_later_explicit_source_expression():
    raw, root = parsed('''package p
func f(){m:=value.(map[string]int64);m[`k`]=int64(7);Read(m["k"])}''')
    snapshot, = map_snapshots(raw, root, [read_in(raw, root, 'Read(m["k"])')])['snapshots']
    value = entry(snapshot, 'k')
    assert value['known'] and raw[slice(*value['source_value_range'])] == b'int64(7)'
    assert snapshot['unknown_contents'][0]['reason'] == 'initial_contents_not_established'
    assert not snapshot['closed']  # Only this key, not all possible map contents, is known.


def test_same_spelling_shadow_does_not_change_the_outer_map():
    raw, root = parsed('''package p
func f(){m:=map[string]string{"k":"outer"};
 if flag {m:=map[string]string{"k":"inner"};Inner(m["k"])}
 Outer(m["k"])
}''')
    inner, outer = map_snapshots(raw, root, [read_in(raw, root, fragment)
        for fragment in ['Inner(m["k"])', 'Outer(m["k"])']])['snapshots']
    assert inner['binding'] != outer['binding']
    assert raw[slice(*entry(inner, 'k')['source_value_range'])] == b'"inner"'
    assert raw[slice(*entry(outer, 'k')['source_value_range'])] == b'"outer"'


def test_a_later_loop_write_blocks_the_same_read_on_a_backedge():
    raw, root = parsed('''package p
func f(){m:=map[string]int{"k":1};for i:=0;i<2;i++{Read(m["k"]);m["k"]=2}}''')
    snapshot, = map_snapshots(raw, root, [read_in(raw, root, 'Read(m["k"])')])['snapshots']
    value = entry(snapshot, 'k')
    assert not value['known']
    assert value['unknown'][0]['reason'] == 'loop_backedge_map_effect'
    assert raw[slice(*value['last_explicit']['value_range'])] == b'1'
    effect, = value['unknown'][0]['effects']
    assert raw[slice(*effect['value_range'])] == b'2'


def test_a_parameter_read_cannot_take_its_value_from_a_later_redefinition():
    raw, root = parsed('''package p
func f(m map[string]int){Before(m["k"]);m,err:=map[string]int{"k":2},errorValue();After(m["k"])}''')
    before, after = map_snapshots(raw, root, [read_in(raw, root, fragment)
        for fragment in ['Before(m["k"])', 'After(m["k"])']])['snapshots']
    assert not entry(before, 'k')['known'] and entry(before, 'k')['last_explicit'] is None
    assert not entry(after, 'k')['known']
    assert after['ownership_unknown'][0]['reason'] == 'whole_map_redefined'


def test_an_unmodeled_goto_does_not_turn_a_repeated_read_into_a_single_prefix():
    raw, root = parsed('''package p
func f(){m:=map[string]int{"k":1};again:Read(m["k"]);m["k"]=2;goto again}''')
    snapshot, = map_snapshots(raw, root, [read_in(raw, root, 'Read(m["k"])')])['snapshots']
    assert not entry(snapshot, 'k')['known']
    assert snapshot['ownership_unknown'][0]['reason'] == 'unmodeled_goto_control'


def test_real_retry_uses_the_second_callback_but_an_intervening_helper_stays_unknown():
    text = (Path(__file__).parent / 'fixtures/go_map_retry.go.txt').read_text()
    raw, root = parsed(text)
    reads = []
    for call in nodes(root):
        if call.type != 'call_expression':
            continue
        function = call.child_by_field_name('function')
        if raw[function.start_byte:function.end_byte] not in {b'mustRun', b'mustErr'}:
            continue
        last = call.child_by_field_name('arguments').named_children[-1]
        if last.type == 'identifier' and raw[last.start_byte:last.end_byte] == b'env':
            reads.append((last.start_byte, last.end_byte))
    first, after_write, outer = map_snapshots(raw, root, reads)['snapshots']
    assert b'panic("not yet")' in raw[slice(*entry(first, 'fail')['source_value_range'])]
    value = entry(after_write, 'fail')
    assert value['known'] and b'panic("always")' in raw[slice(*value['source_value_range'])]
    assert b'panic("not yet")' not in raw[slice(*value['source_value_range'])]
    blocked = entry(outer, 'fail')
    assert not blocked['known'] and blocked['last_explicit'] == value['last_explicit']
    assert [item['reason'] for item in blocked['unknown']] == ['map_call_effect_unknown']
    assert b'mustErr(' in raw[slice(*blocked['unknown'][0]['range'])]
    assert not outer['ownership_unknown']


def test_real_map_type_assertion_has_a_known_written_key_despite_unknown_origin():
    text = (Path(__file__).parent / 'fixtures/go_map_type_assertion.go.txt').read_text()
    raw, root = parsed(text)
    read = read_in(raw, root, 'if a["a"] != "a"', 'a')
    snapshot, = map_snapshots(raw, root, [read])['snapshots']
    value = entry(snapshot, 'a')
    assert value['known'] and raw[slice(*value['source_value_range'])] == b'"a"'
    assert raw[slice(*value['assignment_to_read']['assignment_range'])] == b'a["a"] = "a"'
    assert snapshot['unknown_contents'][0]['reason'] == 'initial_contents_not_established'


def test_real_conditional_label_write_does_not_become_an_unconditional_source_value():
    text = (Path(__file__).parent / 'fixtures/go_map_conditional.go.txt').read_text()
    raw, root = parsed(text)
    snapshot, = map_snapshots(raw, root, [read_in(raw, root, 'Labels: labels', 'labels')])['snapshots']
    value = entry(snapshot, 'com.docker.compose.project')
    assert not value['known'] and not snapshot['closed']
    event, = value['unknown']
    assert event['reason'] == 'controlled_map_write'
    assert raw[slice(*event['value_range'])] == b'project'
