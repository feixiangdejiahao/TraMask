"""A shared carrier is distinct from a shared source-bound task operation."""
from copy import deepcopy
import pytest

from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def select(programs, projection, *, alignment, relations=None):
    pairs = [{'a': 0, 'b': 1, 'common': sorted(
        projection['programs'][0].keys() & projection['programs'][1].keys()),
        'bytes': sum(len(p['text'].encode()) for p in programs)}]
    return rank_uniform_materials(programs, [0], pairs, projection, budget=1,
        relation_unit='context_pair', transfer_alignment=alignment, pair_relations=relations)


@pytest.mark.parametrize('alignment', ['target', 'embedded'])
def test_same_interpreter_does_not_alone_align_embedded_operation(alignment):
    programs = [program('x = run("target(1)")\nprint(x)\n'),
                program('y = run("other(2)")\nprint(y)\n')]
    projection = projected(programs, 'Support `target`.')
    before = deepcopy(projection)
    loose = select(programs, projection, alignment='carrier')
    strict = select(programs, projection, alignment=alignment)
    assert loose['choices'][0]['b'] == 1
    assert strict['choices'][0]['b'] is None
    assert strict['summary']['relation_cells'] < loose['summary']['relation_cells']
    assert projection == before


def test_common_guest_operation_still_supplies_distinct_conditions():
    programs = [program('x = run("target(1)")\nprint(x)\n'),
                program('y = run("target(build())")\nprint(y)\n')]
    projection = projected(programs, 'Support `target`.')
    result = select(programs, projection, alignment='target')
    assert result['choices'][0]['b'] == 1


def test_explicit_cross_operation_edge_remains_independent_of_same_operation_gate():
    programs = [program('x = run("target(1)")\nprint(x)\n'),
                program('y = run("other(2)")\nprint(y)\n')]
    projection = projected(programs, 'Support `target`.')
    edge = {'target': 'embedded:target', 'port': 'input_program',
            'atom': ('explicit_context_plan', 'source-fragment-and-hole'),
            'receipt': {'programs': [p['id'] for p in programs]}}
    result = select(programs, projection, alignment='target', relations={0: [edge]})
    assert result['choices'][0]['b'] == 1
    assert result['evidence'][0]['external_relations'] == [edge]


def test_provider_comparisons_keep_the_root_argument_role():
    programs = [program('x = target(make(1), 0)\nprint(x)\n'),
                program('y = target(0, make([2,3]))\nprint(y)\n')]
    projection = projected(programs, 'Support `target`.')
    host, = projection['programs'][0]['make']
    donor, = projection['programs'][1]['make']
    assert host['target_bindings']['target'][0]['root_port'] == 'arg0'
    assert donor['target_bindings']['target'][0]['root_port'] == 'arg1'
    loose = select(programs, projection, alignment='carrier')
    strict = select(programs, projection, alignment='target')
    def comparisons(result):
        return [r['atom'][1] for e in result['evidence'] for r in e['new_relations']
                if r['atom'][0] == 'context_pair']
    assert 'make' in comparisons(loose)
    assert 'make' not in comparisons(strict)
    assert 'target' in comparisons(strict)


def test_embedded_policy_keeps_optional_flag_and_outside_target_comparisons():
    examples = [
        ([program('launch("--watch", "folder")\n'), program('launch("--once", "folder")\n')],
         'Support --watch.'),
        ([program('refine(parse("one"))\n'), program('parse(["two"])\n')],
         'Support `refine`.')]
    for programs, issue in examples:
        projection = projected(programs, issue)
        loose = select(programs, projection, alignment='carrier')
        narrower = select(programs, projection, alignment='embedded')
        assert narrower['choices'] == loose['choices']
        assert narrower['evidence'] == loose['evidence']
        assert narrower['choices'][0]['b'] == 1
