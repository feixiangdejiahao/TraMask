import copy
import hashlib

from eviweave.program_ranking import public_guidance
from eviweave.program_search import analyze_programs
from eviweave.uniform_search import prepare_port_sources
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials


def experiment(texts):
    programs = [{'id': hashlib.sha256(text.encode()).hexdigest(), 'path': 'probe.py',
                 'text': text, 'name': 'probe', 'kind': 'direct_script',
                 'agent_eligible': index == 0, 'parts': []}
                for index, text in enumerate(texts)]
    profiles, relations, _ = analyze_programs(programs)
    guidance = public_guidance('Support `target`.', '')
    prepared = prepare_port_sources(programs, profiles, guidance, relation_rows=relations)
    projection = project_material_ports(programs, profiles, guidance, prepared=prepared)
    pairs = [{'a': 0, 'b': index, 'common': ['target'],
              'bytes': len(texts[0].encode()) + len(text.encode())}
             for index, text in enumerate(texts) if index]
    return programs, projection, pairs


def test_complete_donor_observation_distinguishes_two_input_suppliers():
    programs, projection, pairs = experiment([
        "value = target({'mode': 'base'})\nprint(value)\n",
        "value = target({'mode': 'alternate'})\ncheck_length(value)\n",
        "value = target({'mode': 'alternate'})\ncheck_identity(value)\n",
    ])
    result = rank_uniform_materials(programs, [0], pairs, projection,
                                    relation_unit='context_pair', budget=10)
    assert {row['b'] for row in result['choices']} == {1, 2}
    contexts = [cell['atom'] for row in result['evidence'] for cell in row['new_relations']
                if cell['atom'][0] == 'context_pair']
    assert len(contexts) == 2 and contexts[0] != contexts[1]
    atoms = result['atom_table']
    observed = [{atoms[value] for ports in context[-1] for slot, values in ports
                 if slot == 'result' for value in values} for context in contexts]
    assert observed[0] != observed[1]


def test_repeated_source_receipt_does_not_create_another_context():
    programs, projection, pairs = experiment([
        "value = target({'mode': 'base'})\nprint(value)\n",
        "value = target({'mode': 'alternate'})\ncheck(value)\n",
    ])
    before = rank_uniform_materials(programs, [0], pairs, projection,
                                    relation_unit='context_pair', budget=10)
    duplicate = copy.deepcopy(projection)
    for rows in duplicate['programs'][1].values():
        rows.extend(copy.deepcopy(rows))
    after = rank_uniform_materials(programs, [0], pairs, duplicate,
                                   relation_unit='context_pair', budget=10)
    assert after['choices'] == before['choices']
    assert after['atom_table'] == before['atom_table']


def test_pair_comparison_does_not_credit_unrelated_donor_target():
    programs, projection, pairs = experiment([
        "value = target({'mode': 'base'})\nprint(value)\n",
        "value = target({'mode': 'alternate'})\nprint(value)\nunrelated(value)\n",
    ])
    result = rank_uniform_materials(programs, [0], pairs, projection,
                                    relation_unit='context_pair', budget=10)
    assert {cell['target'] for row in result['evidence'] for cell in row['new_relations']} == {'target'}
