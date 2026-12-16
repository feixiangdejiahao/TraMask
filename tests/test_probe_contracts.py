"""Executable checks for the observation and assertion boundaries."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from eviweave.contracts import evaluate_contract, validate_contract
from eviweave.observation_table import compile_body
from eviweave.probe import (
    parse_graft_observations,
    reported_row_phases,
    select_probe_event,
    wrap_stage3_atomic_test,
)


def _run(tmp_path: Path, lang: str, body: str) -> dict:
    path = tmp_path / ("probe.py" if lang == "python" else "probe.mjs")
    runner = sys.executable if lang == "python" else shutil.which("node")
    if runner is None:
        pytest.skip("node not installed")
    wr = wrap_stage3_atomic_test(
        {"body": body, "imports": ""}, slot_dest=str(path), slot_cmd=runner,
    )
    suffix = "\ntest_eviweave_oracle_pilot()\n" if lang == "python" else ""
    path.write_text(wr["code"] + suffix)
    proc = subprocess.run([runner, str(path)], capture_output=True, text=True, timeout=10, check=False)
    return {
        "status": "completed",
        "returncode": proc.returncode,
        "arms": parse_graft_observations(proc.stdout),
    }


@pytest.mark.parametrize(("inputs", "expected"), [
    ([0, 0], "setup_error"),
    ([0, 1], "ok"),
    ([1, 1], "ok"),
])
def test_table_replay_distinguishes_preparation_from_domain_errors(tmp_path, inputs, expected):
    body = compile_body("test.js", inputs, """
if (x) stage("operation");
throw new Error("unavailable");
""")
    result = _run(tmp_path, "javascript", body)
    event, reason, index = select_probe_event(result, fixed_index=0)
    assert reason == ("ok_fixed_idx_0" if expected == "ok" else expected)
    assert index == 0
    assert reported_row_phases(event) == ["operation" if x else "setup" for x in inputs]
    assert all(row["error"] == "Error: unavailable" for row in event["value"]["rows"])
    grade = evaluate_contract({"op": "returns", "path": []}, event)
    assert (grade["reason"] == "setup_error") == (expected == "setup_error")


@pytest.mark.parametrize(("lang", "body"), [
    ("python", """
        values = list(range(300))
        return {"values": values, "rows": {str(i): i for i in values}, "raw": bytes(300)}
    """),
    ("javascript", """
        const values = Array.from({length: 300}, (_, i) => i);
        return {values, rows: Object.fromEntries(values.map(i => [i,i])), raw: new Uint8Array(300)};
    """),
])
def test_lengths_and_last_elements_use_the_full_observation(tmp_path, lang, body):
    result = _run(tmp_path, lang, body)
    event, reason, _ = select_probe_event(result)
    assert reason == "ok"
    for path in (["values"], ["rows"], ["raw", "__ew_bytes"]):
        assert evaluate_contract({"op": "length_equals", "path": path, "value": 300}, event)["status"] == "pass"
    last = {"op": "not_contains", "path": ["values"], "value": 299}
    assert evaluate_contract(last, event)["status"] == "fail"
    assert select_probe_event(dict(result, returncode=1))[1] == "runner_failed_after_return"
    assert select_probe_event(dict(result, status="timeout"))[1] == "timeout"


@pytest.mark.parametrize(("lang", "body"), [
    ("python", "a = []\na.append(a)\nreturn {'value': a}"),
    ("javascript", "const a = []; a.push(a); return {value: a};"),
])
def test_unrepresentable_observations_do_not_become_string_values(tmp_path, lang, body):
    result = _run(tmp_path, lang, body)
    assert select_probe_event(result) == (None, "obs_error", None)
    assert "circular" in result["arms"]["graft"]["obs_errors"][0]


def test_only_explicit_outcome_predicates_grade_a_target_throw(tmp_path):
    (tmp_path / "api.py").write_text("def parse():\n    raise SyntaxError('bad input')\n")
    result = _run(tmp_path, "python", "from api import parse\nreturn {'parsed': parse()}")
    event, reason, _ = select_probe_event(result)
    assert result["returncode"] != 0 and reason == "ok"
    assert event["outcome"] == "threw" and "SyntaxError" in event["error"]
    assert evaluate_contract({"op": "returns", "path": []}, event)["status"] == "fail"
    assert evaluate_contract({"op": "throws", "path": []}, event)["status"] == "pass"
    for op in ("equals", "has_path", "contains", "not_equals"):
        grade = evaluate_contract({"op": op, "path": ["parsed"], "value": True}, event)
        assert grade["status"] == "ungraded" and grade["reason"] == "no_return_due_to_exception"

    setup = _run(tmp_path, "python", "raise SyntaxError('bad test')")
    setup_event, reason, _ = select_probe_event(setup)
    assert reason == "setup_error"
    assert evaluate_contract({"op": "throws", "path": []}, setup_event)["status"] == "ungraded"


def test_fixture_mismatch_is_ungraded_even_when_reported_inside_the_api():
    event = {
        "outcome": "threw",
        "origin_in_test": False,
        "error": "RuntimeError: Unable to output report: '_io.StringIO' object has no attribute 'name'",
    }
    assert evaluate_contract({"op": "returns", "path": []}, event)["reason"] == "setup_error"


def test_absent_key_null_and_caught_error_are_distinct():
    event = {"outcome": "returned", "value": {"err": None, "result": 42}}
    existence = {"op": "has_path", "path": ["result"]}
    assert evaluate_contract(existence, event)["status"] == "pass"
    assert evaluate_contract(dict(existence, value=None), event)["status"] == "fail"
    assert evaluate_contract(dict(existence, path=["err"], value=None), event)["status"] == "pass"

    caught = {"outcome": "returned", "value": {"thrown": "ParseError: cannot resolve recursive ref"}}
    assert evaluate_contract(existence, caught)["status"] == "fail"
    error = {"op": "equals", "path": ["thrown"], "value": None}
    assert evaluate_contract(error, caught)["status"] == "fail"
    grade = evaluate_contract(dict(error, path=["result"]), caught)
    assert grade["status"] == "ungraded" and grade["reason"] == "missing_path"


def test_json_word_matches_discriminate_the_missing_column():
    field = {"op": "json_contains", "path": ["error"], "value": "a"}
    message = "FeatureSchemaError: missing required selected feature(s)"
    event = {"outcome": "returned", "value": {"error": message + ": a"}}
    assert evaluate_contract(field, event)["status"] == "pass"
    event["value"]["error"] = message
    assert evaluate_contract(field, event)["status"] == "fail"
    assert evaluate_contract(dict(field, op="contains"), event)["status"] == "pass"
    assert evaluate_contract(dict(field, op="not_contains", value=True), event)["status"] == "ungraded"


def test_reject_malformed_paths_and_ambiguous_operands():
    issue = "Return the chosen column."
    for invalid in (
        {"op": "has_path", "path": [], "value": "chosen"},
        {"op": "equals", "value": None},
        {"op": "equals", "path": [-1], "value": True},
        {"op": "throws", "path": ["error"]},
        {"op": "json_contains", "path": [], "value": [""]},
        {"op": "json_not_contains", "path": [], "value": [None]},
    ):
        assert not validate_contract(dict(invalid, issue_quote=issue), issue)[0]


def test_observation_ends_at_the_json_boundary_even_when_logs_share_a_line():
    event = (
        'EVIWEAVE_GRAFT_OBS {"arm":"graft","kind":"value",'
        '"payload":{"outcome":"returned","value":"inside EVIWEAVE_GRAFT_OBS text"}}'
    )
    output = event + "[*] Closed connection to localhost"
    arms = parse_graft_observations(output)
    assert arms["graft"]["events"] == [
        {"outcome": "returned", "value": "inside EVIWEAVE_GRAFT_OBS text"}
    ]
    assert not arms["graft"]["obs_errors"]
    for suffix, reason in [(event, "ambiguous_event_count_2"), (event[:42], "obs_error")]:
        result = {"status": "completed", "returncode": 0,
                  "arms": parse_graft_observations(output + suffix)}
        assert select_probe_event(result) == (None, reason, None)


def test_truncated_second_observation_cannot_make_the_first_unique():
    stdout = (
        'EVIWEAVE_GRAFT_OBS {"arm":"graft","kind":"value","payload":{"outcome":"returned","value":"a\u2028b"}}\n'
        'EVIWEAVE_GRAFT_OBS {"arm":"graft","kind":"value","payload":'
    )
    arms = parse_graft_observations(stdout)
    assert arms["graft"]["events"][0]["value"] == "a\u2028b"
    assert "invalid observation JSON" in arms["graft"]["obs_errors"][0]
    result = {"status": "completed", "returncode": 0, "arms": arms}
    assert select_probe_event(result) == (None, "obs_error", None)


@pytest.mark.parametrize(("path","body"), [
    ("probe.ts", "const go = async () => { return 1 };"),
    ("probe.js", "function go() { return 1 }"),
    ("probe.tsx", "class C { render() { return <div/> } }"),
    ("probe.py", "async def go():\n    return 1"),
])
def test_unused_inner_return_has_no_observation(path, body):
    wr = wrap_stage3_atomic_test({"body":body}, slot_dest=path, slot_cmd="")
    assert wr == {"ok": False, "reason":"missing_outer_return"}


@pytest.mark.parametrize(("path", "imports", "body", "reason"), [
    ("probe.js", "import { broken from 'lib'", "return 1", "syntax_error"),
    ("probe.js", "", "const n: number = 1; return n", "syntax_error"),
    ("probe.ts", "", "const n: number = ; return n", "syntax_error"),
    ("probe.ts", "", "const n = yield* f(); return n", "syntax_error"),
    ("probe.py", "", "yield 1\nreturn {'rows': [1]}", "outer yield"),
    ("probe.tsx", "", "return <div>", "syntax_error"),
    ("probe.ts", "", "return { rows: [] }", "empty_rows"),
    ("probe.ts", "", "return ({'rows': []} as const)", "empty_rows"),
    ("probe.js", "", "const f = () => {return 1}; return {'rows': []}", "empty_rows"),
])
def test_static_probe_rejection_uses_the_wrapped_program(path, imports, body, reason):
    wr = wrap_stage3_atomic_test(
        {"body": body, "imports": imports}, slot_dest=path, slot_cmd="vitest", check_submission=True,
    )
    assert not wr["ok"] and wr["reason"].startswith(reason)


def test_empty_helper_result_does_not_mask_outer_experiment():
    wr = wrap_stage3_atomic_test(
        {"body": "const f = (): never[] => []; return {rows: [{value: <div>{f()}</div>}]}"},
        slot_dest="probe.tsx", slot_cmd="vitest", check_submission=True,
    )
    assert wr["ok"]


def test_javascript_runner_can_accept_jsx_without_typescript_annotations():
    wr = wrap_stage3_atomic_test(
        {"body": "return {rows: [{value: <div/>}]}"},
        slot_dest="probe.js", slot_cmd="jest", check_submission=True,
    )
    assert wr["ok"]


def test_observation_of_an_exception_is_distinct_from_an_empty_return():
    wr = wrap_stage3_atomic_test(
        {"body": "if (!input) return {rows: []}; throw new TypeError('from target')"},
        slot_dest="probe.ts", slot_cmd="vitest", check_submission=True,
    )
    assert wr["ok"]


def test_reported_phases_distinguish_mixed_rows_from_proven_behavior(tmp_path):
    result = _run(tmp_path, "javascript", """
        function call(x) {
          if (!x) throw new SyntaxError("not accepted")
          return null
        }
        const rows = []
        for (const input of [0,1]) {
          try { rows.push({input, phase: 'observed', value: call(input)}) }
          catch (e) { rows.push({input, phase: 'operation', error: e.message}) }
        }
        rows.push({input: 2, phase: 'read', error: 'bad read'})
        rows.push({input: 3, phase: 'observed'})
        rows.push({input: 4, phase: 'observed', value: 'NameError: literal'})
        if (rows.length) return {rows}
    """)
    event, reason, _ = select_probe_event(result)
    assert reason == "ok"
    assert reported_row_phases(event) == ["operation", "observed", "read", "unreported", "observed"]
    assert reported_row_phases({"outcome":"returned", "value":None}) == []
