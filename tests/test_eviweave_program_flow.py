"""Real-parser checks for provider controls and source-ordered result flow."""

import ast

from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile


def analyzed(source, path="x.py"):
    program = {"text": source, "path": path}
    analysis = program_profile(program)
    assert not analysis["issues"]
    return program, analysis


def facts(analysis, api):
    return {fact for row in analysis["operations"][api] for fact in row[2]}


def observations(analysis, api):
    return {tuple(fact) for row in analysis["operations"][api]
            for fact in ast.literal_eval(row[1][0])}


def consumer(analysis, api, name):
    return ("consumer", name) in observations(analysis, api)


def test_directly_nested_result_records_its_consumer_before_assignment_finishes():
    _, a = analyzed('value=consume(target())\nobserve(value)\n')
    assert consumer(a, "target", "consume")
    assert consumer(a, "target", "observe")


def test_directly_nested_result_records_its_actual_assertion():
    _, a = analyzed('package p\nimport ("testing"; check "example.org/require")\n'
                    'func TestX(t *testing.T){check.Equal(t,42,target())}', "x.go")
    assert ("observer_call", "example.org/require.Equal") in observations(a, "target")


def test_input_getter_preserves_branch_selector_and_return_choice():
    choices = []
    for formatter in ["tap", "dots"]:
        _, a = analyzed('const Reporter=require("./reporter"); new Reporter({config: {'
                        'get:function(key){switch(key){case "reporter": return "'
                        + formatter + '";}}}});', "x.js")
        choices.append(a["operations"]["Reporter"])
        assert "reporter" in repr(choices[-1]) and formatter in repr(choices[-1])
    assert choices[0] != choices[1]


def test_recursive_helper_control_dependency_is_a_graph_back_reference():
    source = 'def execute(code):\n    if ready(code):\n        code=transform(code)\n'
    source += '        execute(code)\n    target(code)\nexecute("source()")\n'
    _, a = analyzed(source)
    assert ("input_call", "source") in facts(a, "target")
    assert "definition_ref" in repr(a["operations"]["target"])


def test_control_header_excludes_bodies_of_all_elif_alternatives():
    source = 'value="source()"\nif enabled:\n    value=changed(value)\n'
    source += 'elif first:\n    pass\nelif second:\n    unrelated("unrelated_marker()")\ntarget(value)\n'
    _, a = analyzed(source)
    assert "unrelated_marker" not in repr(a["operations"]["target"])
    assert ("input_call", "source") in facts(a, "target")


def test_elif_provider_retains_its_own_guard_and_the_outer_alternative():
    source = 'value="source()"\nif first:\n    pass\nelif second:\n    value=changed(value)\ntarget(value)\n'
    _, a = analyzed(source)
    recipe = repr(a["operations"]["target"])
    assert "second" in recipe and "if_statement:alternative" in recipe


def test_plain_go_update_carries_loop_control_and_old_literal_providers():
    rows = []
    for limit in [1, 100]:
        p, a = analyzed('package p\nfunc check(){ code:=`source()`; '
                        f'for i:=0; i<{limit}; i++ {{ code=code+`; extra()` }}; Run(code) }}', "x.go")
        rows.append(a["operations"]["Run"])
        assert {("input_call", "source"), ("input_call", "extra")} <= facts(a, "Run")
        assert "controlled_definition" in rows[-1][0][0][0]
        assert len(program_relations(p, a)["Run"][0]["source_ranges"]) == 2
    assert rows[0] != rows[1]
    assert "100" in repr(rows[1])


def test_plain_python_provider_keeps_its_branch_condition():
    rows = []
    for condition in ["enabled", "ready"]:
        _, a = analyzed('code="source()"\nif ' + condition + ':\n    code="extra()"\nRun(code)\n')
        rows.append(a["operations"]["Run"])
        assert condition in rows[-1][0][0][0]
    assert rows[0] != rows[1]


def test_uncontrolled_provider_keeps_the_existing_recipe_shape():
    _, a = analyzed('code="source()"\nRun(code)\n')
    assert "controlled_definition" not in a["operations"]["Run"][0][0][0]


def test_same_spelling_python_helpers_own_only_their_lexical_arguments():
    p, a = analyzed('def execute(code):\n    target(code)\n'
                    'def other():\n    def execute(code):\n        unrelated(code)\n'
                    '    execute("unrelated()")\nexecute("source()")\n')
    assert facts(a, "target") == {("input_call", "source")}
    assert facts(a, "unrelated") == {("input_call", "unrelated")}
    rows = program_relations(p, a)
    assert set(rows["target"][0]["source_ranges"]).isdisjoint(rows["unrelated"][0]["source_ranges"])


def test_python_parameter_and_variable_shadows_do_not_feed_outer_helper():
    for header in ['def other(execute):\n', 'def other():\n    execute = foreign\n']:
        _, a = analyzed('def execute(code):\n    target(code)\n' + header
                        + '    execute("unrelated()")\nexecute("source()")\n')
        assert facts(a, "target") == {("input_call", "source")}


def test_python_outer_helper_defined_after_the_calling_function_remains_a_candidate():
    _, a = analyzed('def other():\n    execute("source()")\n'
                    'def execute(code):\n    target(code)\nother()\n')
    assert facts(a, "target") == {("input_call", "source")}


def test_typescript_block_helpers_do_not_share_the_same_spelling():
    _, a = analyzed('function outer(){ '
                    '{ function execute(code){ target(code); } execute("source()"); } '
                    '{ function execute(code){ unrelated(code); } execute("unrelated()"); } }', "x.ts")
    assert facts(a, "target") == {("input_call", "source")}
    assert facts(a, "unrelated") == {("input_call", "unrelated")}


def test_python_redefinition_uses_the_declaration_at_each_direct_call():
    _, a = analyzed('def execute(code):\n    target(code)\nexecute("source()")\n'
                    'def execute(code):\n    unrelated(code)\nexecute("unrelated()")\n')
    assert facts(a, "target") == {("input_call", "source")}
    assert facts(a, "unrelated") == {("input_call", "unrelated")}


def test_javascript_hoisted_redefinition_uses_the_last_declaration():
    _, a = analyzed('function execute(code){ unrelated(code); } '
                    'execute("source()"); function execute(code){ target(code); }', "x.js")
    assert facts(a, "target") == {("input_call", "source")}
    assert not facts(a, "unrelated")


def test_go_parameter_or_closure_shadows_do_not_feed_global_helper():
    for other in ['func other(execute func(string)){ execute(`unrelated()`) }',
                  'func other(){ execute:=func(code string){ Other(code) }; execute(`unrelated()`) }']:
        _, a = analyzed('package p\nfunc execute(code string){ Run(code) }\n' + other
                        + '\nfunc check(){execute(`source()`)}', "x.go")
        assert facts(a, "Run") == {("input_call", "source")}


def test_a_decorated_python_method_does_not_own_a_bare_global_call():
    _, a = analyzed('class Client:\n    @decorator\n    def execute(code):\n        unrelated(code)\n'
                    'def execute(code):\n    target(code)\nexecute("source()")\n')
    assert facts(a, "target") == {("input_call", "source")}
    assert not facts(a, "unrelated")


def test_rust_associated_method_does_not_own_a_bare_free_function_call():
    _, a = analyzed('struct Client; impl Client { fn execute(code: &str){ unrelated(code); } } '
                    'fn execute(code: &str){ target(code); } fn check(){ execute("source()"); }', "x.rs")
    assert facts(a, "target") == {("input_call", "source")}
    assert not facts(a, "unrelated")


def test_unconditional_go_overwrite_observes_only_the_new_result():
    _, a = analyzed('package p\nimport "testing"\nfunc TestX(t *testing.T){ '
                    'x:=first(); x=second(); t.Error(x) }', "x.go")
    assert ("observer_call", "Error") not in observations(a, "first")
    assert ("observer_call", "Error") in observations(a, "second")


def test_alias_retains_the_original_result_after_its_variable_is_overwritten():
    _, a = analyzed('x=first()\nalias=x\nx=second()\nobserve(alias)\n')
    assert consumer(a, "first", "observe")
    assert not consumer(a, "second", "observe")


def test_alias_transfer_cannot_retroactively_change_an_earlier_observation():
    _, a = analyzed('alias=unrelated()\nx=target()\nbefore(alias)\nalias=x\nafter(alias)\n')
    assert not consumer(a, "target", "before")
    assert consumer(a, "target", "after")
    assert consumer(a, "unrelated", "before")
    assert not consumer(a, "unrelated", "after")


def test_consumer_result_propagates_when_its_assignment_finishes():
    _, a = analyzed('x=first()\ny=consume(x)\nobserve(y)\n')
    assert consumer(a, "first", "consume") and consumer(a, "first", "observe")
    assert consumer(a, "consume", "observe")


def test_self_update_retains_the_prior_results_dependency():
    _, a = analyzed('x=first()\nx=transform(x)\nobserve(x)\n')
    assert consumer(a, "first", "transform") and consumer(a, "first", "observe")
    assert consumer(a, "transform", "observe")


def test_rhs_observation_reads_the_binding_before_the_assignment_completes():
    _, a = analyzed('x=first()\nx=combine(second(), before(x))\nafter(x)\n')
    assert consumer(a, "first", "before")
    assert not consumer(a, "second", "before")
    assert consumer(a, "second", "after")


def test_go_inner_short_declaration_has_separate_observations():
    _, a = analyzed('package p\nfunc check(){ x:=first(); '
                    'if enabled { x:=second(); inner(x) }; outer(x) }', "x.go")
    assert not consumer(a, "first", "inner") and consumer(a, "first", "outer")
    assert consumer(a, "second", "inner") and not consumer(a, "second", "outer")


def test_go_plain_assignment_in_an_unconditional_block_overwrites_the_outer_binding():
    _, a = analyzed('package p\nfunc check(){ x:=first(); '
                    '{ x=second(); inner(x) }; outer(x) }', "x.go")
    assert not consumer(a, "first", "inner") and not consumer(a, "first", "outer")
    assert consumer(a, "second", "inner") and consumer(a, "second", "outer")


def test_conditional_overwrite_retains_both_possible_result_sources():
    _, a = analyzed('x=first()\nif enabled:\n    x=second()\nobserve(x)\n')
    assert consumer(a, "first", "observe") and consumer(a, "second", "observe")


def test_conditional_go_alias_transfer_does_not_cross_block_bindings():
    _, a = analyzed('package p\nfunc check(){ x:=first(); alias:=other(); '
                    'if enabled { alias:=x; inner(alias) }; outer(alias) }', "x.go")
    assert consumer(a, "first", "inner") and not consumer(a, "first", "outer")
    assert consumer(a, "other", "outer")


def test_asserts_and_fields_read_aliases_at_their_own_source_position():
    _, a = analyzed('alias=other()\nx=target()\nassert alias.ready\nalias=x\nassert alias.final\n')
    assert ("field", "ready") not in observations(a, "target")
    assert ("field", "final") in observations(a, "target")
    assert ("field", "ready") in observations(a, "other")
    assert ("field", "final") not in observations(a, "other")
