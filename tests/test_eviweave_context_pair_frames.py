from copy import deepcopy

import pytest

from eviweave.input_context_selection import context_frame_offers
from eviweave.uniform_material_selection import rank_uniform_materials
from test_eviweave_input_context_selection import prepare


def example(natural=False):
    texts = [
        'const r=consume(<article quota={3}/>, {screen:11}); observe(r);',
        'const r=other(<section><article/><aside>end</aside></section>); observe(r);',
    ]
    if natural:
        texts.append('const r=consume(<section><article quota={3}/><aside>end</aside></section>, {screen:11}); observe(r);')
    programs, projection, sidecars, hosts, _ = prepare(texts)
    pairs = [{'a': 0, 'b': b, 'common': ['consume'] if b == 2 else [],
              'bytes': len(programs[0]['text']) + len(programs[b]['text'])}
             for b in range(1, len(programs))]
    frames, _ = context_frame_offers(sidecars, hosts, pairs)
    return programs, projection, pairs, frames


def rank(programs, projection, pairs, **options):
    return rank_uniform_materials(programs, [0], pairs, projection,
                                  relation_unit='context_pair', budget=10, **options)


def test_unchanged_after_has_no_new_cell_or_local_after_credit():
    programs, projection, pairs, frames = example()
    frame, = frames[0]
    host, = projection['programs'][0]['consume']
    frame['ports'] = host['ports']
    before = rank(programs, projection, pairs)
    after = rank(programs, projection, pairs, pair_frames=frames)
    assert after['choices'] == before['choices']
    assert after['atom_table'] == before['atom_table']
    assert after['summary']['relation_cells'] == before['summary']['relation_cells']
    assert after['summary']['zero_addition_AB'] == 1


def test_graft_and_equal_natural_donor_share_the_existing_context_pair_cell():
    programs, projection, pairs, frames = example(natural=True)
    frame, = frames[0]
    host, = projection['programs'][0]['consume']
    natural, = projection['programs'][2]['consume']
    assert frame['ports'] == natural['ports']
    # The adapter copies this stale host signature; encoding must rebuild it.
    assert frame['signature'] == host['signature'] != natural['signature']
    before = rank(programs, projection, pairs)
    after = rank(programs, projection, pairs, pair_frames={0: frames[0]})
    assert after['summary']['relation_cells'] == before['summary']['relation_cells'] == 2
    pairs_added = [cell for item in after['evidence'] for cell in item['new_relations']
                   if cell['atom'][0] == 'context_pair']
    assert len(pairs_added) == 1
    assert all(cell['port'] == 'frame' and cell['target'] == 'consume'
               for item in after['evidence'] for cell in item['new_relations'])


def test_equal_after_with_another_receipt_does_not_add_credit():
    programs, projection, pairs, frames = example()
    before = rank(programs, projection, pairs, pair_frames=frames)
    duplicate = deepcopy(frames[0][0])
    duplicate['receipt']['review_note'] = 'Same after recipe, another receipt.'
    after = rank(programs, projection, pairs, pair_frames={0: [frames[0][0], duplicate]})
    assert after['choices'] == before['choices']
    assert after['atom_table'] == before['atom_table']
    assert after['summary']['relation_cells'] == before['summary']['relation_cells']
    assert after['summary']['explicit_frame_offers'] == 2


def test_frame_cannot_borrow_the_host_row_of_another_agent():
    programs, projection, sidecars, hosts, _ = prepare([
        'const r=consume(<article quota={3}/>); observe(r);',
        'const r=other(<section><article/></section>); observe(r);',
        'const r=consume(<article quota={7}/>); observe(r);',
    ])
    wrong_pair = [{'a': 2, 'b': 1, 'common': [], 'bytes': 300}]
    frames, _ = context_frame_offers(sidecars, hosts, wrong_pair)
    actual_pair = [{'a': 0, 'b': 1, 'common': [], 'bytes': 300}]
    with pytest.raises(ValueError, match='exactly one host row of pair A'):
        rank(programs, projection, actual_pair, pair_frames=frames)


def test_ambiguous_actual_host_receipt_is_not_resolved_by_row_order():
    programs, projection, pairs, frames = example()
    host, = projection['programs'][0]['consume']
    projection['programs'][0]['consume'].append(deepcopy(host))
    with pytest.raises(ValueError, match='exactly one host row of pair A'):
        rank(programs, projection, pairs, pair_frames=frames)


@pytest.mark.parametrize('targets', [(), ('other',)])
def test_deleted_host_target_and_new_unowned_target_earn_no_credit(targets):
    programs, projection, pairs, frames = example()
    frames[0][0]['targets'] = targets
    frames[0][0]['target_bindings'] = {}
    before = rank(programs, projection, pairs)
    after = rank(programs, projection, pairs, pair_frames=frames)
    assert after['choices'] == before['choices']
    assert after['summary']['relation_cells'] == before['summary']['relation_cells']
    assert not any(cell['atom'][0] == 'context_pair'
                   for item in after['evidence'] for cell in item['new_relations'])


def test_context_frame_requires_the_explicit_host_receipt():
    programs, projection, pairs, frames = example()
    del frames[0][0]['receipt']['host']
    with pytest.raises(KeyError, match='host'):
        rank(programs, projection, pairs, pair_frames=frames)


@pytest.mark.parametrize('unit', ['context_delta', 'result_and_context', 'port_bundle'])
def test_other_frame_modes_keep_the_previous_support_boundary(unit):
    programs, projection, pairs, frames = example()
    with pytest.raises(ValueError, match='Complete frame offers'):
        rank_uniform_materials(programs, [0], pairs, projection,
                               relation_unit=unit, pair_frames=frames)
