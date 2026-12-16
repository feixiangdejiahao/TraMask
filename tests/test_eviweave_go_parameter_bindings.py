"""Source parameter identity at grouped Go declarations and other grammars."""
import pytest

from eviweave.behavior import BehaviorIndex
from eviweave.evidence import SourceGraph


def graph(text, suffix='.go'):
    result = SourceGraph({'id': 'parameters', 'path': 'parameters' + suffix, 'raw': text.encode()})
    assert not result.issues
    return result


def test_grouped_go_parameters_bind_every_name_in_source_order():
    source = graph('package p\nfunc Pair(a, b int, label string, tail ...int) int { '
                   'consume(b, label, tail); return a + b }\n')
    scope = source.scopes[1]
    assert scope['parameter_order'] == ['a', 'b', 'label', 'tail']
    assert scope['params'] == {'a', 'b', 'label', 'tail'}
    assert scope['parameter_kinds']['tail'] == 'var_positional'
    facts = BehaviorIndex(source)
    consumer, = [op for op in facts.operations if op['name'] == 'consume']
    reads = consumer['arguments'][0]['reads']
    assert {tuple(read['binding']) for read in reads} == {(scope['id'], 'b')}
    assert {d['binding'][1] for d in facts.definitions if d['value_kind'] == 'parameter'} == scope['params']
    assert reads[0]['definition_versions'] == [f'parameters:parameter:{scope["id"]}:b']


def test_go_receiver_type_is_not_a_value_parameter():
    source = graph('package p\ntype Report struct { Value int }\n'
                   'func (r *Report) Read(a, b int) int { return r.Value + a + b }\n')
    method, = [s for s in source.scopes if s['name'] == 'Read']
    assert method['params'] == {'r', 'a', 'b'}
    assert method['parameter_order'] == ['a', 'b']
    facts = BehaviorIndex(source)
    assert {d['binding'][1] for d in facts.definitions if d['value_kind'] == 'parameter'} == {'r', 'a', 'b'}


def test_go_grouped_blank_and_unnamed_parameters_do_not_shift_named_slots():
    source = graph('package p\nfunc Ignore(_, value, _ int) int { return value }\n'
                   'func Unnamed(int, string) int { return 1 }\n')
    ignored, = [s for s in source.scopes if s['name'] == 'Ignore']
    unnamed, = [s for s in source.scopes if s['name'] == 'Unnamed']
    assert ignored['parameter_order'] == ['_', 'value', '_']
    assert ignored['params'] == {'_', 'value'}
    assert unnamed['params'] == set() and unnamed['parameter_order'] == []
    assert source._binding(ignored['id'], 'value') == (ignored['id'], 'value')


def test_go_nested_grouped_parameters_keep_their_own_bindings():
    source = graph('package p\nfunc Outer(a, b int) int { '
                   'f := func(b, c int) int { return b + c }; return f(a, b) }\n')
    outer, inner = source.scopes[1:]
    assert outer['parameter_order'] == ['a', 'b']
    assert inner['parameter_order'] == ['b', 'c']
    assert source._binding(outer['id'], 'b') == (outer['id'], 'b')
    assert source._binding(inner['id'], 'b') == (inner['id'], 'b')
    assert source._binding(inner['id'], 'a') == (outer['id'], 'a')


@pytest.mark.parametrize('suffix,text,order,kinds', [
    ('.py', 'def f(a, /, b=1, *rest, flag=True, **kw):\n return a+b\n',
     ['a', 'b', 'rest', 'flag', 'kw'],
     ['positional_only', 'positional_or_keyword', 'var_positional', 'keyword_only', 'var_keyword']),
    ('.js', 'function f(a, b) { return a+b; }', ['a', 'b'],
     ['positional_or_keyword', 'positional_or_keyword']),
    ('.ts', 'function f(a:number, b:number):number { return a+b; }', ['a', 'b'],
     ['positional_or_keyword', 'positional_or_keyword']),
    ('.rs', 'fn f(a:i32, b:i32) -> i32 { a+b }', ['a', 'b'],
     ['positional_or_keyword', 'positional_or_keyword']),
])
def test_other_grammar_parameter_positions_are_unchanged(suffix, text, order, kinds):
    source = graph(text, suffix)
    scope = source.scopes[1]
    assert scope['parameter_order'] == order
    assert [scope['parameter_kinds'][name] for name in order] == kinds
