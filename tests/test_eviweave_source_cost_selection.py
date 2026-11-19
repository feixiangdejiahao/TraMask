"""Material cost uses the actual primary and explicit source-part sizes."""
from copy import deepcopy

from test_eviweave_uniform_material_selection import program, projected
from eviweave.uniform_material_selection import rank_uniform_materials


def test_density_changes_selection_without_changing_the_relation_universe():
    programs = [program('x=target(True)\nprint(x)\n'), program(
        'a=target(True)\nb=target([1,2])\nc=target({"x": False})\nprint(a,b,c)\n')]
    for p in programs:
        p['parts'] = []
    projection = projected(programs, 'Support `target`.')
    before = deepcopy(projection)
    unit = rank_uniform_materials(programs, [0, 1], [], projection,
        budget=1, relation_unit='result_frame')
    density = rank_uniform_materials(programs, [0, 1], [], projection,
        budget=1, relation_unit='result_frame', selection_cost='source_bytes')
    assert unit['choices'][0]['a'] == 1
    assert density['choices'][0]['a'] == 0
    assert unit['atom_table'] == density['atom_table']
    assert unit['summary']['relation_cells'] == density['summary']['relation_cells']
    assert density['choices'][0]['source_bytes'] == len(programs[0]['text'].encode())
    assert projection == before


def test_explicit_parts_count_towards_material_cost():
    p = program('x=target(True)\nprint(x)\n')
    source = '# 中文\nfixture=1\n# end\n'.encode()
    ranges = [[0, source.index(b'fixture')], [source.index(b'fixture'), len(source)]]
    p['parts'] = [{'source': 'fixture', 'ranges': ranges}]
    result = rank_uniform_materials([p], [0], [], projected([p], 'Support `target`.'),
        budget=1, relation_unit='result_frame', selection_cost='source_bytes')
    choice, = result['choices']
    actual = p['text'].encode() + b'\n'.join(source[a:b] for a, b in ranges)
    assert choice['source_bytes'] == len(actual)
    assert choice['marginal_gain_per_byte'] == choice['marginal_gain'] / len(actual)
