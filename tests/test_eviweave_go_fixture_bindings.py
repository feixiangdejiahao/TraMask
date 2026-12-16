from pathlib import Path
import ast

import pytest

from eviweave.anchors import _parser
from eviweave.go_fixture_bindings import fixture_bindings
from eviweave.program_search import program_profile


def collect(text):
    raw = text.encode()
    root = _parser('.go').parse(raw).root_node
    assert not root.has_error
    return raw, fixture_bindings(raw, root)


def values(raw, instance):
    return {raw[slice(*use)].decode(): raw[slice(*value)].decode()
            for use, value in instance['field_bindings'].items()}


def test_call_input_and_historical_observer_stay_in_the_same_real_row():
    text = '''package p
import "testing"
func TestRows(t *testing.T) {
 rows := []struct{name,input,expected string}{
  {"first","First()","first-result"},
  {"second","Second()","second-result"},
 }
 for _, tc := range rows {
  t.Run(tc.name, func(t *testing.T) {
   got := eval(tc.input)
   if got != tc.expected { t.Fatal(got) }
  })
 }
}'''
    raw, result = collect(text)
    assert not result['unknown']
    assert len(result['instances']) == 2
    call = b'eval(tc.input)'
    original_call_range = (raw.index(call), raw.index(call) + len(call))
    for instance, source, expected, other in zip(result['instances'],
            ['"First()"', '"Second()"'], ['"first-result"', '"second-result"'],
            ['"second-result"', '"first-result"'], strict=True):
        assert values(raw, instance)['tc.input'] == source
        assert values(raw, instance)['tc.expected'] == expected
        label, = [use for use in instance['receipt']['fields'] if use['column'] == 'name']
        assert label['role'] == 'callback_label'
        assert label['selector_range'] not in instance['field_bindings']
        assert all(use['column'] != 'name' for use in instance['consumers'])
        profile = program_profile({'path': 'fixture.go', 'text': text},
                                  field_bindings=instance['field_bindings'],
                                  fixture_context=instance['receipt'])
        occurrence, = [row for row in profile['occurrences'] if row['api'] == 'eval']
        assert occurrence['range'] == original_call_range
        argument, = [item for item in occurrence['input_sources'] if item['slot'] == 'arg0']
        input_value = next(value for use, value in instance['field_bindings'].items()
                           if raw[slice(*use)] == b'tc.input')
        assert tuple(argument['literal_ranges']) == (input_value,)
        predicate = repr(profile['operations']['eval'][occurrence['profile']])
        assert expected in predicate
        assert other not in predicate


def test_receiver_phase_does_not_reintroduce_the_other_fixture_row():
    text = '''package p
import "testing"
func test(t *testing.T){
 rows:=[]struct{name,input string}{{"LabelOne()","Alpha()"},{"LabelTwo()","Beta()"}}
 d:=Open()
 for _,row:=range rows {t.Run(row.name,func(t *testing.T){}); d.Set(row.input); d.Query()}
}'''
    _, result = collect(text)
    assert not result['unknown']
    for instance, own, other in zip(result['instances'], ['Alpha', 'Beta'], ['Beta', 'Alpha'], strict=True):
        profile = program_profile({'path': 'fixture.go', 'text': text},
            field_bindings=instance['field_bindings'], fixture_context=instance['receipt'])
        query = repr(profile['operations']['Query'])
        assert own in query
        assert other not in query
        assert 'LabelOne' not in query and 'LabelTwo' not in query
        assert 'slice_type' not in query


def test_unused_dynamic_column_does_not_invent_a_constant_or_block_static_fields():
    raw, result = collect('''package p
func test(){
 rows:=[]struct{input,expected string; noise any}{
  {input:"One()",expected:"one",noise:makeNoise()},
  {input:"Two()",expected:"two",noise:otherNoise()},
 }
 for _,row:=range rows { got:=eval(row.input); check(got,row.expected) }
}''')
    assert not result['unknown']
    assert [values(raw, row) for row in result['instances']] == [
        {'row.input': '"One()"', 'row.expected': '"one"'},
        {'row.input': '"Two()"', 'row.expected': '"two"'},
    ]


def test_only_a_lexically_typed_testing_receiver_marks_a_callback_name_as_label():
    _, result = collect('''package p
import tst "testing"
func test(t *tst.T, runner *Runner){
 rows:=[]struct{name,input string}{{makeName(),"One()"}}
 for _,row:=range rows {t.Run(row.name,func(t *tst.T){eval(row.input)})}
}''')
    assert not result['unknown']
    instance, = result['instances']
    assert all(use['column'] == 'input' for use in instance['consumers'])
    _, result = collect('''package p
func test(runner *Runner){
 rows:=[]struct{input string}{{makeInput()}}
 for _,row:=range rows {runner.Run(row.input,func(){})}
}''')
    assert not result['instances']
    assert result['unknown'][0]['reason'] == 'consumed_field_is_not_ground_scalar'


def test_one_dynamic_required_field_rejects_its_whole_row_without_cross_row_fill():
    raw, result = collect('''package p
func test(){
 rows:=[]struct{input,expected string}{
  {"One()",expected()}, {"Two()","two"},
 }
 for _,row:=range rows { got:=eval(row.input); check(got,row.expected) }
}''')
    instance, = result['instances']
    assert values(raw, instance) == {'row.input': '"Two()"', 'row.expected': '"two"'}
    failure, = result['unknown']
    assert (failure['reason'], failure['row_index'], failure['column']) == (
        'consumed_field_is_not_ground_scalar', 0, 'expected')
    assert raw[slice(*failure['value_range'])] == b'expected()'


@pytest.mark.parametrize('change', [
    'rows=rows; ',
    'alias:=rows; _=alias; ',
    'mutate(rows); ',
    'alias:=rows[:]; _=alias; ',
    'p:=&rows[0]; _=p; ',
    'rows=append(rows,rows[0]); ',
    'holder:=[]any{rows}; mutate(holder); ',
    'get:=func()any{return rows}; mutate(get()); ',
])
def test_table_mutation_or_escape_remains_unknown(change):
    _, result = collect('package p\nfunc test(){rows:=[]struct{input string}{{"One()"}}; '
                        + change + 'for _,row:=range rows {eval(row.input)}}')
    assert not result['instances']
    assert {item['reason'] for item in result['unknown']} == {'table_value_used_outside_direct_range'}
    assert all('parent_type' in item for item in result['unknown'])


@pytest.mark.parametrize('change,reason', [
    ('row.input="Changed()";', 'row_value_or_member_written'),
    ('row:=row;', 'row_spelling_shadowed'),
    ('alias:=row; _=alias;', 'row_alias_not_supported'),
    ('mutate(&row);', 'row_address_escapes'),
    ('p:=&row.input; _=p;', 'row_address_escapes'),
])
def test_row_mutation_copy_or_address_escape_is_not_a_readonly_fixture(change, reason):
    _, result = collect('package p\nfunc test(){rows:=[]struct{input string}{{"One()"}}; '
                        'for _,row:=range rows {' + change + 'eval(row.input)}}')
    assert not result['instances']
    assert reason in {item['reason'] for item in result['unknown']}


def test_row_field_used_as_an_assignment_index_is_a_read_not_a_row_write():
    raw, result = collect('''package p
func test(){rows:=[]struct{key,input string}{{"first","One()"}};
 for _,row:=range rows {output[row.key]=eval(row.input)}
}''')
    assert not result['unknown']
    instance, = result['instances']
    assert values(raw, instance) == {'row.key': '"first"', 'row.input': '"One()"'}


def test_historical_thirty_six_row_fixture_has_distinct_input_and_expected_sources():
    text = (Path(__file__).parent / 'fixtures/go_builtin_errors_fixture.go.txt').read_text()
    raw, result = collect(text)
    assert not result['unknown']
    assert result['tables'][0]['row_count'] == 36
    assert len(result['instances']) == 36
    nil_row, = [instance for instance in result['instances']
                if values(raw, instance)['test.input'] == '`date(nil)`']
    assert values(raw, nil_row)['test.err'] == '"interface {} is nil, not string (1:1)"'
    input_ranges = [use['value_range'] for use in nil_row['consumers'] if use['column'] == 'input']
    assert len(set(input_ranges)) == 1
    assert raw[slice(*input_ranges[0])] == b'`date(nil)`'
    expected_uses = [use for use in nil_row['consumers'] if use['column'] == 'err']
    assert len(expected_uses) == 2
    assert all(use['call']['function'] == 'assert.Contains' for use in expected_uses)
    assert all(use['callbacks'][0]['function'] == 't.Run' for use in expected_uses)
    for instance in result['instances']:
        profile = program_profile({'path': 'builtin_test.go', 'text': text},
            field_bindings=instance['field_bindings'], fixture_context=instance['receipt'])
        occurrence, = [item for item in profile['occurrences']
                       if item['api'] == 'github.com/expr-lang/expr.Compile']
        assert occurrence['range'] == (2963, 2987)
        input_use, = [use for use in instance['consumers'] if use['column'] == 'input']
        argument, = [item for item in occurrence['input_sources'] if item['slot'] == 'arg0']
        assert tuple(argument['literal_ranges']) == (input_use['value_range'],)
        roles = profile['operations'][occurrence['api']][occurrence['profile']]
        observation = ast.literal_eval(roles[1][0])
        predicates = [ast.literal_eval(value) for kind, value in observation if kind == 'historical_predicate']
        literals, pending = [], predicates[:]
        while pending:
            value = pending.pop()
            if isinstance(value, (tuple, list)):
                if len(value) == 2 and value[0] in ('raw_string_literal', 'interpreted_string_literal'):
                    literals.append(value[1])
                else:
                    pending.extend(value)
        expected = values(raw, instance)['test.err']
        assert literals == [expected]
