import hashlib

import pytest

from eviweave.anchors import _parser
from eviweave.directed_index import _grammar
from eviweave.material_opportunities import (
    material_source_facts,
    rank_single_programs,
    select_material_candidates,
)
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile


def program(source, path="probe.py"):
    return {"id": hashlib.sha256(source.encode()).hexdigest(), "name": "probe",
            "text": source, "path": path, "agent_eligible": True}


def facts(source, path="probe.py"):
    p = program(source, path)
    root = _parser(_grammar(path)).parse(source.encode()).root_node
    return material_source_facts(p, root)


def typed(rows):
    return [row for row in rows["records"] if row["kind"] == "typed_argument_alignment"]


def test_record_schema_uses_lexical_scope_and_ignores_comments_as_arguments():
    source = '''
def first():
    class Record:
        value: int
    convert( # argument comment
        {'value': 'text', # dictionary comment
        }, Record)
def second():
    class Record:
        value: bytes
    convert({'value': b'bytes'}, Record)
'''
    rows = typed(facts(source))
    assert {(row["type_slot"], row["data_slot"]) for row in rows} == {(1, 0)}
    assert {row["alignment"] for row in rows} == {
        (("int", "str", False),), (("bytes", "bytes", False),)}
    assert all(source.encode()[slice(*row["schema_range"])].startswith(b"class Record") for row in rows)


@pytest.mark.parametrize("body", [
    "def exercise(Record):\n    convert({'value': 'text'}, Record)\n",
    "Record = external_type\nconvert({'value': 'text'}, Record)\n",
    "def exercise():\n    convert({'value': 'text'}, Record)\n    Record = external_type\n",
    "from elsewhere import Record\nconvert({'value': 'text'}, Record)\n",
])
def test_shadowed_schema_keeps_unresolved_source_instead_of_false_alignment(body):
    result = facts("class Record:\n    value: int\n" + body)
    assert not typed(result)
    assert any(row["kind"] == "material_schema_binding_shadowed" for row in result["issues"])


def test_schema_keywords_and_source_defaults_do_not_claim_required_fields():
    result = typed(facts('''
from typing import TypedDict
class Record(TypedDict, total=False):
    value: str
convert({'value': f'{dynamic}'}, Record)
'''))
    assert result[0]["class_keywords"] == ["total=False"]
    assert result[0]["alignment"] == (("str", "JoinedStr", False),)


def test_configuration_order_is_same_owner_and_scale_invariant():
    source = 'render(<Box gridTemplateColumns="bounded(2, 4) 1fr" width={8}/>);\n'
    other = 'render(<Box gridTemplateColumns="bounded(10, 20)" width={1}/>);\n'
    rows = [row for row in facts(source + other, "probe.tsx")["records"]
            if row["kind"] == "configuration_expression"]
    first = next(row for row in rows if row["range"][0] < len(source))
    assert first["shape"] == (("number", "unitless"), ("number", "unitless"))
    assert first["comparisons"] == ((0, 1, "<"),)
    assert {row["comparison"] for row in first["siblings"]} == {"<"}
    scaled = facts(source.replace("(2, 4)", "(20, 40)").replace("{8}", "{80}"), "probe.tsx")
    scaled_row = next(row for row in scaled["records"] if row["kind"] == "configuration_expression")
    assert scaled_row["shape"] == first["shape"]
    assert scaled_row["comparisons"] == first["comparisons"]
    assert [(r["position"], r["comparison"]) for r in scaled_row["siblings"]] == [
        (r["position"], r["comparison"]) for r in first["siblings"]]


def test_public_cli_port_needs_actual_nonliteral_argument_segment():
    source = "run('--watch', str(first), str(second), '--limit', '3')\nprint('done')\n"
    p = program(source)
    guidance = public_guidance("--watch accepts multiple paths. --limit caps results.", "")
    queue = rank_single_programs([p], [program_profile(p, collect_material_facts=True)], [0], guidance)["candidates"]
    assert queue[0]["group"] == ("cli_input", "--watch")
    receipt = queue[0]["receipt"]
    assert receipt["argument_expressions"] == ("str(first)", "str(second)")
    assert [source.encode()[slice(*span)].decode() for span in receipt["argument_ranges"]] == ["str(first)", "str(second)"]


def test_callback_registration_does_not_cross_shadowed_receiver_binding():
    p = program("""
const client = makeClient();
client.on('complete', function() {});
function other(client) { client.finish(); }
""", "probe.js")
    guidance = public_guidance("client.finish directly emits complete.", "")
    queue = rank_single_programs([p], [program_profile(p, collect_material_facts=True)], [0], guidance)["candidates"]
    assert not any(row["group"][0] == "callback_observation" for row in queue)


def test_deferred_argument_requires_real_record_producer_and_unchanged_binding():
    valid = """
const timer = sandbox.stub();
const callback = timer.lastCall.args[0];
callback();
"""
    result = facts(valid, "probe.js")
    rows = [row for row in result["records"] if row["kind"] == "recorded_callback_argument_invocation"]
    assert len(rows) == 1 and rows[0]["argument_slot"] == "0"
    assert valid.encode()[slice(*rows[0]["producer_range"])] == b"timer = sandbox.stub()"
    unrelated = facts("client.query('x'); const values = [function(){}]; const cb = values[0]; cb();", "probe.js")
    assert not any(row["kind"] == "recorded_callback_argument_invocation" for row in unrelated["records"])
    overwritten = facts(valid.replace("callback();", "callback = other; callback();"), "probe.js")
    assert not any(row["kind"] == "recorded_callback_argument_invocation" for row in overwritten["records"])
    assert any(row["kind"] == "material_indexed_callable_reassigned" for row in overwritten["issues"])


@pytest.mark.parametrize("access", ["timer.lastCall.args", "timer.firstCall.args", "timer.getCall(0).args"])
def test_recorded_argument_aliases_preserve_binding_provenance(access):
    source = ("const timer = sandbox.stub(); const args = " + access + "; "
              "const forwarded = args; const callback = forwarded[0]; callback();")
    rows = [row for row in facts(source, "probe.js")["records"]
            if row["kind"] == "recorded_callback_argument_invocation"]
    row, = rows
    assert row["argument_slot"] == "0"
    assert source.encode()[slice(*row["record_range"])] in {
        b"timer.lastCall", b"timer.firstCall", b"timer.getCall(0)"}
    definitions = [source.encode()[slice(*part["definition_range"])] for part in row["alias_path"]]
    assert b"forwarded = args" in definitions and b"args = " + access.encode() in definitions
    assert source.encode()[slice(*row["producer_range"])] == b"timer = sandbox.stub()"


@pytest.mark.parametrize("source", [
    "const timer = sandbox.stub(); let args = timer.lastCall.args; args = [other]; const cb = args[0]; cb();",
    "const timer = sandbox.stub(); const args = timer.lastCall.args; { const args = [other]; const cb = args[0]; cb(); }",
    "const timer = external(); const args = timer.lastCall.args; const cb = args[0]; cb();",
    "let timer = sandbox.stub(); timer = other; const args = timer.lastCall.args; const cb = args[0]; cb();",
    "const timer = sandbox.stub(); const args = timer.lastCall.args; let cb = args[0]; cb += other; cb();",
])
def test_recorded_argument_aliases_do_not_cross_shadowing_or_competing_writes(source):
    assert not any(row["kind"] == "recorded_callback_argument_invocation"
                   for row in facts(source, "probe.js")["records"])


def test_recorded_argument_opportunity_survives_public_paraphrase_with_explicit_relevance():
    source = "const timer = sandbox.stub(); const args = timer.lastCall.args; const cb = args[0]; cb();"
    p = program(source, "probe.js")
    analysis = program_profile(p, collect_material_facts=True)
    queues = [rank_single_programs([p], [analysis], [0], public_guidance(issue, ""))["candidates"]
              for issue in ["Invoke the scheduled callback", "Invoke the scheduled function"]]
    assert len(queues[0]) == len(queues[1]) == 1
    assert [(q[0]["key"], q[0]["level"], q[0]["specificity"]) for q in queues][0] == (
        queues[1][0]["key"], 1, (False,))
    target = program("client.finish(); " + source, "probe.js")
    ranked = rank_single_programs([target], [program_profile(target, collect_material_facts=True)], [0],
                                  public_guidance("finish invokes the scheduled function", ""))["candidates"]
    candidate = next(row for row in ranked if row["group"][0] == "deferred_call_stage")
    assert candidate["level"] == 3
    assert candidate["receipt"]["task_relation"] == "same_validation_program"
    assert candidate["receipt"]["public_operation_context"][0]["api"].endswith("finish")


def test_configuration_sibling_priority_requires_public_field_relevance():
    base = 'render(<Box gridTemplateColumns="bounded(2, 4)"/>);'
    variant = base.replace('/>', ' data-instrument-count={999}/>')
    def ranked(source, issue):
        p = program(source, "probe.tsx")
        return rank_single_programs([p], [program_profile(p, collect_material_facts=True)], [0],
                                    public_guidance(issue, ""))["candidates"][0]
    before = ranked(base, "gridTemplateColumns preserves bounds")
    after = ranked(variant, "gridTemplateColumns preserves bounds")
    assert (before["key"], before["specificity"]) == (after["key"], after["specificity"])
    assert len(after["receipt"]["siblings"]) == 2  # Raw evidence is retained.
    relevant = ranked(variant, "gridTemplateColumns respects data-instrument-count")
    assert relevant["specificity"] == (True,)


def test_projection_failure_and_profile_issues_stay_named_in_unresolved():
    p = program("class Record:\n value: int\ndef broken(:\n")
    analysis = program_profile(p, collect_material_facts=True)
    assert analysis["material_source_facts"]["records"] == []
    result = rank_single_programs([p], [analysis], [0], public_guidance("convert Record", ""))
    assert result["unresolved"][0]["program"] == p["id"]
    kinds = {row["kind"] for row in result["unresolved"][0]["issues"]}
    assert {"program_projection_parse_error", "material_source_parse_error"} <= kinds


def budget_inputs():
    programs = [program(f"class Record:\n value: int\nr = {name}({{'value': 'text'}}, Record)\nprint(r)\n")
                for name in ["alpha", "beta", "gamma", "delta"]]
    programs.extend([program("print('helper one')\n"), program("print('helper two')\n")])
    analyses = [program_profile(p, collect_material_facts=True) for p in programs]
    guidance = public_guidance("alpha(), beta(), gamma(), delta() support records.", "")
    queue = rank_single_programs(programs, analyses, range(4), guidance)["candidates"]
    u = [row["A"] for row in queue]
    helpers = [p["id"] for p in programs[4:]]

    def pair(a, b):
        return {"id": hashlib.sha256((a + "\0" + b).encode()).hexdigest(), "A": a, "B": b,
                "connections": [{"kind": "same_operation_program_context", "api": "print"}]}

    pairs = [pair(u[3], helpers[0]), pair(u[2], helpers[1]), pair(u[0], u[1]), pair(u[3], helpers[1])]
    evidence = [{"source_parameter_matches": [], "source_callback_matches": [], "source_effect_matches": [], "target_relation_receipts": []} for _ in pairs]
    return programs, analyses, guidance, pairs, evidence


def test_one_real_ab_can_replace_two_unary_packages_and_refill_without_union():
    programs, analyses, guidance, pairs, evidence = budget_inputs()
    result = select_material_candidates(programs, analyses, range(4), pairs, evidence, guidance, budget=4)
    assert len(result["candidates"]) == 4
    replacement = next(row for row in result["budget_receipt"]["replacements"] if len(row["preserved_programs"]) == 2)
    selected = next(row for row in result["candidates"] if row["id"] == replacement["new_AB_candidate"])
    assert set(replacement["preserved_programs"]) == {selected["A"], selected["B"]}
    assert {row["candidate"] for row in result["evidence"]} == {row["id"] for row in result["candidates"]}
    assert all("AB_search_evidence" not in row for row in result["evidence"])


def test_later_selected_ab_releases_earlier_identical_unary_slot():
    programs, analyses, guidance, pairs, evidence = budget_inputs()
    queue = rank_single_programs(programs, analyses, range(4), guidance)["candidates"]
    pairs[1] = {**pairs[1], "A": queue[0]["A"], "id": "later_ab"}
    result = select_material_candidates(programs, analyses, range(4), pairs, evidence, guidance, budget=4)
    assert len(result["candidates"]) == 4
    assert any(row.get("existing_AB_candidate") == "later_ab" for row in result["budget_receipt"]["replacements"])
    assert any(row["requested_stream"] == "refill_redundant_unary" for row in result["candidates"])


def test_exhausted_streams_and_zero_budget_do_not_emit_free_unaries():
    programs, analyses, guidance, _, _ = budget_inputs()
    result = select_material_candidates(programs, analyses, range(4), [], [], guidance, budget=2)
    assert len(result["candidates"]) == 2 and all(row["B"] is None for row in result["candidates"])
    empty = select_material_candidates(programs, analyses, range(4), [], [], guidance, budget=0)
    assert empty["candidates"] == []
