"""Two unweighted coverage views retain source contrasts and proposed results."""
from test_eviweave_uniform_material_selection import program, projected

from eviweave.uniform_material_selection import rank_uniform_materials


def test_two_view_projection_keeps_both_distinct_views_of_a_real_pair():
    programs = [program("x=target({'mode':'base'})\nprint(x)\n"),
                program("x=target({'mode':'alternate'})\nprint(x)\n")]
    projection = projected(programs, 'Support `target`.')
    pairs = [{'a': 0, 'b': 1, 'common': ['target'], 'bytes': 200}]
    outputs = {mode: rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit=mode, budget=1) for mode in ['result_frame', 'context_pair', 'result_and_context']}
    combined = outputs['result_and_context']
    assert [(c['a'], c['b']) for c in combined['choices']] == [(0, 1)]
    rows = combined['evidence'][0]['new_relations']
    assert {(row['port'], row['atom'][0]) for row in rows} == {
        ('frame', 'result_frame'), ('comparison', 'context_pair')}
    assert combined['summary']['target_ports'] == 2
    assert combined['summary']['objective'] == 1
    assert {tuple(row['atom']) for row in rows if row['port'] == 'frame'} == {
        tuple(row['atom']) for row in outputs['result_frame']['evidence'][0]['new_relations']}


def test_identical_inputs_do_not_invent_a_second_comparison_group():
    programs = [program('x=target(1)\nprint(x)\n'), program('y=target(1)\nprint(y)\n')]
    projection = projected(programs, 'Support `target`.')
    result = rank_uniform_materials(programs, [0], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 100}], projection,
        relation_unit='result_and_context', budget=1)
    assert result['choices'][0]['b'] is None
    assert result['summary']['target_ports'] == 1
    assert all(row['atom'][0] == 'result_frame' for row in result['evidence'][0]['new_relations'])
