"""Recorded observation diversity shares one target budget and keeps raw cells."""
import pytest

from eviweave.uniform_material_selection import rank_uniform_materials
from test_eviweave_uniform_material_selection import program, projected


def material(texts):
    programs = [program(text) for text in texts]
    return programs, projected(programs, 'Support `target`.')


def test_expected_strings_do_not_create_new_observation_budgets_or_erase_source_cells():
    programs, projection = material(['r=target(0)\nassert r=="left"\n',
                                     'r=target(0)\nassert r=="right"\n'])
    pairs = [{'a':0,'b':1,'common':['target'],'bytes':sum(len(p['text']) for p in programs)}]
    def rank(partition):
        return rank_uniform_materials(programs,[0,1],pairs,projection,relation_unit='context_pair',
                                      budget=3,frame_partition=partition)
    baseline, grouped = rank('all'),rank('observation')
    assert grouped['atom_table'] == baseline['atom_table']
    assert grouped['summary']['relation_cells'] == baseline['summary']['relation_cells']
    assert grouped['summary']['candidate_packages'] == baseline['summary']['candidate_packages']
    assert grouped['summary']['targets'] == grouped['summary']['target_ports'] == 1
    assert len(grouped['observation_table'])==1
    assert 'left' not in repr(grouped['observation_table']) and 'right' not in repr(grouped['observation_table'])
    assert {r['observation_partition'] for e in grouped['evidence'] for r in e['new_relations']}=={(0,)}
    assert 'left' in repr(grouped['atom_table']) and 'right' in repr(grouped['atom_table'])


def test_distinct_recorded_value_uses_partition_the_same_single_target_budget():
    programs, projection = material(['r=target(0)\nassert r=="left"\n',
                                     'r=target(0)\nprint(r.length)\n',
                                     'r=target(0)\nprint(r)\n'])
    baseline=rank_uniform_materials(programs,[0,1,2],[],projection,
                                   relation_unit='context_pair',budget=3)
    grouped=rank_uniform_materials(programs,[0,1,2],[],projection,
        relation_unit='context_pair',budget=3,frame_partition='observation')
    assert grouped['summary']['targets']==1
    assert grouped['summary']['target_ports']==1
    assert grouped['summary']['relation_groups']==3
    assert grouped['summary']['objective']==pytest.approx(1)
    assert grouped['summary']['relation_cells']==baseline['summary']['relation_cells']
    assert grouped['summary']['candidate_packages']==baseline['summary']['candidate_packages']
    assert grouped['atom_table']==baseline['atom_table']


def test_directed_comparison_and_its_reverse_use_the_same_observation_partition():
    programs,projection=material(['r=target(True)\nprint(r)\n',
                                 'r=target([1])\nassert r.length==1\n'])
    pairs=[{'a':a,'b':b,'common':['target'],'bytes':50} for a,b in [(0,1),(1,0)]]
    grouped=rank_uniform_materials(programs,[0,1],pairs,projection,
        relation_unit='context_pair',budget=3,frame_partition='observation')
    # Two locals and one two-context comparison. Direction is not a new class.
    assert grouped['summary']['relation_cells']==3
    assert grouped['summary']['target_ports']==1
    assert grouped['summary']['relation_groups']==3


@pytest.mark.parametrize('extra',[{'relation_unit':'result_frame'}, {'context_scope':'role'}])
def test_partition_contract_does_not_silently_change_other_relation_views(extra):
    programs,projection=material(['r=target(0)\nprint(r)\n'])
    options=dict(relation_unit='context_pair',frame_partition='observation');options.update(extra)
    with pytest.raises(ValueError,match='Observation partitions'):
        rank_uniform_materials(programs,[0],[],projection,**options)


def test_observation_subgroups_do_not_take_budget_from_an_existing_source_port():
    programs,projection=material(['unrelated()\n','r=target(0)\nprint(r)\n',
                                 'r=target(0)\nprint(r.length)\n','r=target(0)\nassert r=="left"\n'])
    external={0:[{'target':'target','port':'source','atom':('source_fact','witness'),'receipt':{}}]}
    grouped=rank_uniform_materials(programs,[0,1,2,3],[],projection,
        unary_relations=external,relation_unit='context_pair',budget=1,frame_partition='observation')
    assert grouped['choices'][0]['a']==0
    assert grouped['summary']['objective']==pytest.approx(0.5**0.5)
    assert grouped['summary']['target_ports']==2
    assert grouped['summary']['relation_groups']==4


def test_fluent_receiver_literal_payload_is_not_an_extra_observation_class():
    programs=[program('import pkg\nr=origin(0)\npkg.Thing.target("'+v+'").wrap(r)\n') for v in ['left','right']]
    projection=projected(programs,'Support `origin`.')
    result=rank_uniform_materials(programs,[0,1],[],projection,relation_unit='context_pair',
                                 frame_partition='observation',budget=2)
    assert result['summary']['targets']==1 and result['summary']['relation_groups']==1
    assert len(result['observation_table'])==1
    assert 'left' not in repr(result['observation_table']) and 'right' not in repr(result['observation_table'])
    assert 'left' in repr(result['atom_table']) and 'right' in repr(result['atom_table'])


def test_consumer_namespace_is_kept_when_literal_arguments_are_masked():
    programs=[program('import pkg\nr=origin(0)\npkg.'+namespace+'.target("left").wrap(r)\n')
              for namespace in ['First','Second']]
    projection=projected(programs,'Support `origin`.')
    result=rank_uniform_materials(programs,[0,1],[],projection,relation_unit='context_pair',
                                 frame_partition='observation',budget=2)
    assert result['summary']['relation_groups']==2
    assert 'First' in repr(result['observation_table']) and 'Second' in repr(result['observation_table'])


def test_url_namespaces_are_not_truncated_as_expression_comments():
    programs=[program("import {observe} from 'https://"+name+".example/mod.js';\n"
                      "const r=origin(0); observe(r);",'probe.js') for name in ['alpha','beta']]
    projection=projected(programs,'Support `origin`.')
    result=rank_uniform_materials(programs,[0,1],[],projection,relation_unit='context_pair',
                                 frame_partition='observation',budget=2)
    assert result['summary']['relation_groups']==2
    assert len(result['summary']['unresolved_observer_API_shapes'])==2
    assert 'alpha.example' in repr(result['observation_table'])
    assert 'beta.example' in repr(result['observation_table'])
    assert all(any(i['reason']=='api_text_not_covered_by_expression_tokens' for i in row['issues'])
               for row in result['summary']['unresolved_observer_API_shapes'])


@pytest.mark.parametrize('path,sources',[
    ('probe.js',['const r=target(0); assert.equal(r,`${'+name+'()}`);' for name in ['alpha','beta']]),
    ('probe.py',["r=target(0)\nassert r==f'{"+name+"()}'\n" for name in ['alpha','beta']]),
])
def test_computed_string_interpolation_is_not_erased_as_a_literal(path,sources):
    programs=[program(text,path) for text in sources]
    projection=projected(programs,'Support `target`.')
    result=rank_uniform_materials(programs,[0,1],[],projection,relation_unit='context_pair',
                                 frame_partition='observation',budget=2)
    assert result['summary']['relation_groups']==2
    assert len(result['summary']['unresolved_observer_string_shapes'])==2
    assert 'alpha' in repr(result['observation_table']) and 'beta' in repr(result['observation_table'])


def test_static_template_literal_spellings_share_one_observation_shape():
    programs=[program('const r=target(0); assert.equal(r,`'+name+'`);','probe.js')
              for name in ['left','right']]
    projection=projected(programs,'Support `target`.')
    result=rank_uniform_materials(programs,[0,1],[],projection,relation_unit='context_pair',
                                 frame_partition='observation',budget=2)
    assert result['summary']['relation_groups']==1
    assert result['summary']['unresolved_observer_string_shapes']==[]


def test_fluent_consumer_template_computation_keeps_api_identity_and_reason():
    programs=[program("import * as pkg from 'pkg'; const r=origin(0); pkg.Thing.target(`${"
                      +name+"()}`).wrap(r);",'probe.js') for name in ['alpha','beta']]
    projection=projected(programs,'Support `origin`.')
    result=rank_uniform_materials(programs,[0,1],[],projection,relation_unit='context_pair',
                                 frame_partition='observation',budget=2)
    assert result['summary']['relation_groups']==2
    assert len(result['summary']['unresolved_observer_API_shapes'])==2
    assert 'alpha' in repr(result['observation_table']) and 'beta' in repr(result['observation_table'])


def test_role_incidence_does_not_create_classes_for_every_pair_of_observer_sets():
    programs,projection=material(['r=target(True)\nprint(r)\n',
                                 'r=target([1])\nassert r.length==1\n'])
    pairs=[{'a':a,'b':b,'common':['target'],'bytes':60} for a,b in [(0,1),(1,0)]]
    baseline=rank_uniform_materials(programs,[0,1],pairs,projection,
        relation_unit='context_pair',budget=3)
    roles=rank_uniform_materials(programs,[0,1],pairs,projection,
        relation_unit='context_pair',budget=3,frame_partition='observation',observation_unit='role')
    assert roles['summary']['relation_cells']==baseline['summary']['relation_cells']==3
    assert roles['summary']['candidate_packages']==baseline['summary']['candidate_packages']
    assert roles['atom_table']==baseline['atom_table']
    assert all(len(shape)<=1 for shape in roles['observation_table'])
    assert roles['summary']['relation_groups']==len(roles['observation_table'])
    assert roles['summary']['target_ports']==1
    assert roles['summary']['objective']==pytest.approx(1)
    comparisons=[r for e in roles['evidence'] for r in e['new_relations']
                 if r['atom'][0]=='context_pair']
    assert len(comparisons)==1
    assert len(comparisons[0]['observation_partition'])==len(roles['observation_table'])


def test_role_subgroups_preserve_parent_source_port_share():
    programs,projection=material(['unrelated()\n','r=target(0)\nprint(r)\n',
                                 'r=target(0)\nprint(r.length)\n','r=target(0)\nassert r=="left"\n'])
    external={0:[{'target':'target','port':'source','atom':('source_fact','witness'),'receipt':{}}]}
    roles=rank_uniform_materials(programs,[0,1,2,3],[],projection,unary_relations=external,
        relation_unit='context_pair',budget=1,frame_partition='observation',observation_unit='role')
    assert roles['choices'][0]['a']==0
    assert roles['summary']['objective']==pytest.approx(0.5**0.5)
    assert roles['summary']['target_ports']==2


@pytest.mark.parametrize('options',[{'frame_partition':'all'}, {'coverage_objective':'cell_count'},
                                    {'coverage_objective':'target_only'}])
def test_role_coverage_does_not_silently_reinterpret_nonpartition_objectives(options):
    programs,projection=material(['r=target(0)\nprint(r)\n'])
    settings=dict(relation_unit='context_pair',frame_partition='observation',observation_unit='role')
    settings.update(options)
    with pytest.raises(ValueError,match='Role observation coverage'):
        rank_uniform_materials(programs,[0],[],projection,**settings)
