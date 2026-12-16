"""A donor budget may change selection, never its evidence or pair domain."""
from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def test_one_supplement_can_serve_two_hosts_but_diversity_constraint_uses_it_once():
    programs = [program('target(True)\n'), program('target(make())\n'),
                program('target([1,2])\n')]
    projection = projected(programs, 'Support `target`.')
    pairs = [{'a': a, 'b': 2, 'common': ['target'],
              'bytes': len(programs[a]['text']) + len(programs[2]['text'])} for a in [0, 1]]
    def select(reuse):
        return rank_uniform_materials(programs, [0, 1], pairs, projection, budget=3,
                                      relation_unit='context_pair', reuse_supplement=reuse)
    unconstrained, diverse = select(True), select(False)
    assert sum(c['b'] == 2 for c in unconstrained['choices']) == 2
    assert sum(c['b'] == 2 for c in diverse['choices']) == 1
    assert any(c['b'] is None for c in diverse['choices'])
    assert diverse['summary']['candidate_packages'] == unconstrained['summary']['candidate_packages']
    assert diverse['summary']['relation_cells'] == unconstrained['summary']['relation_cells']
    assert diverse['atom_table'] == unconstrained['atom_table']


def test_agent_host_can_recur_with_different_supplements():
    programs = [program('target(True)\n'), program('target(make())\n'),
                program('target([1,2])\n')]
    projection = projected(programs, 'Support `target`.')
    pairs = [{'a': 0, 'b': b, 'common': ['target'],
              'bytes': len(programs[0]['text']) + len(programs[b]['text'])} for b in [1, 2]]
    result = rank_uniform_materials(programs, [0], pairs, projection, budget=3,
                                   relation_unit='context_pair', reuse_supplement=False)
    assert {c['b'] for c in result['choices'] if c['b'] is not None} == {1, 2}
    assert all(c['a'] == 0 for c in result['choices'])


def test_host_diversity_is_a_selection_constraint_not_lossless_deduplication():
    programs = [program('target(True)\n'), program('target(make())\n'),
                program('target([1,2])\n')]
    projection = projected(programs, 'Support `target`.')
    pairs = [{'a': 0, 'b': b, 'common': ['target'],
              'bytes': len(programs[0]['text']) + len(programs[b]['text'])} for b in [1, 2]]
    control = rank_uniform_materials(programs, [0], pairs, projection, budget=3,
                                     relation_unit='context_pair', reuse_supplement=False)
    limited = rank_uniform_materials(programs, [0], pairs, projection, budget=3,
                                     relation_unit='context_pair', reuse_supplement=False,
                                     reuse_agent=False)
    assert len(limited['choices']) == 1
    assert limited['summary']['covered_relation_cells'] < control['summary']['covered_relation_cells']
    assert limited['summary']['candidate_packages'] == control['summary']['candidate_packages']
    assert limited['summary']['relation_cells'] == control['summary']['relation_cells']
    assert limited['atom_table'] == control['atom_table']


def test_relation_diversity_groups_same_projected_host_across_history_versions():
    programs = [program('target(True)\n'), program('# later revision\ntarget(True)\n'),
                program('target(unoffered())\n'), program('target(make())\n'),
                program('target([1,2])\n')]
    projection = projected(programs, 'Support `target`.')
    pairs = [{'a': a, 'b': b, 'common': ['target'],
              'bytes': len(programs[a]['text']) + len(programs[b]['text'])}
             for a, b in [(0, 3), (1, 4)]]
    def select(unit):
        return rank_uniform_materials(programs, [0, 1, 2], pairs, projection,
            a_only_indices=[], budget=3, relation_unit='context_pair',
            reuse_agent=False, agent_diversity_unit=unit)
    separate, grouped = select('program'), select('relations')
    assert len(separate['choices']) == 2
    assert len(grouped['choices']) == 1
    assert grouped['summary']['relation_cells'] == separate['summary']['relation_cells']
    assert grouped['atom_table'] == separate['atom_table']


def test_empty_local_projection_does_not_merge_distinct_state_relation_hosts():
    programs = [program('query("a")\n'), program('query("b")\n'), program('remove(node)\n')]
    projection = projected(programs, 'Preserve object relationships.')
    assert not any(row['targets'] for ops in projection['programs']
                   for rows in ops.values() for row in rows)
    pairs = [{'a': a, 'b': 2, 'common': [], 'bytes': 30} for a in [0, 1]]
    external = {i: [{'target': 'shared_state', 'port': 'receiver',
                     'atom': ('state_consumer_plan', i), 'receipt': {}}] for i in [0, 1]}
    result = rank_uniform_materials(programs, [0, 1], pairs, projection,
        pair_relations=external, relation_unit='context_pair', budget=2,
        reuse_agent=False, agent_diversity_unit='relations')
    assert {c['a'] for c in result['choices']} == {0, 1}
