import json

from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile


def relations(text, path="example.go"):
    program = {"text": text, "path": path}
    return program, program_relations(program, program_profile(program))


def embedded(code):
    _, rows = relations("package p\nfunc check(){ Run(`" + code + "`) }")
    return rows["Run"][0]["embedded_relations"]


def test_markup_keeps_hierarchy_empty_nodes_and_selector_combinators():
    facts = embedded('<svg><style>g.keep > rect {fill:red} g + rect {fill:blue}</style>'
                     '<g class="keep"><rect/></g><g/><rect/></svg>')
    assert ('input_structure', 'parent_child', 'g', 'rect') in facts
    assert ('input_structure', 'node', 'g', 0, False) in facts
    assert ('input_structure', 'node', 'g', 1, False) in facts
    assert ('input_structure', 'next_sibling', 'g', 'rect') in facts
    selectors = [fact[1] for fact in facts if fact[0] == 'input_selector_relation']
    assert (('segment', 'g.keep'), ('combinator', '>'), ('segment', 'rect')) in selectors
    assert (('segment', 'g'), ('combinator', '+'), ('segment', 'rect')) in selectors


def test_selector_attribute_and_function_operators_are_not_combinators():
    facts = embedded('<svg><style>g[a="x+y"]:nth-child(2n+1) > rect {fill:red}</style></svg>')
    selector = next(fact[1] for fact in facts if fact[0] == 'input_selector_relation')
    assert [value for kind, value in selector if kind == 'combinator'] == ['>']


def test_malformed_markup_stays_source_backed_and_unparsed():
    facts = embedded('<svg><g></svg>')
    assert facts[0][:2] == ('input_structure_unparsed', 'xml')


def test_local_shared_capture_is_distinct_from_global_and_distinct_cells():
    shared = embedded("make := func() { n := 0; return [func() { n += 1; return n }, func() { return n }] }; make()")
    global_cell = embedded("n := 0; f := func() { n += 1; return n }; g := func() { return n }")
    distinct = embedded("make := func() { n := 0; m := 0; return [func() { n += 1; return n }, func() { return m }] }; make()")
    assert ("capture_cell_candidate", "local", "shared", ("read", "write")) in shared
    assert ("capture_cell_candidate", "global", "shared", ("read", "write")) in global_cell
    assert ("capture_layout_candidate", "distinct_local_declarations") in distinct
    assert ("capture_cell_candidate", "local", "shared", ("read", "write")) not in distinct


def test_capture_binding_renaming_and_payload_do_not_change_relation():
    first = embedded("make := func() { n := 0; return [func() { n += 1; return n }, func() { return n }] }; make()")
    second = embedded("make := func() { count := 300; return [func() { count += 10; return count }, func() { return count }] }; make()")
    assert first == second


def test_parameter_and_local_reads_are_not_claimed_as_captures():
    facts = embedded("f := func(n) { x := 0; return n + x + external }")
    assert not any(fact[0] == "capture_cell_candidate" for fact in facts)
    assert ("capture_binding", "unresolved", "external") in facts


def test_handler_producer_is_connected_to_its_observer():
    facts = embedded('try { throw("boom") } catch err { string(err) }')
    assert ("handler_producer_observer", "throw", "string") in facts
    quoted = embedded('try { print("throw(1)") } catch err { 1 /* string(err) */ }')
    assert ("input_call", "throw") not in quoted
    assert ("handler_binding", "used") not in quoted


def test_native_handler_expressions_retain_syntax_without_guessing_error_type():
    from eviweave.program_relations import _embedded_relations
    binary = _embedded_relations('try { 1 + s } catch e { errtype(e) }')
    member = _embedded_relations('try { n.foo } catch e { errtype(e) }')
    index = _embedded_relations('try { [1, 2][5] } catch e { errtype(e) }')
    assert ('handler_expression_observer', ('binary', '+', 'number', 'identifier'), 'errtype') in binary
    assert ('handler_expression_observer', ('member_access', 'identifier', 'foo'), 'errtype') in member
    assert ('handler_expression_observer', ('index_access', ('number',)), 'errtype') in index
    quoted = _embedded_relations('try { "1 + s; n.foo" } catch e { print(e) }')
    assert not any(fact[0] == 'handler_expression_observer' for fact in quoted)
    unused = _embedded_relations('try { 1 + s } catch e { 42 }')
    assert not any(fact[0] == 'handler_expression_observer' for fact in unused)


def test_only_reachable_literal_ranges_support_each_operation():
    program, rows = relations('package p\nfunc check(){ One(`try { throw("a") } catch e { e }`); Two(`string(5)`) }')
    first, second = rows["One"][0], rows["Two"][0]
    assert ("input_call", "throw") in first["embedded_relations"]
    assert ("input_call", "throw") not in second["embedded_relations"]
    assert ("input_call", "string") in second["embedded_relations"]
    assert set(first["source_ranges"]).isdisjoint(second["source_ranges"])
    assert dict(first["embedded_relation_sources"])[("input_call", "throw")] == first["source_ranges"]
    assert dict(second["embedded_relation_sources"])[("input_call", "string")] == second["source_ranges"]
    for row in [first, second]:
        for start, end in row["source_ranges"]:
            assert program["text"].encode()[start:end].startswith(b"`")


def test_different_literal_bytes_share_input_role_without_losing_source():
    program_a, rows_a = relations('package p\nfunc check(){ Run(`print("one")`) }')
    program_b, rows_b = relations('package p\nfunc check(){ Run(`print("two")`) }')
    a, b = rows_a["Run"][0], rows_b["Run"][0]
    assert program_a["text"] != program_b["text"]
    assert a["input_roles"] == b["input_roles"]
    assert a["embedded_relations"] == b["embedded_relations"]
    hash((a["input_roles"], a["observation_roles"], a["receiver_phase"], a["embedded_relations"]))


def test_relative_state_control_and_historical_error_categories_remain_distinct():
    def case(category, repeats):
        return relations('package p\nimport "strings"\nfunc check(){ db := Open(); '
                         + ('for i := 0; i < retention+10; i++ { db.Set(key, value) }; ' if repeats else 'db.Set(key, value); ')
                         + 'err := db.Lookup(1); if !strings.Contains(err.Error(), "'
                         + category + '") { panic(err) } }')[1]["Lookup"][0]
    expired, unknown, once = case("expired", True), case("unknown", True), case("expired", False)
    assert expired["observation_roles"] != unknown["observation_roles"]
    assert expired["receiver_phase"] != once["receiver_phase"]
    assert "retention" in repr(expired["receiver_phase"])
    assert "10" in repr(expired["receiver_phase"])


def test_unbalanced_embedded_syntax_is_preserved_as_unknown():
    facts = embedded("make := func() { n := 1")
    assert ("embedded_syntax", "unbalanced_delimiters") in facts


def test_frozen_profile_roundtrip_preserves_relation_keys():
    program = {"text": 'package p\nfunc check(){ Run(`print("payload")`) }', "path": "x.go"}
    native = program_profile(program)
    restored = json.loads(json.dumps(native))
    assert program_relations(program, native) == program_relations(program, restored)


def test_shared_recipe_projection_keeps_each_programs_source_positions():
    shared = {}
    results = []
    for padding in ['', '// a different historical source position\n']:
        program = {'path': 'x.go', 'text': 'package p\n' + padding
                   + 'func check(){ Run(`print("same")`) }'}
        profile = program_profile(program)
        actual = program_relations(program, profile, projections=shared)
        assert actual == program_relations(program, profile)
        row = actual['Run'][0]
        for start, end in row['source_ranges']:
            assert program['text'].encode()[start:end] == b'`print("same")`'
        results.append(row)
    assert results[0]['input_roles'] == results[1]['input_roles']
    assert results[0]['source_ranges'] != results[1]['source_ranges']


def test_template_interpolation_retains_nested_input_literal_support():
    text = "const values = ['a', 'b']; target(`prefix ${values.join('\\n')}`);"
    program, rows = relations(text, 'example.ts')
    wanted = text.index("'\\n'")
    assert any((wanted, wanted + 4) in row['source_ranges']
               for values in rows.values() for row in values)
    assert all(0 <= start < end <= len(text.encode())
               for values in rows.values() for row in values for start, end in row['source_ranges'])


def test_equal_normalized_helper_alternatives_share_search_work():
    def case(calls):
        return relations('package p\nfunc execute(code string){ Run(code) }\n'
                         'func check(){' + calls + '}')[1]["Run"][0]
    once = case('execute(`print("one")`)')
    twice = case('execute(`print("one")`); execute(`print("two")`)')
    assert once["input_roles"] == twice["input_roles"]
    assert once["embedded_relations"] == twice["embedded_relations"]
    assert len(once["source_ranges"]) == 1
    assert len(twice["source_ranges"]) == 2


def test_equal_literal_content_does_not_merge_distinct_occurrence_sources():
    program, rows = relations('package p\nfunc check(){ Run(`print("same")`); '
                              'Unrelated(`print("same")`) }')
    first, second = rows["Run"][0], rows["Unrelated"][0]
    assert first["embedded_relations"] == second["embedded_relations"]
    assert len(first["source_ranges"]) == len(second["source_ranges"]) == 1
    assert set(first["source_ranges"]).isdisjoint(second["source_ranges"])
    assert dict(first["embedded_relation_sources"])[("input_call", "print")] == first["source_ranges"]


def test_input_operation_support_names_the_actual_provider_occurrence():
    text = 'package p\nfunc check(){ first := Run(1); clone := first.Clone(); '
    text += 'other := Run(2); _ = clone; _ = other }'
    program, rows = relations(text)
    clone = rows["Clone"][0]
    provider_start = text.index("Run(1)")
    assert ("Run", provider_start, provider_start + len("Run(1)")) in clone["input_operation_ranges"]
    assert all(start != text.index("Run(2)") for _, start, _ in clone["input_operation_ranges"])


def test_controlled_setup_points_to_the_actual_prior_receiver_call():
    text = 'package p\nfunc probe(){ db:=Open(); '
    text += 'for i:=0; i<limit+1; i++ {db.Set(key,value)}; db.Lookup(1) }'
    program, rows = relations(text)
    setup = rows["Lookup"][0]["setup_operation_ranges"]
    sets = [(api, start, end, controls) for api, start, end, controls in setup if api == "Set"]
    assert len(sets) == 1
    _, start, end, controls = sets[0]
    assert text.encode()[start:end] == b'db.Set(key,value)'
    assert "for_statement" in repr(controls) and "limit" in repr(controls)


def test_input_dispatch_choices_keep_their_own_operation_sources():
    source = 'One({config:{get:function(key){switch(key){case "reporter":return "tap";}}}});'
    source += 'Two({config:{get:function(key){switch(key){case "reporter":return "dots";}}}});'
    program, rows = relations(source, "x.js")
    first = dict(rows["One"][0]["input_relation_sources"])
    second = dict(rows["Two"][0]["input_relation_sources"])
    tap = ("dispatch_choice", ("string", "reporter"), ("string", "tap"))
    dots = ("dispatch_choice", ("string", "reporter"), ("string", "dots"))
    assert tap in first and tap not in second
    assert dots in second and dots not in first
    assert set(first[tap]).isdisjoint(second[dots])
    start, end = first[tap][0]
    assert b'return "tap"' in program["text"].encode()[start:end]


def test_historical_expected_object_does_not_become_an_input_choice():
    _, rows = relations('result=target()\nassert result == {"reporter":"tap"}\n', "x.py")
    assert rows["target"][0]["input_relation_sources"] == ()
