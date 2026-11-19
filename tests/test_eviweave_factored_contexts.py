"""Factored coverage retains source rows but intentionally loses cross-slot detail."""
import copy

from test_eviweave_context_pair_selection import experiment
from eviweave.uniform_material_selection import rank_uniform_materials


def test_port_view_merges_a_repeated_contrast_while_input_role_retains_slot_correspondence():
    programs, projection, _ = experiment([
        'target(True, first())\n', 'target([], first())\n',
        'target(True, second())\n', 'target([], second())\n',
    ])
    pairs = [{'a': a, 'b': b, 'common': ['target'],
              'bytes': len(programs[a]['text']) + len(programs[b]['text'])}
             for a, b in [(0, 1), (2, 3)]]
    original = copy.deepcopy(projection)
    results = {scope: rank_uniform_materials(programs, [0, 2], pairs, projection,
        relation_unit='context_pair', context_scope=scope, budget=10)
        for scope in ['all', 'port', 'role']}
    def comparisons(result, kind):
        return [cell['atom'] for evidence in result['evidence']
                for cell in evidence['new_relations'] if cell['atom'][0] == kind]
    assert len(comparisons(results['all'], 'context_pair')) == 2
    port_pairs = comparisons(results['port'], 'context_factor_pair')
    assert len(port_pairs) == 1 and port_pairs[0][3] == 'arg0'
    role_pairs = comparisons(results['role'], 'context_factor_pair')
    assert len(role_pairs) == 2 and all(row[3] == 'input' for row in role_pairs)
    assert projection == original
    assert len({r['summary']['targets'] for r in results.values()}) == 1
    assert len({r['summary']['target_ports'] for r in results.values()}) == 1


def test_factoring_an_observer_does_not_make_it_an_input_or_delete_its_source():
    programs, projection, pairs = experiment([
        'value = target(1)\nprint(value)\n',
        'value = target(1)\ncheck_identity(value)\n',
    ])
    result = rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit='context_pair', context_scope='role', budget=10)
    changes = [cell['atom'] for evidence in result['evidence']
               for cell in evidence['new_relations']
               if cell['atom'][0] == 'context_factor_pair']
    assert changes and {row[3] for row in changes} == {'observation'}
    assert all('check_identity' in programs[1]['text'] for _ in changes)
    assert any(row['source_profiles'] for row in result['evidence'])
