"""A donor's best host can change after the other budget slots are filled."""
import pytest

from eviweave.uniform_material_selection import rank_uniform_materials
from test_eviweave_uniform_material_selection import program, projected


def offers():
    programs = [program('one()\n'), program('two()\n'), program('three()\n'),
                program('first()\n'), program('second()\n')]
    projection = projected(programs, 'Preserve object relationships.')
    pairs = [{'a': a, 'b': b, 'common': [], 'bytes': size}
             for a, b, size in [(0, 3, 10), (1, 3, 20), (2, 4, 30)]]
    relations = {index: [{'target': 'result', 'port': 'value', 'atom': ('available', atom),
                          'receipt': {'material_pair': index}}
                         for atom in atoms]
                 for index, atoms in enumerate([(1, 2, 3, 4, 5), (6, 7, 8), (1, 2, 3, 4, 9)])}
    return programs, projection, pairs, relations


def test_refinement_reassigns_only_the_host_using_the_original_coverage_objective():
    programs, projection, pairs, relations = offers()
    args = dict(pair_relations=relations, budget=2, reuse_supplement=False)
    control = rank_uniform_materials(programs, [0, 1, 2], pairs, projection, **args)
    refined = rank_uniform_materials(programs, [0, 1, 2], pairs, projection,
                                    refine_hosts=True, **args)
    assert [(c['a'], c['b']) for c in control['choices']] == [(0, 3), (2, 4)]
    assert [(c['a'], c['b']) for c in refined['choices']] == [(1, 3), (2, 4)]
    assert refined['summary']['covered_relation_cells'] == 8
    assert refined['summary']['objective'] > control['summary']['objective']
    assert refined['summary']['relation_cells'] == control['summary']['relation_cells'] == 9
    assert refined['summary']['candidate_packages'] == control['summary']['candidate_packages']
    assert refined['atom_table'] == control['atom_table']
    assert [row['pair_index'] for row in refined['evidence']] == [1, 2]
    assert [row['new_relation_count'] for row in refined['evidence']] == [3, 5]
    change, = refined['summary']['host_reassignments']
    assert change['leave_one_out_gain_after'] > change['leave_one_out_gain_before']
    assert change['before']['b'] == change['after']['b'] == 3


def test_repeated_run_and_already_optimal_single_slot_are_stable():
    programs, projection, pairs, relations = offers()
    args = dict(pair_relations=relations, budget=1, reuse_supplement=False, refine_hosts=True)
    first = rank_uniform_materials(programs, [0, 1, 2], pairs, projection, **args)
    second = rank_uniform_materials(programs, [0, 1, 2], pairs, projection, **args)
    assert first == second
    assert first['summary']['host_reassignments'] == []


@pytest.mark.parametrize('extra', [{'reuse_supplement': True}, {'reuse_agent': False},
                                   {'selection_cost': 'source_bytes'}, {'selection_intents': {}}])
def test_refinement_does_not_silently_drop_other_selection_constraints(extra):
    programs, projection, pairs, relations = offers()
    args = dict(pair_relations=relations, reuse_supplement=False, refine_hosts=True)
    args.update(extra)
    with pytest.raises(ValueError, match='Host refinement'):
        rank_uniform_materials(programs, [0, 1, 2], pairs, projection, **args)
