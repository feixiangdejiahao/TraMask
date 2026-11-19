"""A global field quotient preserves budgets even at unknown-owner calls."""
from copy import deepcopy
import json

from eviweave.field_owner_roots import coalesce_field_roots
from eviweave.material_connection_search import restore_projection
from eviweave.source_adapter_roots import reanchor_external_relations
from eviweave.program_ranking import public_guidance
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from test_eviweave_field_owner_roots import projection
from test_eviweave_source_adapter_roots import capture


def test_one_field_keeps_one_budget_with_a_supported_and_an_ambiguous_call():
    p, original = projection("first({'tracks':1})\nsecond({'tracks':2},{'tracks':3})\n",
                             'Support `tracks`.')
    before = deepcopy(original)
    updated, census = coalesce_field_roots(original, coalescence='field_component')
    assert original == before
    assert {target for rows in updated['programs'][0].values() for row in rows
            for target in row['targets']} == {('public_fields', ('tracks',))}
    old = rank_uniform_materials([p], [0], [], original, relation_unit='context_pair')
    new = rank_uniform_materials([p], [0], [], updated, relation_unit='context_pair')
    assert old['summary']['targets'] == new['summary']['targets'] == 1
    assert old['summary']['relation_cells'] == new['summary']['relation_cells'] == 2
    row, = updated['programs'][0]['second']
    alias, = row['receipt']['field_root_aliases']
    assert alias['owner_unresolved'] == 'field_source_has_multiple_owners'
    assert {source['port'] for source in alias['sources']} == {'arg0', 'arg1'}
    assert census['co_owner_edges'] == []


def test_ambiguous_field_never_connects_its_labels_to_another_supported_field():
    _, original = projection("first({'tracks':1})\n"
                             "second({'tracks':2,'mode':3},{'tracks':4})\n")
    updated, census = coalesce_field_roots(original, coalescence='field_component')
    assert census['co_owner_edges'] == []
    assert census['field_components'] == [('public_fields', ('mode',)),
                                          ('public_fields', ('tracks',))]
    row, = updated['programs'][0]['second']
    assert set(row['targets']) == set(census['field_components'])
    assert updated['programs'][0]['first'][0]['targets'] == (('public_fields', ('tracks',)),)


def test_component_unknown_owner_keeps_both_actual_external_source_ports(monkeypatch):
    body = "from library import render\nrender({'tracks':'one'},{'tracks':'two'})\n"
    captured = capture(monkeypatch, body, 'Support `tracks`.')
    source_owned = project_material_ports(captured['programs'], captured['analyses'],
        public_guidance('Support `tracks`.', ''), fact_port_binding='source')
    updated, _ = coalesce_field_roots(source_owned, coalescence='field_component')
    result = reanchor_external_relations(**{**captured, 'projection': updated})
    rows = [row for rows in result['pair_relations'].values() for row in rows]
    assert {row['target'] for row in rows} == {('public_fields', ('tracks',))}
    anchors = [anchor for row in rows for anchor in row['root_association']['anchors']]
    assert {anchor['root_port'] for anchor in anchors} == {'arg0', 'arg1'}
    assert {body[slice(*anchor['source_receipt']['range'])] for anchor in anchors} == {
        "'tracks':'one'", "'tracks':'two'"}
    assert all(anchor['basis'] == 'owned_public_fields' for anchor in anchors)


def test_component_with_no_source_owner_keeps_the_label_but_grants_no_external_root(monkeypatch):
    body = "from library import render\nrender({'tracks':'one'})\n"
    captured = capture(monkeypatch, body, 'Support `tracks`.')
    original = deepcopy(captured['projection'])
    original['programs'][0]['library.render'][0]['receipt']['public_field_sources'] = []
    updated, _ = coalesce_field_roots(original, coalescence='field_component')
    row, = updated['programs'][0]['library.render']
    alias, = row['receipt']['field_root_aliases']
    assert row['targets'] == (('public_fields', ('tracks',)),)
    assert alias['owner_unresolved'] == 'field_source_has_no_owner' and alias['sources'] == []
    result = reanchor_external_relations(**{**captured, 'projection': updated})
    assert result['pair_relations'] == {}
    assert result['unrooted']
    assert any(item['target'] == ('public_fields', ('tracks',)) for item in result['unowned_targets'])


def test_unresolved_source_port_is_retained_as_unknown_without_external_credit(monkeypatch):
    body = "from library import render\nrender({'tracks':'one'})\n"
    captured = capture(monkeypatch, body, 'Support `tracks`.')
    original = deepcopy(captured['projection'])
    sources = original['programs'][0]['library.render'][0]['receipt']['public_field_sources']
    for record in sources:
        record['port'] = 'input_unresolved'
    updated, _ = coalesce_field_roots(original, coalescence='field_component')
    restored = restore_projection(json.loads(json.dumps(updated)))
    row, = restored['programs'][0]['library.render']
    alias, = row['receipt']['field_root_aliases']
    assert alias['owner_unresolved'] == 'field_source_owner_unresolved'
    assert json.dumps(alias['sources'], sort_keys=True) == json.dumps(sources, sort_keys=True)
    result = reanchor_external_relations(**{**captured, 'projection': restored})
    assert result['pair_relations'] == {}
    assert result['unrooted']
    assert any(item['target'] == ('public_fields', ('tracks',)) for item in result['unowned_targets'])
