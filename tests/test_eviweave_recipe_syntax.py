import ast

import pytest

from eviweave.anchors import _parser
from eviweave.directed_index import _grammar
from eviweave.program_relations import project_role, program_relations
from eviweave.program_search import program_profile


def recipe(text, suffix):
    path = 'probe' + suffix
    assert not _parser(_grammar(path)).parse(text.encode()).root_node.has_error
    profile = program_profile({'text': text, 'path': path})
    row, = profile['operations']['target']
    return ast.literal_eval(row[0][0])


@pytest.mark.parametrize('observation', [False, True])
@pytest.mark.parametrize('suffix,left,right,equal', [
    ('.rs', 'fn f(){ target(&[1,2]); }', 'fn f(){ target(&[1,2,]); }', True),
    ('.js', 'target([1,2]);', 'target([1,2,]);', True),
    ('.py', 'target([1,2])', 'target([1,2,])', True),
    ('.js', 'target([1,2]);', 'target([1,2,3]);', False),
    ('.js', 'target([]);', 'target([1]);', False),
    ('.js', 'target([1,2,]);', 'target([1,2,,]);', False),
    ('.js', 'target([1,2,/*note*/]);', 'target([1,2,/*note*/,]);', False),
    ('.py', 'target((1))', 'target((1,))', False),
    ('.js', 'target([{key: 1}]);', 'target([{other: 1}]);', False),
    ('.js', 'target([x=>{if(x) return x;}]);', 'target([x=>{return x;}]);', False),
    ('.js', 'target([x=>source(x)]);', 'target([x=>observer(x)]);', False),
])
def test_only_optional_array_separator_is_ignored(suffix, left, right, equal, observation):
    before, after = recipe(left, suffix), recipe(right, suffix)
    assert (project_role(before, observation=observation) ==
            project_role(after, observation=observation)) == equal


def test_embedded_array_count_is_a_relation_not_an_ast_children_list():
    program = {'path': 'probe.go', 'text': 'package p\nfunc f(){ target(`{"values":[1,2]}`) }'}
    analysis = program_profile(program)
    rows = program_relations(program, analysis)
    assert ('configuration_choice', 'json', ('values',), ('array', 2)) in {
        fact for fact, _ in rows['target'][0]['input_relation_sources']}
    assert project_role(('array', 2)) == ('array', 2)


def test_shared_control_subtree_survives_projection_alongside_changed_input():
    condition = ('binary_expression', (('left', ('identifier', 'enabled')),
                                       ('operator', ('token', '==')),
                                       ('right', ('true', 'true'))))
    inputs = [('same_receiver_before', 'open', condition),
              ('arg0', ('defined', ['opaque_input', 'digest', []]))]
    setup, argument = project_role(inputs)
    assert setup[2] is condition
    assert argument == ('arg0', ('input_program',))
