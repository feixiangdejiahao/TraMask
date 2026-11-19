"""Residual comparisons group edits without swapping individual input roles."""
from copy import deepcopy

from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def comparisons(texts, mode):
    programs = [program(text) for text in texts]
    projection = projected(programs, 'Support `target`.')
    before = deepcopy(projection)
    pairs = [{'a': a, 'b': a + 1, 'common': ['target'], 'bytes': 200}
             for a in range(0, len(programs), 2)]
    result = rank_uniform_materials(programs, list(range(0, len(programs), 2)),
        pairs, projection, relation_unit=mode, budget=10)
    assert projection == before
    return {tuple(row['atom']) for proof in result['evidence'] for row in proof['new_relations']
            if row['atom'][0] == mode}


def test_same_edit_in_different_common_contexts_is_one_comparison():
    texts = [f'x = target({flag}, {setup}())\nprint(x)\n'
             for setup in ('setup_one', 'setup_two') for flag in ('True', 'False')]
    assert len(comparisons(texts, 'context_pair')) == 2
    assert len(comparisons(texts, 'context_delta')) == 1


def test_port_changes_preserve_whole_row_correspondence():
    texts = [f'x = target({left}, {right})\nprint(x)\n'
             for left, right in [('True', 'False'), ('False', 'True'),
                                 ('True', 'True'), ('False', 'False')]]
    assert len(comparisons(texts, 'context_delta')) == 2


def test_only_reversing_both_rows_preserves_comparison_identity():
    texts = [f'x = target({left}, {right})\nprint(x)\n'
             for left, right in [('True', 'False'), ('False', 'True'),
                                 ('False', 'True'), ('True', 'False')]]
    assert len(comparisons(texts, 'context_delta')) == 1


def test_optional_argument_presence_is_retained():
    texts = ['x = target(True)\nprint(x)\n',
             'x = target(False, other())\nprint(x)\n',
             'x = target(True, other())\nprint(x)\n',
             'x = target(False)\nprint(x)\n']
    assert len(comparisons(texts, 'context_delta')) == 2
