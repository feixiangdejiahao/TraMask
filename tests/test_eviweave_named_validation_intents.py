"""Authored validation names are bounded retrieval cues, never task labels."""
from test_eviweave_uniform_material_selection import program, projected
from eviweave.program_ranking import named_validation_intents


def test_only_authored_shared_issue_terms_beyond_api_names_are_used():
    ps=[program('target(True)\n') for _ in range(4)]
    for p,name in zip(ps,['test_target_cancel','test_target','<program>','test_target_secret']):
        p.update(name=name,source='source:one',body_range=[0,len(p['text'])])
    proj=projected(ps,'Support `target`, with cancellation and cancellation reporting.')
    result=named_validation_intents(ps,[0,1,2],proj,'Support target and cancel on request.')
    assert set(result)=={0}
    row=result[0]
    assert row['terms']==('cancel',)
    assert row['receipt']['is_behavior_or_execution_claim'] is False
    assert row['receipt']['name']=='test_target_cancel'


def test_missing_public_operation_root_creates_no_intent_target():
    p=program('unrelated(True)\n');p.update(name='test_cancel',source='one',body_range=[0,len(p['text'])])
    result=named_validation_intents([p],[0],projected([p],'Support `target`.'),'cancel')
    assert result=={}


def test_name_priority_is_explicit_once_per_agent_and_does_not_change_graph_cells():
    from eviweave.uniform_material_selection import rank_uniform_materials
    ps=[program('alpha(True)\n'),program('beta(True)\ngamma([1,2])\n')]
    proj=projected(ps,'Support `alpha`, `beta` and `gamma`.')
    plain=rank_uniform_materials(ps,[0,1],[],proj,budget=1,relation_unit='context_pair')
    named=rank_uniform_materials(ps,[0,1],[],proj,budget=1,relation_unit='context_pair',
                                 selection_intents={0:('cancel',)})
    assert plain['choices'][0]['a']==1
    assert named['choices'][0]['a']==0
    assert named['choices'][0]['new_name_intents']==('cancel',)
    assert named['atom_table']==plain['atom_table']
    assert named['summary']['relation_cells']==plain['summary']['relation_cells']
