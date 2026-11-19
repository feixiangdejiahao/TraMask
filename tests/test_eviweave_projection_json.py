"""The projection JSON boundary restores the selection view's structural keys."""
import json

from eviweave.field_owner_roots import coalesce_field_roots
from eviweave.material_connection_search import restore_projection
from eviweave.uniform_material_selection import rank_uniform_materials
from test_eviweave_context_graft_domain import prepare, host, donor
from test_eviweave_field_owner_roots import projection


def test_owned_tree_signatures_round_trip_without_changing_selected_packages():
    programs, projected, _, _ = prepare([host(), donor()])
    restored = restore_projection(json.loads(json.dumps(projected)))
    assert [row['signature'] for operations in restored['programs'] for rows in operations.values() for row in rows] == [
        row['signature'] for operations in projected['programs'] for rows in operations.values() for row in rows]
    first = rank_uniform_materials(programs, [0], [], projected, relation_unit='context_pair')
    second = rank_uniform_materials(programs, [0], [], restored, relation_unit='context_pair')
    assert first['choices'] == second['choices']
    assert first['atom_table'] == second['atom_table']
    assert first['summary'] == second['summary']


def test_field_alias_roots_restore_to_the_same_public_target_identity():
    p, original = projection("render({'tracks':'one','mode':'two'})\n")
    projected, _ = coalesce_field_roots(original)
    restored = restore_projection(json.loads(json.dumps(projected)))
    row, = restored['programs'][0]['render']
    assert {alias['root'] for alias in row['receipt']['field_root_aliases']} == set(row['targets'])
    assert {alias['target'] for alias in row['receipt']['field_root_aliases']} == {('public_field','mode'),('public_field','tracks')}
    first = rank_uniform_materials([p], [0], [], projected, relation_unit='context_pair')
    second = rank_uniform_materials([p], [0], [], restored, relation_unit='context_pair')
    assert first['choices'] == second['choices'] and first['summary'] == second['summary']
