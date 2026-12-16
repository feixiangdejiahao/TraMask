"""An operation budget is independent of arbitrary port grouping."""
import math
import pytest

from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def test_target_only_pools_complete_frames_and_source_relation_cells():
    programs = [program('a=target(True)\nprint(a)\n'),
                program('b=target([1,2])\nprint(b)\n')]
    projection = projected(programs, 'Support `target`.')
    pair = {'a': 0, 'b': 1, 'common': ['target', 'print'],
            'bytes': sum(len(p['text'].encode()) for p in programs)}
    external = {0: [{'target': 'target', 'port': 'source_input',
        'atom': ('source_link', 'one'), 'receipt': {'programs': [p['id'] for p in programs]}}]}
    controls = rank_uniform_materials(programs, [0, 1], [pair], projection,
        pair_relations=external, relation_unit='context_pair', budget=1)
    pooled = rank_uniform_materials(programs, [0, 1], [pair], projection,
        pair_relations=external, relation_unit='context_pair', budget=1,
        coverage_objective='target_only')
    # Universe: two local frames, one symmetric comparison, one source link.
    # The A+B package owns A's frame, the comparison and the source link.
    assert controls['summary']['relation_cells'] == pooled['summary']['relation_cells'] == 4
    assert pooled['summary']['covered_relation_cells'] == 3
    assert controls['summary']['objective'] == pytest.approx(math.sqrt((2 / 3 + 1) / 2))
    assert pooled['summary']['objective'] == pytest.approx(math.sqrt(3 / 4))
    assert pooled['atom_table'] == controls['atom_table']
    assert pooled['evidence'] == controls['evidence']
