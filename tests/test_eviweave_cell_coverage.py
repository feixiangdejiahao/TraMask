"""Check maximum coverage against the same source-derived relation universe."""
from copy import deepcopy

from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def test_count_objective_does_not_give_rare_target_a_separate_full_reward():
    programs = [program('x = rare(True)\nprint(x)\n'), program(
        'a = target(True)\nb = target([1, 2])\nc = target({"x": False})\nprint(a, b, c)\n')]
    projection = projected(programs, 'Support `rare` and `target`.')
    before = deepcopy(projection)
    results = {objective: rank_uniform_materials(programs, [0, 1], [], projection,
        relation_unit='result_frame', budget=1, coverage_objective=objective)
        for objective in ('target_balanced', 'cell_count')}
    assert results['target_balanced']['choices'][0]['a'] == 0
    assert results['cell_count']['choices'][0]['a'] == 1
    assert results['cell_count']['summary']['relation_cells'] == results['target_balanced']['summary']['relation_cells']
    assert results['cell_count']['summary']['objective'] == len(results['cell_count']['evidence'][0]['new_relations'])
    assert projection == before


def test_repeated_cells_do_not_receive_credit_twice():
    programs = [program('x = target(True)\nprint(x)\n'),
                program('x = target(False)\nprint(x)\n')]
    projection = projected(programs, 'Support `target`.')
    result = rank_uniform_materials(programs, [0, 1], [], projection,
        relation_unit='result_frame', budget=2, coverage_objective='cell_count')
    cells = [r for proof in result['evidence'] for r in proof['new_relations']]
    assert result['summary']['objective'] == len(cells)
    assert len(cells) == len({repr(r) for r in cells})
