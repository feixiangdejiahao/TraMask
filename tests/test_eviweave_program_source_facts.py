from eviweave.anchors import _parser
from eviweave.program_source_facts import SourceFacts


def source(text, suffix):
    raw = text.encode()
    root = _parser(suffix).parse(raw).root_node
    assert not root.has_error
    return raw, root, SourceFacts(raw, 'example' + suffix)


def visit(facts, root):
    rows, pending = [], [root]
    while pending:
        node = pending.pop()
        rows.extend(facts.at(node))
        pending.extend(reversed(node.named_children))
    return rows


def test_actual_reporter_input_has_a_locally_owned_dispatch_choice():
    text = "new Reporter({config:{get:function(key){switch(key){case'reporter':return'tap'}}}},stream,path)"
    raw, root, facts = source(text, '.js')
    assert facts.at(root) == ()
    rows = visit(facts, root)
    assert [fact for fact, _, _ in rows] == [
        ('dispatch_choice', ('string', 'reporter'), ('string', 'tap')),
    ]
    _, start, end = rows[0]
    assert raw[start:end] == b"case'reporter':return'tap'"


def test_actual_numeric_config_input_preserves_field_and_scalar_type():
    raw, root, facts = source("new Config('ci',{bail_on_test_failure:1})", '.js')
    assert visit(facts, root) == [
        (('field_choice', 'bail_on_test_failure', ('number', '1')),
         raw.index(b'bail_on_test_failure'), raw.index(b'1') + 1),
    ]


def test_equal_literals_in_other_cases_keep_their_own_byte_ranges():
    text = "/* \u6d4b\u8bd5 */ switch(key){case 'first': return 'same'; case 'second': return 'same';}"
    raw, root, facts = source(text, '.js')
    rows = visit(facts, root)
    assert [row[0] for row in rows] == [
        ('dispatch_choice', ('string', 'first'), ('string', 'same')),
        ('dispatch_choice', ('string', 'second'), ('string', 'same')),
    ]
    assert rows[0][2] <= rows[1][1]
    assert raw[rows[0][1]:rows[0][2]] == b"case 'first': return 'same';"
    assert raw[rows[1][1]:rows[1][2]] == b"case 'second': return 'same';"


def test_conditional_returns_are_kept_without_nested_function_or_switch_returns():
    raw, root, facts = source("""function choose(key){switch(key){case 'mode':
        function nested(){return 'hidden'}
        const another = () => {return 'also_hidden'};
        switch(other){case 'other': return 'nested_switch'}
        if(flag){return 'one'} else {return 'two'}
    }}""", '.js')
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == 'switch_case' and raw[node.start_byte:].startswith(b"case 'mode'"):
            rows = facts.at(node)
            break
        pending.extend(node.named_children)
    assert [fact for fact, _, _ in rows] == [
        ('dispatch_choice', ('string', 'mode'), ('string', 'one')),
        ('dispatch_choice', ('string', 'mode'), ('string', 'two')),
    ]


def test_python_dictionary_and_keyword_keys_are_static_but_variable_keys_are_not():
    _, root, facts = source("run({'mode':'ci', variable:'dynamic'}, enabled=True, count=-2, empty=None, value=compute())", '.py')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('field_choice', 'mode', ('string', 'ci')),
        ('field_choice', 'enabled', ('boolean', True)),
        ('field_choice', 'count', ('number', '-2')),
        ('field_choice', 'empty', ('null', None)),
    ]


def test_go_map_keys_and_explicit_struct_fields_exclude_dynamic_or_unresolved_keys():
    _, root, facts = source('''package p
func f(){Run(map[string]string{"mode":"ci", variable:"dynamic"},
struct { Enabled bool }{Enabled:true}, Named{possiblyDynamic:"value"})}''', '.go')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('field_choice', 'mode', ('string', 'ci')),
        ('field_choice', 'Enabled', ('boolean', True)),
    ]


def test_go_dispatch_records_each_selector_and_excludes_nested_function_returns():
    _, root, facts = source('''package p
func f(k string) string { switch k { case "one", "two":
g:=func()string{return "hidden"}; _=g; if ok{return "visible"} }; return "" }''', '.go')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('dispatch_choice', ('string', 'one'), ('string', 'visible')),
        ('dispatch_choice', ('string', 'two'), ('string', 'visible')),
    ]


def test_strings_stay_opaque_without_identifier_choices_or_utf8_content():
    _, root, facts = source('package p\nfunc f(){Run(map[string]string{"source":"print(1)","bytes":"\\xff"})}', '.go')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('field_choice', 'source', ('opaque_string',)),
        ('field_choice', 'bytes', ('opaque_string',)),
    ]
    _, root, facts = source("run(choice='" + 'long_identifier' * 100 + "', payload=f'{value}', data=b'bytes')", '.py')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('field_choice', 'choice', ('string', 'long_identifier' * 100)),
    ]


def test_rust_field_initializers_keep_typed_choices():
    _, root, facts = source('fn f(){run(Config{mode:"ci",enabled:false,n:-2});}', '.rs')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('field_choice', 'mode', ('string', 'ci')),
        ('field_choice', 'enabled', ('boolean', False)),
        ('field_choice', 'n', ('number', '-2')),
    ]


def test_jsx_attributes_keep_scalar_conditions_and_their_own_ranges():
    text = 'const view=<Panel direction="column" width={10} tracks="1fr 1fr" enabled {...props} dynamic={compute()}/>;'
    raw, root, facts = source(text, '.tsx')
    rows = visit(facts, root)
    assert [fact for fact, _, _ in rows] == [
        ('field_choice', 'direction', ('string', 'column')),
        ('field_choice', 'width', ('number', '10')),
        ('field_choice', 'tracks', ('string', '1fr 1fr')),
        ('field_choice', 'enabled', ('boolean', True)),
    ]
    assert [raw[start:end] for _, start, end in rows] == [
        b'direction="column"', b'width={10}', b'tracks="1fr 1fr"', b'enabled',
    ]


def test_scalar_text_keeps_order_and_repetition_without_interpreting_a_language():
    _, root, facts = source('run({track:"1fr 1fr", fixed:"5 5", mode:"ci fast", percent:"50%", code:"invoke(1)"})', '.js')
    assert [fact for fact, _, _ in visit(facts, root)] == [
        ('field_choice', 'track', ('string', '1fr 1fr')),
        ('field_choice', 'fixed', ('string', '5 5')),
        ('field_choice', 'mode', ('string', 'ci fast')),
        ('field_choice', 'percent', ('string', '50%')),
        ('field_choice', 'code', ('opaque_string',)),
    ]


def test_json_configuration_fields_belong_to_the_actual_literal():
    text = 'fn f(){run(r#"{ "passes": {"Compact": true, "n": 2}, "modes": ["ci", null] }"#);}'
    raw, root, facts = source(text, '.rs')
    rows = visit(facts, root)
    assert [fact for fact, _, _ in rows] == [
        ('configuration_choice', 'json', (), ('object', 'nonempty')),
        ('configuration_choice', 'json', ('passes',), ('object', 'nonempty')),
        ('configuration_choice', 'json', ('passes', 'Compact'), ('boolean', True)),
        ('configuration_choice', 'json', ('passes', 'n'), ('number', '2')),
        ('configuration_choice', 'json', ('modes',), ('array', 2)),
        ('configuration_choice', 'json', ('modes', 0), ('string', 'ci')),
        ('configuration_choice', 'json', ('modes', 1), ('null', None)),
    ]
    assert all(raw[start:end].startswith(b'r#"{') for _, start, end in rows)
    assert facts.issues == []


def test_non_json_program_literal_keeps_its_rejection_source():
    raw, root, facts = source("run('{\"x\": execute()}')", '.py')
    assert visit(facts, root) == []
    assert len(facts.issues) == 1
    issue = facts.issues[0]
    assert issue['kind'] == 'literal_format_rejected'
    assert raw[slice(*issue['projection_range'])] == b"'{\"x\": execute()}'"
