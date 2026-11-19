from copy import deepcopy

from test_eviweave_context_pair_selection import experiment
from eviweave.source_adapter_roots import source_behavior_view


def test_equal_donor_contexts_share_credit_without_using_path_or_source_receipts():
    programs, projection, pairs = experiment([
        'value = target(True)\nprint(value)\n',
        'value = target([])\ncheck(value)\n',
        '# another history version\nvalue = target([])\ncheck(value)\n',
        'value = target([])\nother_check(value)\n',
    ])
    rows = {i: [{'target': 'target', 'port': 'invocation',
                 'atom': ('source_caller', f'/path_{i}', f'caller_{i}'),
                 'receipt': {'range': [i, i+1]}, 'root_association': {'anchors': []}}]
            for i in range(3)}
    original = deepcopy(rows)
    result = source_behavior_view(rows, projection, pairs)
    actual = result['pair_relations']
    assert actual[0][0]['atom'] == actual[1][0]['atom']
    assert actual[0][0]['atom'] != actual[2][0]['atom']
    assert len(result['contexts']) == 2
    assert all(actual[i][0]['receipt']['source_identity_atom'] == rows[i][0]['atom']
               for i in rows)
    assert rows == original


def test_unknown_context_preserves_source_identity_and_other_relations_exactly():
    _, projection, pairs = experiment(['target(True)\n', 'target([])\n'])
    projection['programs'][1] = {}
    rows = {0: [{'target': 'target', 'port': 'invocation',
                 'atom': ('source_definition', '/source', 'definition'), 'receipt': {}},
                {'target': 'target', 'port': 'receiver',
                 'atom': ('state_consumer_plan', 'full'), 'receipt': {'state': 'known'}}]}
    result = source_behavior_view(rows, projection, pairs)
    assert result['pair_relations'] == rows
    assert result['unrepresented'][0]['reason'] == 'donor_operation_context_not_represented'


def test_same_input_recipes_do_not_merge_distinct_return_slots():
    from test_eviweave_local_return_provenance import material, project
    programs = [material('func build()*DB{d,_:=Acquire(true);return d}\n'
                         'func check(){d:=build();d.Observe()}', 'left'),
                material('func build()*DB{_,d:=Acquire(true);return d}\n'
                         'func check(){d:=build();d.Observe()}', 'right')]
    _, projection = project(programs)
    pairs = [{'a': 0, 'b': 0}, {'a': 0, 'b': 1}]
    rows = {i: [{'target': 'Observe', 'port': 'receiver',
                 'atom': ('source_caller', '/path', 'caller'), 'receipt': {}}] for i in range(2)}
    result = source_behavior_view(rows, projection, pairs)
    assert len(result['contexts']) == 2
    assert result['pair_relations'][0][0]['atom'] != result['pair_relations'][1][0]['atom']
