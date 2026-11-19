"""Explicit Go address arguments are possible output channels, with receipts."""

import ast
import os
import subprocess

import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials


TEMPLATE_PROGRAM = '''package main
import (
    "bytes"
    "fmt"
    "text/template"
)
func Functions() template.FuncMap {
    funcs := make(template.FuncMap)
    funcs["render"] = func() string { return "rendered" }
    return funcs
}
func main() {
    funcs := Functions()
    tpl := template.Must(template.New("test").Funcs(funcs).Parse(`{{render}}`))
    var buf bytes.Buffer
    if err := tpl.Execute(&buf, nil); err != nil { panic(err) }
    REPLACE_BUFFER
    got := buf.String()
    fmt.Println(got)
}
'''


def analyze(source):
    program = {'id': 'probe', 'path': 'probe.go', 'text': source, 'parts': []}
    profile = program_profile(program)
    assert profile['issues'] == []
    return program, profile


def observations(profile, api):
    return {tuple(role) for row in profile['operations'][api]
            for role in ast.literal_eval(row[1][0])}


def excerpt(source, span):
    return source.encode()[span[0]:span[1]].decode()


def run_go(source, tmp_path):
    path = tmp_path / 'main.go'
    path.write_text(source)
    return subprocess.run(
        ['go', 'run', str(path)], check=True, capture_output=True, text=True, timeout=60,
        env={**os.environ, 'GOCACHE': str(tmp_path / 'go-build'), 'GOTOOLCHAIN': 'local'},
    ).stdout


@pytest.mark.parametrize(('replacement', 'expected', 'has_flow'), [
    ('', 'rendered\n', True),
    ('buf = bytes.Buffer{}', '\n', False),
])
def test_real_template_output_and_upstream_use_agree_after_buffer_replacement(
        tmp_path, replacement, expected, has_flow):
    source = TEMPLATE_PROGRAM.replace('REPLACE_BUFFER', replacement)
    assert run_go(source, tmp_path) == expected
    program, profile = analyze(source)
    apis = ['Functions', 'Execute', 'text/template.New("test").Funcs',
            'text/template.New("test").Funcs(funcs).Parse']
    for api in apis:
        assert (('consumer', 'String') in observations(profile, api)) == has_flow
        assert (('consumer', 'fmt.Println') in observations(profile, api)) == has_flow
    if not has_flow:
        return

    roles = program_relations(program, profile)
    functions, = [row for row in profile['occurrences'] if row['api'] == 'Functions']
    string_use, = [observation for observation in functions['observations']
                   if excerpt(source, observation['range']) == 'buf.String()']
    assert roles['Functions'][functions['profile']]['observation_roles'][string_use['role']] == ('consumer', 'String')
    assert string_use['basis'] == 'same_scope_address_argument_may_flow'
    effect, = string_use['possible_address_effects']
    assert effect['basis'] == 'address_argument_may_write'
    assert effect['slot'] == 'arg0'
    assert excerpt(source, effect['call_range']) == 'tpl.Execute(&buf, nil)'
    assert excerpt(source, effect['argument_range']) == '&buf'
    assert effect['binding'][-1] == 'buf'

    # The ordinary result port and selected coverage cell use the new observer.
    # Receipts alone would not repair the material selector's representation.
    projection = project_material_ports([program], [profile], public_guidance('Support `Functions`.', ''))
    ranked = rank_uniform_materials([program], [0], [], projection, relation_unit='context_pair')
    observer = ranked['atom_table'].index(('observed_by', ('consumer', 'String')))
    assert any(slot == 'result' and ('result', observer) in atoms
               for relation in ranked['evidence'][0]['new_relations']
               for slot, atoms in relation['atom'][3])


def test_arbitrary_callee_and_argument_position_create_only_possible_effects():
    source = 'package p\nfunc f(){ x:=0; seed:=source(); inspectBefore(x); unknown(seed, &(x)); inspectAfter(x) }'
    _, profile = analyze(source)
    assert ('consumer', 'inspectAfter') in observations(profile, 'source')
    assert ('consumer', 'inspectBefore') not in observations(profile, 'source')
    occurrence, = [row for row in profile['occurrences'] if row['api'] == 'unknown']
    after, = [row for row in occurrence['observations']
              if excerpt(source, row['range']) == 'inspectAfter(x)']
    effect, = after['possible_address_effects']
    assert effect['api'] == 'unknown' and effect['slot'] == 'arg1'
    assert excerpt(source, effect['argument_range']) == '&(x)'


def test_observation_inside_call_precedes_its_possible_address_effect():
    _, profile = analyze('package p\nfunc f(){ x:=0; unknown(inspectBefore(x), &x); inspectAfter(x) }')
    assert ('consumer', 'inspectBefore') not in observations(profile, 'unknown')
    assert ('consumer', 'inspectAfter') in observations(profile, 'unknown')


def test_directly_nested_producer_can_reach_the_address_output():
    _, profile = analyze('package p\nfunc f(){ x:=0; unknown(source(), &x); inspect(x) }')
    assert ('consumer', 'inspect') in observations(profile, 'source')


def test_deferred_call_does_not_write_before_the_function_returns():
    _, profile = analyze('package p\nfunc f(){ x:=0; defer mutate(&x); inspect(x) }')
    assert ('consumer', 'inspect') not in observations(profile, 'mutate')


def test_overwritten_local_stops_flow_but_a_prior_value_copy_remains():
    _, profile = analyze('package p\nfunc f(){ x:=0; mutate(&x); alias:=x; x=7; old(alias); fresh(x) }')
    assert ('consumer', 'old') in observations(profile, 'mutate')
    assert ('consumer', 'fresh') not in observations(profile, 'mutate')


@pytest.mark.parametrize(('body', 'expected', 'has_flow'), [
    ('x:=0; mutate(&x); alias:=&x; x=7; fmt.Println(*alias)', '7\n', False),
    ('x:=0; alias:=&x; mutate(&x); fmt.Println(*alias)', '1\n', True),
    ('x:=0; alias:=&x; mutate(&x); x=7; fmt.Println(*alias)', '7\n', False),
    ('x:=0; alias:=&x; other:=alias; mutate(&x); fmt.Println(*other)', '1\n', True),
    ('x:=0; alias:=&x; other:=alias; mutate(&x); x=7; fmt.Println(*other)', '7\n', False),
    ('x:=0; alias:=&x; mutate(&x); copy:=*alias; x=7; fmt.Println(copy)', '1\n', True),
    ('x:=0; mutate(&x); copy:=x; x=7; fmt.Println(copy)', '1\n', True),
    ('x:=0; alias:=&x; mutate(&x); *alias=7; fmt.Println(x)', '7\n', False),
    ('x:=0; y:=7; alias:=&x; mutate(&x); alias=&y; fmt.Println(*alias)', '7\n', False),
    ('x:=0; y:=7; var other,alias=&y,&x; _=other; mutate(&x); fmt.Println(*alias)', '1\n', True),
    ('x:=0; alias:=&x; mutate(&x); fmt.Println(alias==nil)', 'false\n', False),
])
def test_real_go_pointer_locations_and_value_copies_follow_overwrites(
        tmp_path, body, expected, has_flow):
    source = ('package main\nimport "fmt"\nfunc mutate(p *int){*p=1}\n'
              'func main(){' + body + '}')
    assert run_go(source, tmp_path) == expected
    _, profile = analyze(source)
    assert (('consumer', 'fmt.Println') in observations(profile, 'mutate')) == has_flow
    if has_flow:
        mutation, = [row for row in profile['occurrences'] if row['api'] == 'mutate']
        printed, = [row for row in mutation['observations']
                    if excerpt(source, row['range']).startswith('fmt.Println(')]
        effect, = printed['possible_address_effects']
        assert printed['basis'] == 'same_scope_address_argument_may_flow'
        assert effect['basis'] == 'address_argument_may_write'
        assert excerpt(source, effect['argument_range']) == '&x'


def test_a_store_through_a_conditional_pointer_does_not_kill_every_possible_target():
    _, profile = analyze('package p\nfunc f(flag bool){x:=0;y:=0;alias:=&x;'
                         'if flag {alias=&y};mutate(&x);*alias=7;inspect(x)}')
    assert ('consumer', 'inspect') in observations(profile, 'mutate')


def test_shadowed_local_is_a_different_address_output():
    _, profile = analyze('package p\nfunc f(){ x:=0; mutate(&x); {x:=7; inner(x)}; outer(x) }')
    assert ('consumer', 'inner') not in observations(profile, 'mutate')
    assert ('consumer', 'outer') in observations(profile, 'mutate')


@pytest.mark.parametrize('argument', ['x', '&global', '&record.value', 'pointer'])
def test_nonlocal_member_and_implicit_pointer_arguments_do_not_invent_a_local_output(argument):
    _, profile = analyze('package p\nvar global int\nfunc f(){x:=0; var record Record; pointer:=&x; '
                         f'mutate({argument}); inspect(x); inspectGlobal(global); inspectRecord(record)}}')
    assert not any(role[0] == 'consumer' for role in observations(profile, 'mutate'))


def test_opposite_conditional_arm_does_not_receive_the_result():
    _, profile = analyze('package p\nfunc f(){x:=0; value:=0; if flag {value=source()} '
                         'else {unknown(value, &x)}; inspect(x)}')
    assert ('consumer', 'inspect') not in observations(profile, 'source')


@pytest.mark.parametrize('other_arm', [
    'inspect(x)',
    'y=x',
    'if x != 0 {inspect(x)}',
])
def test_address_output_cannot_flow_through_a_mutually_exclusive_arm(other_arm):
    _, profile = analyze('package p\nfunc f(flag bool){x:=0; y:=0; '
                         'if flag {mutate(&x)} else {' + other_arm + '}; inspect(y)}')
    assert ('consumer', 'inspect') not in observations(profile, 'mutate')


def test_address_output_reaches_post_branch_join_and_other_loop_iterations():
    _, profile = analyze('package p\nfunc f(flag bool){x:=0; '
                         'if flag {mutate(&x)}; inspect(x)}')
    assert ('consumer', 'inspect') in observations(profile, 'mutate')
    _, profile = analyze('package p\nfunc f(flag bool){x:=0; '
                         'for i:=0;i<2;i++ {if flag {mutate(&x)} else {inspect(x)}}}')
    assert ('consumer', 'inspect') in observations(profile, 'mutate')
