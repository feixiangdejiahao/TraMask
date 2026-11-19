import ast
from copy import deepcopy
from pathlib import Path

import pytest

from eviweave.fixture_profiles import fixture_program_profile
from eviweave.program_ranking import public_guidance
from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources


def assert_indices(analysis):
    for api, profiles in analysis['operations'].items():
        assert len(profiles) == len(analysis['operation_sources'][api])
    for occurrence in analysis['occurrences']:
        api, index = occurrence['api'], occurrence['profile']
        row = analysis['operations'][api][index]
        sources = analysis['operation_sources'][api][index]
        assert [sources['calls'][i] for i in occurrence['source_indices']['calls']] == [occurrence['range']]
        for kind, indices in occurrence['source_indices'].items():
            assert all(0 <= i < len(sources[kind]) for i in indices)
        observation_roles = ast.literal_eval(row[1][0])
        assert all(0 <= item['role'] < len(observation_roles) for item in occurrence['observations'])
    for instance in analysis['local_return_instances']:
        assert instance['profile'] < len(analysis['operations'][instance['api']])
        for consumer in instance['consumers']:
            assert consumer['profile'] < len(analysis['operations'][consumer['api']])
            assert tuple(consumer['range']) in analysis['operation_sources'][consumer['api']][consumer['profile']]['calls']


def test_two_row_profiles_replace_the_aggregate_and_keep_outside_occurrences_once():
    text = '''package p
import "testing"
func TestRows(t *testing.T){
 outside:=eval("Outside()")
 if outside!="outside-result" {t.Fatal(outside)}
 rows:=[]struct{name,input,expected string}{
  {"first","First()","first-result"},
  {"second","Second()","second-result"},
 }
 for _,tc:=range rows {t.Run(tc.name,func(t *testing.T){
  got:=eval(tc.input)
  if got!=tc.expected {t.Fatal(got)}
 })}
}'''
    program = {'id': 'fixture', 'path': 'fixture.go', 'text': text}
    baseline = program_profile(program)
    saved = deepcopy(baseline)
    assert 'slice_type' in repr(baseline['operations']['eval'])
    analysis = fixture_program_profile(program, baseline=baseline)
    assert baseline == saved
    assert analysis['fixture_expansion']['applied']
    assert len(analysis['fixture_expansion']['instances']) == 2
    assert len(analysis['operations']['eval']) == 3
    assert 'slice_type' not in repr(analysis['operations']['eval'])
    raw = text.encode()
    occurrences = [item for item in analysis['occurrences'] if item['api'] == 'eval']
    outside, = [item for item in occurrences if 'fixture_instances' not in item]
    assert raw[slice(*outside['range'])] == b'eval("Outside()")'
    bound = [item for item in occurrences if 'fixture_instances' in item]
    assert len(bound) == 2 and bound[0]['range'] == bound[1]['range']
    pairs = set()
    for occurrence in bound:
        argument, = [item for item in occurrence['input_sources'] if item['slot'] == 'arg0']
        value, = argument['literal_ranges']
        input_text = raw[slice(*value)].decode()
        roles = analysis['operations']['eval'][occurrence['profile']]
        expected = '"first-result"' if input_text == '"First()"' else '"second-result"'
        other = '"second-result"' if expected == '"first-result"' else '"first-result"'
        assert expected in repr(roles) and other not in repr(roles)
        pairs.add((input_text, expected))
    assert pairs == {('"First()"', '"first-result"'), ('"Second()"', '"second-result"')}
    assert_indices(analysis)
    relations = program_relations(program, analysis)
    projection = project_material_ports([program], [analysis], public_guidance('Support `eval`.', ''),
                                        relations=[relations], fact_port_binding='source')
    assert len(projection['programs'][0]['eval']) == 3
    assert not projection['unresolved_ports']
    duplicate = {**program, 'text': text.replace('"Second()","second-result"', '"First()","first-result"')}
    equal_rows = fixture_program_profile(duplicate)
    assert len(equal_rows['operations']['eval']) == 2  # outside plus one shared row identity
    equal_occurrences = [item for item in equal_rows['occurrences']
                         if item['api'] == 'eval' and 'fixture_instances' in item]
    assert len(equal_occurrences) == 2
    assert equal_occurrences[0]['profile'] == equal_occurrences[1]['profile']
    assert {tuple(item['fixture_instances']) for item in equal_occurrences} == {(0,), (1,)}
    source_ranges = [item['input_sources'][0]['literal_ranges'] for item in equal_occurrences]
    assert source_ranges[0] != source_ranges[1]
    assert_indices(equal_rows)


def test_real_thirty_six_row_program_reaches_the_existing_source_owned_projector():
    text = (Path(__file__).parent / 'fixtures/go_builtin_errors_fixture.go.txt').read_text()
    program = {'id': 'builtin-errors', 'path': 'builtin_test.go', 'text': text, 'kind': 'formal_test'}
    analysis = fixture_program_profile(program)
    assert analysis['fixture_expansion']['applied']
    assert len(analysis['fixture_expansion']['instances']) == 36
    api = 'github.com/expr-lang/expr.Compile'
    assert len(analysis['operations'][api]) == 36
    assert 'slice_type' not in repr(analysis['operations'][api])
    assert_indices(analysis)
    guidance = public_guidance('Support `Compile` and `Run`.', '')
    relations = program_relations(program, analysis)
    prepared = prepare_port_sources([program], [analysis], guidance, relation_rows=[relations])
    projection = project_material_ports([program], [analysis], guidance, prepared=prepared,
                                        fact_port_binding='source')
    rows = projection['programs'][0][api]
    assert len(rows) == 36
    assert all(row['receipt']['operation_ranges'] == ((2963, 2987),) for row in rows)
    raw = text.encode()
    actual_inputs = {raw[slice(*occurrence['input_sources'][1]['literal_ranges'][0])]
                     for occurrence in analysis['occurrences'] if occurrence['api'] == api}
    assert len(actual_inputs) == 36
    assert b'`date(nil)`' in actual_inputs


@pytest.mark.parametrize('body,reason', [
    ('rows:=[]struct{input,expected string}{{"One()",dynamic()},{"Two()","two"}};'
     'for _,row:=range rows {got:=eval(row.input);check(got,row.expected)}',
     'fixture_rows_not_all_supported'),
    ('first:=[]struct{input string}{{"One()"}};for _,row:=range first{eval(row.input)};'
     'second:=[]struct{input string}{{"Two()"}};for _,row:=range second{eval(row.input)}',
     'fixture_requires_single_table'),
    ('rows:=[]struct{input string}{{"One()"},{"Two()"}};'
     'for _,row:=range rows{target(build(row.input))}', 'unsupported_local_returns'),
])
def test_unsupported_expansion_keeps_the_entire_original_profile_and_references(body, reason):
    text = 'package p\nfunc build(v string)string{return source(v)}\nfunc test(){' + body + '}'
    program = {'path': 'fixture.go', 'text': text}
    baseline = program_profile(program)
    analysis = fixture_program_profile(program, baseline=baseline)
    assert not analysis['fixture_expansion']['applied']
    assert reason in {item['reason'] for item in analysis['fixture_expansion']['unknown']}
    assert {key: value for key, value in analysis.items() if key != 'fixture_expansion'} == baseline
    assert_indices(analysis)
    other_program = {'path': 'fixture.py', 'text': 'x=target(1)\nprint(x)\n'}
    other_baseline = program_profile(other_program)
    forwarded = fixture_program_profile(other_program, baseline=other_baseline)
    assert forwarded is other_baseline
