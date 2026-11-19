"""Caller values and current field ownership survive map-source refinement."""
from pathlib import Path

import pytest

from eviweave.go_map_snapshots import map_snapshots
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports
from test_eviweave_map_read_profiles import syntax


def states(text, name):
    raw = text.encode()
    root, nodes = syntax(raw)
    reads = []
    for node in nodes:
        if node.type != 'identifier' or raw[node.start_byte:node.end_byte].decode() != name:
            continue
        parent = node.parent
        if parent.type == 'argument_list':
            reads.append((node.start_byte, node.end_byte))
        elif parent.type == 'index_expression' and parent.child_by_field_name('operand') == node:
            reads.append((node.start_byte, node.end_byte))
    return {tuple(row['read_range']): row for row in map_snapshots(raw, root, reads)['snapshots']}


def profile(text, variable='m'):
    p = {'id': 'map-review', 'path': 'map.go', 'text': text}
    return p, program_profile(p, map_read_states=states(text, variable))


def test_unmodified_formal_map_preserves_the_real_callers_literal_source():
    text = '''package p
func helper(m map[string]string){Sink(m["k"])}
func f(){m:=map[string]string{"k":"Caller()"};helper(m)}'''
    _, analysis = profile(text)
    sink, = [item for item in analysis['occurrences'] if item['api'] == 'Sink']
    argument, = [item for item in sink['input_sources'] if item['slot'] == 'arg0']
    assert [text.encode()[slice(*span)] for span in argument['literal_ranges']] == [b'"Caller()"']


@pytest.mark.parametrize('extra', ['', ',1'])
def test_known_readonly_map_keeps_its_source_owned_public_field_root(extra):
    text = 'package p\nfunc f(){cfg:=map[string]string{"mode":"json"};Apply(cfg' + extra + ')}'
    p, analysis = profile(text, 'cfg')
    projection = project_material_ports([p], [analysis], public_guidance('Support `mode`.', ''),
                                        fact_port_binding='source')
    row, = projection['programs'][0]['Apply']
    assert ('public_field', 'mode') in row['targets']
    field, = [fact for fact in analysis['operation_sources']['Apply'][0]['input_relations']
               if fact[0] == ('field_choice', 'mode', ('string', 'json'))]
    assert text.encode()[field[1]:field[2]] == b'"mode":"json"'


def test_formal_local_strong_write_is_not_replaced_by_the_callers_old_value():
    text = '''package p
func helper(m map[string]string){m["k"]="Updated()";Sink(m)}
func f(){m:=map[string]string{"k":"Caller()"};helper(m)}'''
    _, analysis = profile(text)
    sink = repr(analysis['operations']['Sink'])
    assert 'Updated' in sink and 'Caller' not in sink


def test_formal_intervening_call_does_not_resurrect_the_callers_old_value():
    text = '''package p
func helper(m map[string]string){Mutate(m);Sink(m)}
func f(){m:=map[string]string{"k":"Caller()"};helper(m)}'''
    _, analysis = profile(text)
    sink = repr(analysis['operations']['Sink'])
    assert 'Caller' not in sink and 'map_call_effect_unknown' in sink


def test_real_retry_callers_retain_distinct_callback_sources_and_outer_unknown():
    text = (Path(__file__).parent / 'fixtures/go_map_retry.go.txt').read_text()
    raw = text.encode()
    _, analysis = profile(text, 'env')
    callers = [item for item in analysis['occurrences'] if item['api'] in {'mustRun', 'mustErr'}]
    first, rewritten, outer = callers[:3]

    def providers(occurrence):
        argument, = [source for source in occurrence['input_sources'] if source['slot'] == 'arg2']
        return [(api, raw[begin:end]) for api, begin, end in argument['operation_ranges']]

    assert providers(first) == [('panic', b'panic("not yet")')]
    assert providers(rewritten) == [('panic', b'panic("always")')]
    assert providers(outer) == []
    outer_state, = [state for state in analysis['map_read_states']
                    if outer['range'][0] < state['read_range'][0]
                    and state['read_range'][1] < outer['range'][1]]
    fail, = [entry for entry in outer_state['entries']
             if entry['key'] == ('string_bytes', b'fail'.hex())]
    assert not fail['known']
    assert b'panic("always")' in raw[slice(*fail['last_explicit']['value_range'])]
    assert any(issue['reason'] == 'map_call_effect_unknown' for issue in fail['unknown'])


@pytest.mark.parametrize('barrier', ['', 'Mutate(cfg);'])
def test_public_field_fact_uses_the_current_assignment_and_never_unknown_history(barrier):
    text = ('package p\nfunc f(){cfg:=map[string]string{"mode":"old"};'
            'cfg["mode"]="json";' + barrier + 'Apply(cfg,1)}')
    p, analysis = profile(text, 'cfg')
    projection = project_material_ports([p], [analysis], public_guidance('Support `mode`.', ''),
                                        fact_port_binding='source')
    row, = projection['programs'][0]['Apply']
    facts = [fact for fact in analysis['operation_sources']['Apply'][0]['input_relations']
             if fact[0][0] == 'field_choice']
    if barrier:
        assert not facts
        assert ('public_field', 'mode') not in row['targets']
    else:
        fact, = facts
        assert fact[0] == ('field_choice', 'mode', ('string', 'json'))
        assert text.encode()[fact[1]:fact[2]] == b'cfg["mode"]="json"'
        assert ('public_field', 'mode') in row['targets']
