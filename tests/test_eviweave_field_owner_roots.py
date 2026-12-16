from copy import deepcopy
import hashlib
import json

import pytest

from eviweave.field_owner_roots import coalesce_field_roots
from eviweave.material_connection_search import restore_projection
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.source_adapter_roots import reanchor_external_relations
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from test_eviweave_source_adapter_roots import capture


def projection(text, issue='Support `tracks` and `mode`.'):
    p = {'id': hashlib.sha256(text.encode()).hexdigest(), 'text': text,
         'path': '/audit/probe.py', 'name': 'probe', 'parts': []}
    analysis = program_profile(p, collect_material_facts=True)
    projected = project_material_ports([p], [analysis],
        public_guidance(issue, ''), fact_port_binding='source')
    return p, projected


def test_same_owned_slot_coalesces_cells_and_budget_without_changing_input_or_alias_sources():
    p, original = projection("r=render({'tracks':'one','mode':'two'})\nobserve(r)\n")
    before = deepcopy(original)
    updated, census = coalesce_field_roots(original)
    old, = original['programs'][0]['render']
    row, = updated['programs'][0]['render']
    assert original == before
    assert row['targets'] == (('public_input', 'render', 'arg0'),)
    assert row['ports'] == old['ports'] and row['signature'] == old['signature']
    assert row['receipt']['public_field_sources'] == old['receipt']['public_field_sources']
    aliases = row['receipt']['field_root_aliases']
    assert {a['target'] for a in aliases} == {('public_field', 'tracks'), ('public_field', 'mode')}
    assert [s for a in aliases for s in a['sources']] == old['receipt']['public_field_sources']
    assert census['coalesced_field_targets'] == 2 and census['merged_field_targets'] == 1
    before_rank = rank_uniform_materials([p], [0], [], original, relation_unit='context_pair')
    after_rank = rank_uniform_materials([p], [0], [], updated, relation_unit='context_pair')
    assert before_rank['summary']['targets'] == before_rank['summary']['relation_cells'] == 2
    assert after_rank['summary']['targets'] == after_rank['summary']['relation_cells'] == 1


def test_additional_public_alias_of_unchanged_input_cannot_add_selection_credit():
    p, original = projection("r=render({'tracks':'one','mode':'two'})\nobserve(r)\n")
    fewer = deepcopy(original)
    fewer['programs'][0]['render'][0]['targets'] = (('public_field', 'tracks'),)
    both, _ = coalesce_field_roots(original)
    one, _ = coalesce_field_roots(fewer)
    ranks = [rank_uniform_materials([p], [0], [], view, relation_unit='context_pair')
             for view in (one, both)]
    assert ranks[0]['choices'] == ranks[1]['choices']
    assert ranks[0]['atom_table'] == ranks[1]['atom_table']
    assert ranks[0]['summary'] == ranks[1]['summary']


def test_different_owned_slots_and_apis_remain_distinct():
    _, original = projection("render({'tracks':'one'},{'mode':'two'})\n"
                             "other({'tracks':'three'})\n")
    updated, census = coalesce_field_roots(original)
    assert updated['programs'][0]['render'][0]['targets'] == (
        ('public_input', 'render', 'arg0'), ('public_input', 'render', 'arg1'))
    assert updated['programs'][0]['other'][0]['targets'] == (('public_input', 'other', 'arg0'),)
    assert census['distinct_api_slot_roots'] == 3 and census['merged_field_targets'] == 0


@pytest.mark.parametrize('coalescence', ['owner', 'field_component'])
def test_ambiguous_unknown_and_explicitly_mapped_fields_keep_original_targets(coalescence):
    def assert_unknown(original, updated, census, reason):
        assert census['unresolved'][0]['reason'] == reason
        if coalescence == 'owner':
            assert updated == original
        else:
            old, = original['programs'][0]['render']
            row, = updated['programs'][0]['render']
            assert row['targets'] == (('public_fields', ('tracks',)),)
            assert row['ports'] == old['ports'] and row['signature'] == old['signature']
            assert row['target_bindings'] == old['target_bindings']
            alias, = row['receipt']['field_root_aliases']
            assert alias['target'] == ('public_field', 'tracks')
            assert alias['owner_unresolved'] == reason
            assert alias['sources'] == old['receipt']['public_field_sources']

    _, ambiguous = projection("render({'tracks':'one'},{'tracks':'two'})\n")
    updated, census = coalesce_field_roots(ambiguous, coalescence=coalescence)
    assert_unknown(ambiguous, updated, census, 'field_source_has_multiple_owners')
    for port, expected in [(None, 'field_source_has_no_owner'),
                           ('input_unresolved', 'field_source_owner_unresolved')]:
        _, original = projection("render({'tracks':'one'})\n")
        row = original['programs'][0]['render'][0]
        row['receipt']['public_field_sources'] = ([] if port is None else
            [{**s, 'port': port} for s in row['receipt']['public_field_sources']])
        updated, census = coalesce_field_roots(original, coalescence=coalescence)
        assert_unknown(original, updated, census, expected)
    _, original = projection("render({'tracks':'one'})\n")
    original['programs'][0]['render'][0]['target_bindings'][('public_field', 'tracks')] = [
        {'root_port': 'receiver', 'basis': 'explicit_provider_mapping'}]
    updated, census = coalesce_field_roots(original, coalescence=coalescence)
    assert_unknown(original, updated, census, 'explicit_target_mapping')


def test_external_definition_reanchors_to_new_input_root_with_actual_occurrence_field_sources(monkeypatch):
    body = ("from library import render\nfirst={'tracks':'one','mode':'left'}\nrender(first)\n"
            "second={'tracks':'two','mode':'right'}\nrender(second)\n")
    captured = capture(monkeypatch, body, 'Support `tracks` and `mode`.')
    original = deepcopy(captured)
    updated, _ = coalesce_field_roots(captured['projection'])
    result = reanchor_external_relations(**{**captured, 'projection': updated})
    assert captured == original
    rows = [r for rows in result['pair_relations'].values() for r in rows]
    target = ('public_input', 'library.render', 'arg0')
    assert {r['target'] for r in rows} == {target}
    anchors = [a for r in rows for a in r['root_association']['anchors']]
    assert {a['root_port'] for a in anchors} == {'arg0'}
    assert {a['basis'] for a in anchors} == {'owned_public_input'}
    receipts = [a['source_receipt'] for a in anchors]
    assert {r['field'] for r in receipts} == {'tracks', 'mode'}
    assert {body[slice(*r['range'])] for r in receipts} == {"'tracks':'one'", "'mode':'left'"}
    assert all(r['range'][1] < body.index('render(first)') for r in receipts)
    archived = restore_projection(json.loads(json.dumps(updated)))
    restored = reanchor_external_relations(**{**captured, 'projection': archived})
    assert json.dumps(restored, sort_keys=True) == json.dumps(result, sort_keys=True)


def test_component_has_one_cell_budget_for_coowned_fields_and_owner_default_is_unchanged():
    p, original = projection("r=render({'tracks':'one','mode':'two'})\nobserve(r)\n")
    before = deepcopy(original)
    assert coalesce_field_roots(original) == coalesce_field_roots(original, coalescence='owner')
    updated, census = coalesce_field_roots(original, coalescence='field_component')
    assert original == before
    old, = original['programs'][0]['render']
    row, = updated['programs'][0]['render']
    target = ('public_fields', ('mode', 'tracks'))
    assert row['targets'] == (target,)
    assert row['ports'] == old['ports'] and row['signature'] == old['signature']
    aliases = row['receipt']['field_root_aliases']
    assert {a['root'] for a in aliases} == {target}
    assert [s for a in aliases for s in a['sources']] == old['receipt']['public_field_sources']
    assert census['co_owner_edges'] == [('mode', 'tracks')]
    ranked = rank_uniform_materials([p], [0], [], updated, relation_unit='context_pair')
    assert ranked['summary']['targets'] == ranked['summary']['relation_cells'] == 1


def test_component_shares_budget_across_apis_while_full_cells_keep_both_apis():
    p, original = projection("first({'tracks':'one','mode':'two'})\n"
                             "second({'tracks':'one','mode':'two'})\n")
    owner, _ = coalesce_field_roots(original)
    component, _ = coalesce_field_roots(original, coalescence='field_component')
    before = rank_uniform_materials([p], [0], [], owner, relation_unit='context_pair')
    after = rank_uniform_materials([p], [0], [], component, relation_unit='context_pair')
    assert before['summary']['targets'] == 2 and after['summary']['targets'] == 1
    assert before['summary']['relation_cells'] == after['summary']['relation_cells'] == 2
    cells = after['evidence'][0]['new_relations']
    assert {cell['atom'][1] for cell in cells} == {'first', 'second'}
    assert {cell['target'] for cell in cells} == {('public_fields', ('mode', 'tracks'))}


def test_fields_without_same_owner_contact_stay_separate_components():
    _, original = projection("first({'tracks':'one'},{'mode':'two'})\n"
                             "other({'tracks':'three'})\n")
    updated, census = coalesce_field_roots(original, coalescence='field_component')
    assert census['co_owner_edges'] == []
    assert census['field_components'] == [('public_fields', ('mode',)), ('public_fields', ('tracks',))]
    assert updated['programs'][0]['first'][0]['targets'] == (
        ('public_fields', ('mode',)), ('public_fields', ('tracks',)))
    assert updated['programs'][0]['other'][0]['targets'] == (('public_fields', ('tracks',)),)


def test_component_uses_transitive_coowner_links_but_does_not_link_an_ambiguous_owner():
    _, original = projection("first({'tracks':'one','mode':'two'})\n"
        "second({'mode':'two','shade':'dark'})\n"
        "third({'solo':1})\n",
        'Support `tracks`, `mode`, `shade` and `solo`.')
    updated, census = coalesce_field_roots(original, coalescence='field_component')
    target = ('public_fields', ('mode', 'shade', 'tracks'))
    assert updated['programs'][0]['first'][0]['targets'] == (target,)
    assert updated['programs'][0]['second'][0]['targets'] == (target,)
    assert updated['programs'][0]['third'][0]['targets'] == (('public_fields', ('solo',)),)
    assert len(census['field_components']) == 2
    _, ambiguous = projection("render({'tracks':'one','mode':'two'},{'tracks':'three'})\n")
    updated, _ = coalesce_field_roots(ambiguous, coalescence='field_component')
    assert updated['programs'][0]['render'][0]['targets'] == (
        ('public_fields', ('mode',)), ('public_fields', ('tracks',)))


def test_component_external_anchor_port_comes_from_each_exact_alias_source(monkeypatch):
    body = ("from library import render\nrender({'tracks':'one'},{'mode':'left'})\n"
            "other({'tracks':'two','mode':'right'})\n")
    captured = capture(monkeypatch, body, 'Support `tracks` and `mode`.')
    original = deepcopy(captured)
    updated, _ = coalesce_field_roots(captured['projection'], coalescence='field_component')
    result = reanchor_external_relations(**{**captured, 'projection': updated})
    assert captured == original
    rows = [r for rows in result['pair_relations'].values() for r in rows]
    assert {r['target'] for r in rows} == {('public_fields', ('mode', 'tracks'))}
    assert {r['port'] for r in rows} == {'arg0', 'arg1'}
    anchors = [a for r in rows for a in r['root_association']['anchors']]
    assert {(a['source_receipt']['field'], a['root_port']) for a in anchors} == {
        ('tracks', 'arg0'), ('mode', 'arg1')}
    assert {a['operation_api'] for a in anchors} == {'library.render'}
    assert {a['basis'] for a in anchors} == {'owned_public_fields'}
    assert {body[slice(*a['source_receipt']['range'])] for a in anchors} == {
        "'tracks':'one'", "'mode':'left'"}
    archived = restore_projection(json.loads(json.dumps(updated)))
    restored = reanchor_external_relations(**{**captured, 'projection': archived})
    assert json.dumps(restored, sort_keys=True) == json.dumps(result, sort_keys=True)


def test_unknown_coalescence_is_a_program_error():
    _, original = projection("render({'tracks':'one'})\n")
    with pytest.raises(ValueError, match='unknown'):
        coalesce_field_roots(original, coalescence='unknown')
