"""Fixed-host ablation changes transfer direction, not available material."""
from copy import deepcopy

from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def test_supplement_root_is_not_an_independent_agent_goal():
    programs = [program('x = target(True)\nprint(x)\n'),
                program('x = target(False)\ny = observe_more(x)\nprint(y)\n')]
    projection = projected(programs, 'Support `target` and `observe_more`.')
    before = deepcopy(projection)
    pair = [{'a': 0, 'b': 1, 'common': ['target'], 'bytes': 200}]
    outcomes = {reverse: rank_uniform_materials(programs, [0], pair, projection,
        relation_unit='context_pair', reverse_transfers=reverse, budget=1)
        for reverse in (True, False)}
    targets = {reverse: {row['target'] for proof in outcome['evidence'] for row in proof['new_relations']}
               for reverse, outcome in outcomes.items()}
    assert targets[True] == {'target', 'observe_more'}
    assert targets[False] == {'target'}
    assert outcomes[False]['choices'][0]['b'] == 1
    assert projection == before


def test_agent_existing_consumer_still_receives_donor_input():
    programs = [program('x = target(True)\ny = observe_more(x)\nprint(y)\n'),
                program('x = target(False)\nprint(x)\n')]
    projection = projected(programs, 'Support `target` and `observe_more`.')
    result = rank_uniform_materials(programs, [0], [
        {'a': 0, 'b': 1, 'common': ['target'], 'bytes': 200}], projection,
        relation_unit='context_pair', reverse_transfers=False, budget=1)
    assert result['choices'][0]['b'] == 1
    assert {r['target'] for r in result['evidence'][0]['new_relations']} == {'target', 'observe_more'}
    assert any(r['target'] == 'observe_more' and r['atom'][0] == 'context_pair'
               for r in result['evidence'][0]['new_relations'])
