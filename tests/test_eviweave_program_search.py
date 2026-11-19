import hashlib
import pytest

from eviweave.program_search import analyze_programs, program_profile, search_program_pairs
from eviweave.program_ranking import public_guidance


def program(identity, text, path="example.py"):
    return {"id": identity, "path": path, "text": text, "kind": "repository_test",
            "carrier_ids": [identity], "parts": []}


def test_unsupported_executable_input_keeps_text_without_borrowing_another_parser():
    text = 'fmt := import("fmt")\n{x: a = 50} := {x: undefined}\nfmt.println(a)\n'
    material = {**program('input', text, '/tmp/probe.custom'), 'agent_eligible': True}
    analyses, relations, _ = analyze_programs([material])
    assert analyses[0]['operations'] == {}
    assert analyses[0]['issues'] == [{'kind': 'unsupported_source_format', 'path': '/tmp/probe.custom'}]
    assert relations == [{}]
    assert material['text'] == text


def test_opaque_binary_literal_keeps_bytes_identity_and_reports_text_decode_limit():
    text = r'package p; func check(){ consume("a\xff\n") }'
    profile = program_profile(program('binary', text, 'check.go'))
    issue, = [row for row in profile['issues']
              if row.get('reason') == 'decoded_literal_not_utf8']
    assert issue['decoded_bytes_hex'] == '61ff0a'
    start, stop = issue['projection_range']
    assert text[start:stop] == r'"a\xff\n"'
    assert hashlib.sha256(r'"a\xff\n"'.encode()).hexdigest() in repr(profile['operations']['consume'])
    other = program_profile(program('other', text.replace(r'\xff', r'\xfe'), 'check.go'))
    assert profile['operations']['consume'] != other['operations']['consume']
    source = {**program('binary', text, 'check.go'), 'agent_eligible': True}
    analyses, relations, _ = analyze_programs([source])
    assert analyses[0] == program_profile(source, collect_material_facts=True)
    assert ('embedded_decode', 'decoded_literal_not_utf8') in relations[0]['consume'][0]['embedded_relations']


def test_nested_receiver_recipes_distinguish_macro_input_programs():
    def rust(label):
        return program(
            label,
            'fn check() { let svg = r#"<svg>{' + label + '}</svg>"#; '
            "insta::assert_snapshot!(test_config(config, Some(svg.to_string()))); }",
            "x.rs",
        )

    first = program_profile(rust("first"))
    second = program_profile(rust("second"))
    assert "test_config" in first["operations"]
    assert first["operations"]["test_config"] != second["operations"]["test_config"]


def test_macro_call_inside_closure_retains_lexical_parameter_scope():
    text = 'fn check(){ let prop = unrelated(); '
    text += 'assert_eq!(values.map(|prop| prop.value()), expected); }'
    profile = program_profile(program('macro_closure', text, 'x.rs'))
    value = repr(profile['operations']['value'])
    assert 'parameter' in value
    assert 'unrelated' not in value


def test_macro_helper_call_uses_same_outer_source_scope():
    text = 'fn pass(value: &str){ target(value); } '
    text += 'fn check(){ assert_eq!(pass("source()"), expected); }'
    profile = program_profile(program('macro_helper', text, 'x.rs'))
    assert 'source' in repr(profile['operations']['target'])


@pytest.mark.parametrize('inside', [
    '{ let pass = |x| x; pass("decoy()") }',
    '{ fn pass(value: &str) {} pass("decoy()") }',
    '{ use other::{pass}; pass("decoy()") }',
    '{ for pass in callbacks { pass("decoy()"); } }',
    'if let Some(pass) = maybe { pass("decoy()") }',
    '{ while let Some(pass) = next() { pass("decoy()"); } }',
    'match maybe { Some(pass) => pass("decoy()"), _ => "" }',
    'values.map(|(other, pass)| pass("decoy()"))',
])
def test_macro_local_binding_blocks_only_its_own_helper_scope(inside):
    text = 'fn pass(value: &str){ target(value); } '
    text += 'fn check(){ assert_eq!(' + inside + ', expected); pass("real()"); }'
    profile = program_profile(program('macro_local', text, 'x.rs'))
    target = repr(profile['operations']['target'])
    assert 'decoy' not in target
    assert 'real' in target


def test_macro_local_initializer_can_read_the_outer_helper():
    text = 'fn pass(value: &str){ target(value); } '
    text += 'fn check(){ assert_eq!({ let pass = pass("real()"); pass }, expected); }'
    profile = program_profile(program('macro_initializer', text, 'x.rs'))
    assert 'real' in repr(profile['operations']['target'])


def test_destructured_rust_parameter_does_not_shift_later_argument_slots():
    text = 'fn pass((left,right):(&str,&str),noise:&str){ target(right); other(noise); } '
    text += 'fn check(){ pass(("left()","right()"),"decoy()"); }'
    profile = program_profile(program('parameter_slots', text, 'x.rs'))
    assert 'decoy' not in repr(profile['operations']['target'])
    assert 'decoy' in repr(profile['operations']['other'])
    assert any(row['kind'] == 'destructured_parameter_flow_unresolved'
               for row in profile['issues'])


def test_braced_macro_projection_does_not_merge_adjacent_functions():
    text = 'use example::Value; fn display(){ assert_eq!(Value::from(1), indoc! {r#"{x}"#}); } '
    text += 'fn later(){ assert_eq!(Value::from(2), indoc! {r#"{y}"#}); }'
    profile = program_profile(program('macro_braces', text, 'x.rs'))
    assert 'example.Value::from' in profile['operations'] or 'example.Value.from' in profile['operations']
    assert not any(row['kind'] == 'unparsed_macro_call' for row in profile['issues'])


def test_value_recipe_follows_aliases_without_a_depth_cutoff():
    def script(label):
        return program(
            label,
            'value = "{'
            + label
            + '}"\n'
            + "\n".join(
                f"alias{i} = " + ("value" if i == 0 else f"alias{i - 1}")
                for i in range(7)
            )
            + "\nresult = target(alias6)\nassert result.value is None\n",
        )

    first, second = (program_profile(script(label)) for label in ["left", "right"])
    assert first["operations"]["target"] != second["operations"]["target"]
    assert "None" in repr(first["operations"]["target"])


def test_global_type_provider_and_project_clone_are_kept():
    p = program(
        "typed",
        "from typing import TypedDict\nclass TD(TypedDict):\n    a: int\n"
        "def check():\n    result = target({}, TD)\n    assert result.value is None\n    obj.Clone()\n",
    )
    profile = program_profile(p)["operations"]
    assert "typing.TypedDict" in repr(profile["target"])
    assert "Clone" in profile


def test_host_string_conversion_is_not_an_input_program_consumer():
    host = program(
        "host",
        "package p\nfunc check(){ result := string(value); println(result) }",
        "x.go",
    )
    embedded = program(
        "embedded",
        "package p\nfunc check(){ Compile(`try { raise(42) } catch e { e }`); Compile(`string(5)`) }",
        "x.go",
    )
    host_rows = program_profile(host)["operations"]["string"]
    assert all(not row[2] for row in host_rows)
    rows = program_profile(embedded)["operations"]["Compile"]
    assert any(("input_handler_source", "raise") in row[2] for row in rows)
    assert any(("input_call", "string") in row[2] for row in rows)


def test_parameter_shadow_and_attribute_store_do_not_replace_object_recipe():
    p = program(
        "object",
        'value = "{global}"\ndef check(value):\n    obj = Client("{configured}")\n'
        "    obj.value = 2\n    obj.send(value)\n",
    )
    profile = repr(program_profile(p)["operations"]["send"])
    assert "Client" in profile
    assert "parameter" in profile


def test_observation_through_plain_alias_is_retained():
    p = program("alias", "r = target()\nq = r\nassert q.value is None\n")
    assert "assert" in repr(program_profile(p)["operations"]["target"])


def test_historical_expected_categories_and_go_failure_guards_remain_distinct():
    def test_case(category):
        return program(
            category,
            'package p\nimport "strings"\nfunc check(){err := target(); '
            'if err == nil || !strings.Contains(err.Error(), "'
            + category
            + '") { panic(err) }}',
            "x.go",
        )

    expired = program_profile(test_case("expired"))["operations"]["target"]
    unknown = program_profile(test_case("unknown"))["operations"]["target"]
    assert expired != unknown
    assert "historical_condition" in repr(unknown)
    assert "unknown" in repr(unknown)


def test_embedded_handler_tokens_ignore_quoted_calls_and_comment_only_uses():
    p = program(
        "quoted",
        'package p\nfunc check(){ Compile(`try { print("raise(42)") } catch e { 1 /* e */ }`) }',
        "x.go",
    )
    facets = program_profile(p)["operations"]["Compile"][0][2]
    assert ("input_call", "print") in facets
    assert ("input_call", "raise") not in facets
    assert ("input_handler_binding", "used") not in facets


def test_numeric_relation_preserves_unit_offset():
    profiles = [
        program_profile(
            program(
                str(offset), f"result = target(seq + {offset})\nassert result is None\n"
            )
        )
        for offset in [1, 1000]
    ]
    assert profiles[0]["operations"]["target"] != profiles[1]["operations"]["target"]


def test_repeated_state_setup_retains_its_symbolic_control_condition():
    once = program(
        "once",
        "package p\nfunc check(){ db := Open(); db.Set(key, value, Sync); "
        "err := db.Lookup(1); _ = err }",
        "x.go",
    )
    repeated = program(
        "repeated",
        "package p\nfunc check(){ db := Open(); "
        "for i := 0; i < retention+10; i++ { db.Set(key, value, Sync) }; "
        "err := db.Lookup(1); _ = err }",
        "x.go",
    )
    first = program_profile(once)["operations"]["Lookup"]
    second = program_profile(repeated)["operations"]["Lookup"]
    assert first != second
    assert "for_statement" in repr(second)
    assert "10" in repr(second)


def test_joint_selection_names_only_concrete_materials_and_obeys_budget():
    agents = [program("agent", 'r = target({"a": "bad"})\nprint(r.value)\n')]
    peers = [
        program("none", 'r = target({"a": 1})\nassert r.value is None\n'),
        program("error", 'r = target({"b": 2})\nassert r.error is not None\n'),
    ]
    result = search_program_pairs(agents, peers, budget=1)
    actual = [c for c in result["candidates"] if c["B"] is not None]
    assert len(actual) == 1
    assert actual[0]["A"] == "agent"
    assert actual[0]["B"] in {"none", "error"}
    assert result["summary"]["connected_AB_domain"] == 2
    assert len(result["programs"]) == 3


def test_material_budget_counts_single_programs_and_names_final_evidence():
    agents = [
        {**program("agent", 'r = target({"a": "bad"})\nprint(r.value)\n'), "name": "agent"},
        {**program("other", 'r = target({"a": 1})\nassert r.error is None\n'), "name": "other"},
    ]
    result = search_program_pairs(
        agents, [], budget=2, selection="material_budget",
        guidance=public_guidance("target validates its input", ""),
    )
    candidates = result["candidates"]
    assert len(candidates) <= 2
    assert result["summary"]["emitted_material_packages"] == len(candidates)
    assert [row["candidate"] for row in result["ranking_evidence"]] == [row["id"] for row in candidates]
    initial = {row["candidate"]: row for row in result["initial_AB_ranking_evidence"]}
    assert all(row["source_effect_matches"] == [] for row in initial.values())
    assert all(candidate["B"] is None or candidate["id"] in initial for candidate in candidates)
    assert all("AB_search_evidence" not in row for row in result["ranking_evidence"])


def test_source_callback_link_enters_without_a_shared_call_name():
    host = "const signal = spy(); global.publish = signal; global.State = {closed: true}; expect(signal).calledWith('packet');"
    donor = "function component() { engine.register(() => { if (State.closed) return; publish('packet'); }); }"
    sources = {
        'host': {'path': '/app/check.js', 'text': host, 'sha256': hashlib.sha256(host.encode()).hexdigest()},
        'donor': {'path': '/app/component.js', 'text': donor, 'sha256': hashlib.sha256(donor.encode()).hexdigest()},
    }
    agent = {**program('agent', host, '/app/check.js'), 'name': 'check', 'source': 'host',
             'body_range': [0, len(host)], 'ranges': [[0, len(host)]]}
    result = search_program_pairs(
        [agent], [], selection='material_budget', budget=1,
        guidance=public_guidance('A closed State suppresses published packets.', ''),
        sources=sources, submitted_sha={'/app/component.js': sources['donor']['sha256']},
    )
    candidate, = result['candidates']
    assert candidate['A'] == 'agent'
    selected = next(p for p in result['programs'] if p['id'] == candidate['B'])
    assert selected['kind'] == 'production_callback'
    assert candidate['proposal_directions'][0]['common_operations'] == []
    assert candidate['connections'][0]['kind'] == 'shared_global_guard_callback'
    assert result['summary']['source_callback_cells'] == 1
    assert result['summary']['emitted_material_packages'] == 1
    assert result['initial_AB_ranking_evidence'][0]['source_callback_matches']


def test_identical_closed_material_chooses_one_actual_source_not_a_version_union():
    same = "r = target(1)\nassert r == 1\n"
    result = search_program_pairs(
        [program("a", same), program("b", same)], [], budget=10
    )
    assert [p["id"] for p in result["programs"]] == ["a"]
    assert result["candidates"] == [
        {
            "id": result["candidates"][0]["id"],
            "A": "a",
            "B": None,
            "connections": [{"kind": "within_validation_program"}],
        }
    ]
    assert result["deferred_exact_text_copies"] == [
        {"program": "b", "selected": "a", "basis": "same_closed_material_text"}
    ]


def test_equal_text_in_distinct_import_namespaces_retains_both_actual_programs():
    body = "from .support import target\nr = target(1)\nassert r is None\n"
    result = search_program_pairs(
        [program("first", body, "one/test.py"), program("second", body, "two/test.py")],
        [],
        budget=10,
    )
    assert {p["id"] for p in result["programs"]} == {"first", "second"}
    assert result["deferred_exact_text_copies"] == []


def test_imported_go_assertions_observe_subject_without_creating_joins():
    p = program("go", 'package p\nimport ("testing"; check "example.org/internal/require")\n'
                'func TestX(t *testing.T) { result := target(); check.NoError(t, result); t.Helper() }',
                "x_test.go")
    operations = program_profile(p)["operations"]
    assert set(operations) == {"target"}
    assert "observer_call" in repr(operations["target"])
    assert "example.org/internal/require.NoError" in repr(operations["target"])


def test_assert_named_project_operation_with_non_testing_receiver_is_kept():
    p = program("project", 'package p\nimport require "example.org/require"\n'
                'func check(){ require.Equal(value, other) }', "x.go")
    assert "example.org/require.Equal" in program_profile(p)["operations"]


def test_go_testing_parameter_does_not_reclassify_another_functions_receiver():
    p = program("scopes", 'package p\nimport "testing"\n'
                'func TestX(t *testing.T) { t.Helper() }; '
                'func probe(t *Client) { t.Compare() }', "x.go")
    operations = program_profile(p)["operations"]
    assert "Compare" in operations
    assert "Helper" not in operations


def test_go_plain_assignment_connects_vm_receiver_to_its_input_program():
    p = program("vm", 'package p\nfunc probe(){ var v *VM; '
                'v = NewVM(`f := func(){ a := 0; return func(){ a += 1 } }; out=f()`); '
                'err := v.Run(); if err != nil { panic(err) } }', "x.go")
    profile = program_profile(p)["operations"]["Run"]
    assert "unresolved_reference', 'v'" not in repr(profile)
    assert any(row[2] for row in profile)
    assert "NewVM" in repr(profile)


def test_reassigned_result_retains_its_later_observation():
    p = program("go", 'package p\nfunc probe(){ var result int; var alias int; '
                'result = target(); alias = result; if alias != 0 { panic(alias) } }', "x.go")
    profile = program_profile(p)["operations"]["target"]
    assert "historical_condition" in repr(profile)


def test_javascript_input_property_roles_remain_distinguishable():
    def check(key):
        return program_profile(program(key, 'target({' + key + ': "row"})', "x.js"))["operations"]["target"]
    assert check("flexDirection") != check("display")
    assert "flexDirection" in repr(check("flexDirection"))


def test_go_observation_keeps_field_selectors():
    p = program("field", 'package p\nfunc probe(){ r := target(); '
                'if r.Ready != r.Closed { panic(r) } }', "x.go")
    profile = repr(program_profile(p)["operations"]["target"])
    assert "Ready" in profile and "Closed" in profile


def test_task_relation_search_emits_concrete_materials_and_explicit_host_directions():
    agents = [dict(program("first", "value = target(1)\nassert value is None\n"), name="first"),
              dict(program("second", "value = target(2)\nassert value == 2\n"), name="second")]
    result = search_program_pairs(agents, [], budget=10, selection="task_relations",
                                  guidance=public_guidance("The target operation returns a value.", ""))
    pairs = [candidate for candidate in result["candidates"] if candidate["B"] is not None]
    assert len(pairs) == 1
    assert {pairs[0]["A"], pairs[0]["B"]} == {"first", "second"}
    assert [(row["host"], row["donor"]) for row in pairs[0]["proposal_directions"]] == [
        (pairs[0]["A"], pairs[0]["B"])]
    assert result["summary"]["emitted_A_only"] == 2
    assert len(result["ranking_evidence"]) == 1


def test_repeated_value_dependencies_keep_linear_recipe_growth():
    sizes = []
    for depth in [6, 12]:
        text = 'v0 = "seed"\n' + ''.join(f'v{i} = (v{i-1}, v{i-1})\n' for i in range(1, depth+1))
        text += f'target(v{depth})\n'
        profile = program_profile(program(str(depth), text))["operations"]["target"]
        sizes.append(len(repr(profile)))
        assert "definition_ref" in repr(profile)
    assert sizes[1] < 3 * sizes[0]


def test_shared_input_object_is_distinct_from_two_independent_constructions():
    shared = program_profile(program("same", "a = Client()\ntarget(a, a)\n"))["operations"]["target"]
    separate = program_profile(program("distinct", "a = Client()\nb = Client()\ntarget(a, b)\n"))["operations"]["target"]
    assert shared != separate
    assert "definition_ref" in repr(shared)


def test_imported_name_shadowed_by_parameter_keeps_the_local_role():
    ts = program("ts", 'import { expect } from "@jest/globals"; '
                  'function check(expect) { return expect(value); }', "x.ts")
    assert "expect" in program_profile(ts)["operations"]
    py = program("py", "from vendor import code\ndef check(code):\n    return target(code)\n")
    inputs = repr(program_profile(py)["operations"]["target"])
    assert "parameter" in inputs
    assert "vendor.code" not in inputs


def test_compound_assignment_keeps_prior_input_and_update_control():
    def check(limit):
        text = 'package p\nfunc probe(){ code := `source()`; '
        text += f'for i:=0; i<{limit}; i++ {{ code += `; extra()` }}; Run(code) }}'
        return program_profile(program(str(limit), text, "x.go"))["operations"]["Run"]
    once, many = check(1), check(100)
    assert once != many
    assert "augmented_update" in repr(many)
    assert any(("input_call", "source") in row[2] and ("input_call", "extra") in row[2] for row in many)


def test_loop_header_update_does_not_control_itself_recursively():
    text = 'package p\nfunc probe(){ code := `source()`; '
    text += 'for i:=0; i<100; i+=1 { code += `; extra()` }; Run(code) }'
    profile = program_profile(program("loop", text, "x.go"))["operations"]["Run"]
    assert "augmented_update" in repr(profile)
    assert "100" in repr(profile)


def test_go_inner_binding_does_not_replace_outer_receiver_source():
    text = 'package p\nfunc probe(){ v := NewVM(`source()`); '
    text += 'if enabled { v := NewVM(`unrelated()`); _ = v }; v.Run() }'
    profile = program_profile(program("scope", text, "x.go"))["operations"]["Run"]
    assert any(("input_call", "source") in row[2] for row in profile)
    assert all(("input_call", "unrelated") not in row[2] for row in profile)


def test_go_inner_result_does_not_inherit_outer_result_observation():
    text = 'package p\nimport ("testing"; check "example.org/require")\n'
    text += 'func TestX(t *testing.T){ _,ok:=r.Next(); '
    text += 'if enabled { ids,ok:=Decode(); _=ids; _=ok }; check.False(t,ok) }'
    operations = program_profile(program("scope", text, "x.go"))["operations"]
    assert "example.org/require.False" in repr(operations["Next"])
    assert "example.org/require.False" not in repr(operations["Decode"])


def test_go_inner_client_named_like_testing_parameter_remains_a_subject():
    text = 'package p\nimport "testing"\nfunc TestX(t *testing.T){ '
    text += 'if enabled { t:=Client(); t.Compare() }; t.Helper() }'
    operations = program_profile(program("scope", text, "x.go"))["operations"]
    assert "Compare" in operations and "Helper" not in operations


def test_plain_self_update_reads_the_previous_binding_value():
    cases = [
        ("x.py", 'code = "source()"\ncode = code + "; extra()"\ntarget(code)\n'),
        ("x.go", 'package p\nfunc probe(){ code:=`source()`; code=code+`; extra()`; target(code) }'),
        ("x.go", 'package p\nfunc probe(){ code:=[]string{`source()`}; code=append(code,`; extra()`); target(code) }'),
    ]
    for path, text in cases:
        profile = program_profile(program(path, text, path))["operations"]["target"]
        assert any(("input_call", "source") in row[2] and ("input_call", "extra") in row[2] for row in profile)


def test_assignment_call_input_is_evaluated_before_its_output_binding():
    p = program("assign", 'code = "source()"\ncode = target(code)\n')
    profile = program_profile(p)
    assert any(("input_call", "source") in row[2] for row in profile["operations"]["target"])


def test_repeated_helper_arguments_keep_linear_recipe_growth():
    sizes = []
    for depth in [4, 10]:
        text = "def f0(x):\n    target(x)\n"
        text += ''.join(f'def f{i}(x):\n    f{i-1}(x)\n    f{i-1}(x)\n' for i in range(1, depth+1))
        text += f'f{depth}("source()")\n'
        profile = program_profile(program(str(depth), text))["operations"]["target"]
        sizes.append(len(repr(profile)))
        assert any(("input_call", "source") in row[2] for row in profile)
    assert sizes[1] < 3 * sizes[0]


def test_dynamic_constructor_keeps_its_callee_module_identity():
    def case(module):
        return program_profile(program(module, 'const C = require("' + module
                                      + '").Reporter; const instance = new C({});', "x.js"))
    real, fake = case("./real_reporters"), case("./fake_reporters")
    assert real["operations"]["C"] != fake["operations"]["C"]
    assert "callable" in repr(real["operations"]["C"])
    assert "./real_reporters" in repr(real["operations"]["C"])


def test_static_constructor_does_not_inline_all_methods_as_a_callable_argument():
    text = 'class Client:\n    def unused(self):\n        return "unrelated_marker"\nClient()\n'
    profile = program_profile(program("class", text))["operations"]["Client"]
    assert "unrelated_marker" not in repr(profile)
    assert "callable" not in repr(profile)


def test_commonjs_loader_and_test_hooks_are_not_independent_join_keys():
    p = program("js", 'const x = require("./target"); beforeEach(() => reset()); '
                'const result = x.run(); expect(result).toEqual(42);', "x.test.js")
    operations = program_profile(p)["operations"]
    assert "require" not in operations
    assert "beforeEach" not in operations
    assert "expect" not in operations
    assert "run" in operations
    assert "observer_call" in repr(operations["run"])


def test_local_js_api_named_require_or_expect_remains_a_subject():
    p = program("js", 'function check(require, expect) { return () => { '
                'const value = require("key"); expect(value); }; }', "x.js")
    operations = program_profile(p)["operations"]
    assert {"require", "expect"} <= operations.keys()
