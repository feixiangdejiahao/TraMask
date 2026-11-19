import ast

from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile


def analyze(source, suffix):
    program = {"text": source, "path": "example" + suffix}
    analysis = program_profile(program)
    assert not analysis["issues"]
    return program, analysis


def input_calls(analysis, api="target"):
    return {fact for row in analysis["operations"][api] for fact in row[2]}


def consumers(analysis, api):
    return {tuple(fact) for row in analysis["operations"][api]
            for fact in ast.literal_eval(row[1][0]) if fact[0] == "consumer"}


def test_javascript_block_let_cannot_replace_the_outer_input_or_literal_range():
    for kind in ["let", "const"]:
        source = 'let code="source()"; { ' + kind + ' code="unrelated()"; Other(code); } target(code);'
        program, analysis = analyze(source, ".js")
        assert input_calls(analysis) == {("input_call", "source")}
        assert input_calls(analysis, "Other") == {("input_call", "unrelated")}
        spans = program_relations(program, analysis)["target"][0]["source_ranges"]
        assert [source.encode()[start:end] for start, end in spans] == [b'"source()"']


def test_javascript_block_var_reuses_the_function_binding():
    _, analysis = analyze('function check(){ var code="source()"; '
                          '{var code="updated()";} target(code); }', ".js")
    assert input_calls(analysis) == {("input_call", "updated")}


def test_file_local_require_is_a_project_operation_not_the_native_loader():
    source = 'const require = value => value; target(require("source()"));'
    _, analysis = analyze(source, ".js")
    assert input_calls(analysis) == {("input_call", "source")}


def test_destructured_callable_retains_its_constructor_as_recursive_source():
    source = 'const {handler, close: stop} = makeEndpoint(route()); handler(request()); stop();'
    _, analysis = analyze(source, ".ts")
    for api in ['handler', 'stop']:
        call, = [row for row in analysis['occurrences'] if row['api'] == api]
        slot, = [row for row in call['input_sources'] if row['slot'] == 'callable']
        assert {row[0] for row in slot['operation_ranges']} == {'makeEndpoint', 'route'}
        actual, = [row for row in call['input_expressions'] if row['slot'] == 'callable']
        assert source[actual['range'][0]:actual['range'][1]] == api


def test_destructuring_default_does_not_define_names_used_on_the_rhs():
    source = 'const other = original(); const {handler = other} = factory(); target(other);'
    _, analysis = analyze(source, ".ts")
    call, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    assert {row[0] for slot in call['input_sources'] for row in slot['operation_ranges']} == {'original'}


def test_javascript_loop_let_does_not_escape_and_var_does():
    for kind, expected in [("let", "source"), ("var", "loop")]:
        _, analysis = analyze('function check(){ var code="source()"; '
                              'for(' + kind + ' code="loop()"; ready; step()) { inner(code); } target(code); }', ".js")
        assert input_calls(analysis) == {("input_call", expected)}


def test_typescript_inner_result_cannot_own_outer_observations():
    _, analysis = analyze('function check(){ let x=first(); '
                          '{ const x=second(); inner(x); } outer(x); }', ".ts")
    assert consumers(analysis, "first") == {("consumer", "outer")}
    assert consumers(analysis, "second") == {("consumer", "inner")}


def test_javascript_function_scoped_setup_and_loop_controls_remain_connected():
    _, analysis = analyze('function check(){ const db=Open(); '
                          'for(let i=0;i<100;i++){db.Set(key,value)} db.Lookup(1); }', ".js")
    assert "same_receiver_before" in repr(analysis["operations"]["Lookup"])
    assert "for_statement" in repr(analysis["operations"]["Lookup"])


def test_python_keywords_follow_parameter_names_and_own_their_value_ranges():
    source = 'def execute(code, mode):\n    target(code)\nexecute(mode="unrelated()", code="source()")\n'
    program, analysis = analyze(source, ".py")
    assert input_calls(analysis) == {("input_call", "source")}
    spans = program_relations(program, analysis)["target"][0]["source_ranges"]
    assert [source.encode()[start:end] for start, end in spans] == [b'"source()"']


def test_python_splats_do_not_shift_other_parameter_sources():
    calls = ['execute(*items, "unrelated()")', 'execute(**options)',
             'execute(*items, code="source()")']
    for call, expected in zip(calls, [set(), set(), {("input_call", "source")}]):
        _, analysis = analyze('def execute(code, mode):\n    target(code)\n' + call + '\n', ".py")
        assert input_calls(analysis) == expected


def test_python_variadic_and_keyword_only_parameters_do_not_take_other_arguments():
    source = ('def execute(*args, code):\n    target(code)\n'
              'execute("unrelated()", code="source()")\n')
    _, analysis = analyze(source, ".py")
    assert input_calls(analysis) == {("input_call", "source")}
    source = ('def execute(*args: str, code):\n    target(code)\n'
              'execute("unrelated()", code="source()")\n')
    _, analysis = analyze(source, ".py")
    assert input_calls(analysis) == {("input_call", "source")}


def test_python_known_prefix_before_splat_stays_available():
    _, analysis = analyze('def execute(code, mode):\n    target(code)\n'
                          'execute("source()", *items)\n', ".py")
    assert input_calls(analysis) == {("input_call", "source")}
