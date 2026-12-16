"""Tests for `eviweave.probe`, `eviweave.contracts`, `eviweave.agent_tools`, and Phase 1 research helpers."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eviweave.agent_tools import (  # noqa: E402
    MAX_TOOL_LINE_CHARS,
    MAX_TOOL_OUTPUT_CHARS,
    truncate_tool_output,
)
from eviweave.contracts import (  # noqa: E402
    evaluate_contract,
    typed_equal,
    validate_contract,
)
from eviweave.probe import (  # noqa: E402
    _EW_HELPER_JS,
    annotate_sequential_logs,
    detect_slot_runner,
    extract_patch_added_files,
    has_patch_private_imports,
    is_stage3_setup_error,
    parse_graft_observations,
    select_single_event,
    wrap_stage3_atomic_test,
)
from research.v6_host_graft_20261206.evaluation import (  # noqa: E402
    grade_p0_reference_result,
    summarize_oracle_rows,
    summarize_pipeline_rows,
    summarize_review_rows,
)
from research.v6_host_graft_20261206.exp_runtime import (  # noqa: E402
    compute_base_anchor_key,
    load_cached_base_anchor,
)
from research.v6_host_graft_20261206.p0_regression import (  # noqa: E402
    extract_patch_touched_packages,
    extract_patch_touched_source_files,
    has_missing_build_error,
    resolve_inplace_slot,
)


def test_truncate_tool_output_standard_2000_16000_bounds():
    assert MAX_TOOL_LINE_CHARS == 2_000
    assert MAX_TOOL_OUTPUT_CHARS == 16_000

    normal = "src/a.ts:1: export const x = 1;\nsrc/b.ts:2: export const y = 2;"
    assert truncate_tool_output(normal) == normal

    long_line = "dist/type.ts:3: " + ("x" * 5000)
    real_line = "src/real.ts:10: export function parse() {}"
    out = truncate_tool_output(long_line + "\n" + real_line)
    assert "[line truncated:" in out
    assert real_line in out
    assert len(out.splitlines()[0]) < 2100

    big = "\n".join(f"line {i}: " + ("a" * 100) for i in range(300))
    clipped = truncate_tool_output(big)
    assert "<response clipped>" in clipped
    assert len(clipped) < 16_200


def test_patch_file_helpers_and_private_import_guard():
    patch = """diff --git a/packages/core/src/internal_helper.ts b/packages/core/src/internal_helper.ts
--- /dev/null
+++ b/packages/core/src/internal_helper.ts
@@ -0,0 +1,2 @@
+export const secret = 1;
diff --git a/packages/core/src/index.ts b/packages/core/src/index.ts
--- a/packages/core/src/index.ts
+++ b/packages/core/src/index.ts
@@ -1,1 +1,2 @@
+export { secret } from './internal_helper';
diff --git a/packages/core/src/index.test.ts b/packages/core/src/index.test.ts
--- a/packages/core/src/index.test.ts
+++ b/packages/core/src/index.test.ts
@@ -1,1 +1,2 @@
+test('ok', () => {});
"""
    added = extract_patch_added_files(patch)
    assert "/app/packages/core/src/internal_helper.ts" in added
    assert "/app/packages/core/src/internal_helper" in added
    assert extract_patch_touched_source_files(patch) == [
        "packages/core/src/internal_helper.ts",
        "packages/core/src/index.ts",
    ]
    assert extract_patch_touched_packages(patch) == ["packages/core"]

    assert has_patch_private_imports(
        "import { secret } from './internal_helper';",
        file_path="/app/packages/core/src/probe.test.ts",
        patch_added_files=added,
        issue_text="Expose secret from main entry.",
    )
    assert not has_patch_private_imports(
        "import { secret } from './index';",
        file_path="/app/packages/core/src/probe.test.ts",
        patch_added_files=added,
        issue_text="Expose secret from main entry.",
    )

    py_added = {"/app/src/pkg/_new_internal.py", "/app/src/pkg/_new_internal"}
    assert has_patch_private_imports(
        "from pkg._new_internal import helper\n",
        file_path="/app/tests/test_probe.py",
        patch_added_files=py_added,
        issue_text="Add feature to pkg.",
    )
    assert not has_patch_private_imports(
        "from pkg.public import api\n",
        file_path="/app/tests/test_probe.py",
        patch_added_files=py_added,
        issue_text="Add feature to pkg.",
    )
    assert has_missing_build_error("Error [ERR_MODULE_NOT_FOUND]: Cannot find module '/app/packages/a/dist/index.js'")


def test_wrap_stage3_atomic_test_and_real_python_execution(tmp_path: Path):
    assert detect_slot_runner("/app/tests/test_a.py", "pytest tests/test_a.py") == "pytest"
    assert detect_slot_runner("/app/tests/test_a.py", "python -m unittest") == "unittest"
    assert detect_slot_runner("/app/a.test.ts", "npx vitest run a.test.ts") == "vitest"
    assert detect_slot_runner("/app/a.test.js", "npx jest a.test.js") == "jest"

    bad = wrap_stage3_atomic_test(
        {"imports": "", "body": "assert 1 == 1\nreturn {'ok': True}"},
        slot_dest="/app/tests/test_x.py",
        slot_cmd="pytest",
    )
    assert bad["ok"] is False and bad["reason"] == "contains_native_assert"

    wr = wrap_stage3_atomic_test(
        {
            "imports": "from asyncio import sleep",
            "body": "await sleep(0)\nreturn {'vals': {3, 1, 2}, 'raw': b'hi'}",
        },
        slot_dest="/app/tests/test_async.py",
        slot_cmd="pytest",
    )
    assert wr["ok"] is True
    tf = tmp_path / "test_async.py"
    tf.write_text(wr["code"])
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-s", str(tf)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    obs = parse_graft_observations(proc.stdout)
    ev, align_st, idx = select_single_event(obs["graft"])
    assert align_st == "ok" and idx == 0
    assert ev["outcome"] == "returned"
    assert ev["value"] == {"vals": [1, 2, 3], "raw": {"__ew_bytes": [104, 105]}}

    wr_vt = wrap_stage3_atomic_test(
        {
            "imports": "import {\n  it,\n  vi,\n} from 'vitest';",
            "body": "return {'ok': typeof vi === 'object'}",
        },
        slot_dest="/app/a.test.ts",
        slot_cmd="npx vitest run a.test.ts",
    )
    assert wr_vt["ok"] is True
    assert "import { it as __ewIt } from 'vitest';" in wr_vt["code"]
    assert "__ewIt('eviweave stage3'" in wr_vt["code"]


def test_wrap_probe_honors_spec_named_module_and_rejects_ambiguous_basename():
    spec = {
        "imports": "import Default, { render } from './render-engine.js';",
        "body": "return { text: render(Default) };",
    }
    slot = {"slot_dest": "/app/src/probe.test.ts", "slot_cmd": "vitest run src/probe.test.ts"}
    added = {"/app/src/render-engine.ts", "/app/src/render-engine"}
    assert wrap_stage3_atomic_test(
        spec, **slot, patch_added_files=added, issue_text="Export render from render-engine.js."
    )["ok"]
    assert wrap_stage3_atomic_test(
        spec, **slot, patch_added_files=added, issue_text="Document render-engine.js.map."
    )["reason"] == "patch_private_import"

    duplicates = added | {"/app/compat/render-engine.ts", "/app/compat/render-engine"}
    assert wrap_stage3_atomic_test(
        spec, **slot, patch_added_files=duplicates, issue_text="Export render from `render-engine.js`."
    )["reason"] == "patch_private_import"
    assert wrap_stage3_atomic_test(
        spec, **slot, patch_added_files=duplicates, issue_text="Export render from `src/render-engine.ts`."
    )["ok"]


def test_js_helper_undefined_serialization_and_origin_in_test(tmp_path: Path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    script = tmp_path / "probe.mjs"
    script.write_text(
        _EW_HELPER_JS
        + "\n"
        + "__ewWrapExpr('graft', () => ({ a: 1, b: undefined, arr: [1, undefined, 3] }));\n"
        + "__ewWrapExpr('top_undef', () => undefined);\n"
    )
    proc = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    obs = parse_graft_observations(proc.stdout)
    assert obs["graft"]["events"][0]["value"] == {"a": 1, "arr": [1, {"__ew_undefined": True}, 3]}
    assert obs["top_undef"]["events"][0]["value"] == {"__ew_undefined": True}


def test_is_stage3_setup_error_respects_origin_and_allows_sut_syntax_error():
    assert not is_stage3_setup_error({"outcome": "threw", "error": "SyntaxError: Unexpected token using", "origin_in_test": False})
    assert not is_stage3_setup_error({"outcome": "returned", "value": {"error": "SyntaxError: invalid grammar"}})

    assert is_stage3_setup_error({"outcome": "threw", "error": "SyntaxError: bad probe", "origin_in_test": True})
    assert is_stage3_setup_error({"outcome": "threw", "error": "TypeError: foo is not a function", "origin_in_test": False})
    assert is_stage3_setup_error({"outcome": "threw", "error": "ImportError: cannot import name 'x'", "origin_in_test": False})
    assert is_stage3_setup_error({"outcome": "returned", "value": {"ok": False, "result": None, "stdout": ""}})


def test_contracts_typed_equality_multi_needle_diagnostics_and_single_event_selection():
    assert typed_equal(True, True) and not typed_equal(True, 1) and not typed_equal(False, 0)
    ok, _ = validate_contract(
        {"op": "contains", "path": ["headers"], "value": "x-test", "issue_quote": "must include x-test header"},
        "The response must include x-test header on retry.",
    )
    assert ok

    ok_bad, reason = validate_contract(
        {"op": "equals", "path": [True], "value": 1, "issue_quote": "must include x-test header"},
        "The response must include x-test header on retry.",
    )
    assert not ok_bad and reason == "invalid_path"

    ev = {"outcome": "returned", "value": {"headers": {"x-test": "1"}, "items": [1, 2], "msg": "hello world"}}
    assert evaluate_contract({"op": "contains", "path": ["headers"], "value": "x-test"}, ev)["status"] == "pass"
    assert evaluate_contract({"op": "contains", "path": ["headers"], "value": "missing"}, ev)["status"] == "fail"
    assert evaluate_contract({"op": "not_contains", "path": ["headers"], "value": "missing"}, ev)["status"] == "pass"
    assert evaluate_contract({"op": "contains", "path": ["items"], "value": True}, ev)["status"] == "fail"
    assert evaluate_contract({"op": "json_contains", "path": ["msg"], "value": "world"}, ev)["status"] == "pass"

    # Multi-needle json_contains / json_not_contains failure diagnostics
    fail_inc = evaluate_contract({"op": "json_contains", "path": ["msg"], "value": ["hello", "absent_a", "absent_b"]}, ev)
    assert fail_inc["status"] == "fail"
    assert 'missing=["absent_a", "absent_b"]' in fail_inc["reason"]

    fail_exc = evaluate_contract({"op": "json_not_contains", "path": ["msg"], "value": ["world", "nope"]}, ev)
    assert fail_exc["status"] == "fail"
    assert 'matched=["world"]' in fail_exc["reason"]

    # Straight-line sequential log annotation vs branched code
    ann, n = annotate_sequential_logs("console.log(1)\nconsole.log(2)", is_python=False)
    assert n == 2 and "[log #0]" in ann and "[log #1]" in ann
    ann2, n2 = annotate_sequential_logs("if (x) { console.log(1); }", is_python=False)
    assert n2 == 0 and "[log #0]" not in ann2

    # Single-event selection rejects multi-event ambiguity unless fixed_index is given
    multi = {"events": [{"outcome": "returned", "value": 1}, {"outcome": "returned", "value": 2}], "obs_errors": []}
    ev_none, st_amb, idx_none = select_single_event(multi)
    assert ev_none is None and st_amb == "ambiguous_event_count_2" and idx_none is None
    ev_one, st_fix, idx_fix = select_single_event(multi, fixed_index=1)
    assert ev_one == {"outcome": "returned", "value": 2} and st_fix == "ok_fixed_idx_1" and idx_fix == 1


def test_resolve_inplace_slot_for_p0_base_regression():
    base_slot = {
        "workdir": "/app/test/config",
        "command": "npx --no-install vitest run test/duration-shard.test.ts",
        "files": [{"destination": "/app/test/config/test/duration-shard.test.ts"}],
    }
    res = resolve_inplace_slot("/app/test/core/test/sequencers.test.ts", base_slot)
    assert res is not None
    assert res["workdir"] == "/app/test/core"
    assert res["command"] == "npx --no-install vitest run test/sequencers.test.ts"
    assert res["files"] == [{"destination": "/app/test/core/test/sequencers.test.ts"}]

    # Synthetic pytest node ID (`::test_eviweave_oracle_pilot`) MUST be stripped!
    py_slot = {
        "workdir": "/app",
        "command": "python -m pytest -q tests/test_eviweave_oracle_pilot.py::test_eviweave_oracle_pilot",
        "files": [{"destination": "/app/tests/test_eviweave_oracle_pilot.py"}],
    }
    py_res = resolve_inplace_slot("/app/tests/test_multipart.py", py_slot)
    assert py_res is not None
    assert py_res["workdir"] == "/app"
    assert py_res["command"] == "python -m pytest -q tests/test_multipart.py"
    assert py_res["files"] == [{"destination": "/app/tests/test_multipart.py"}]

    # Non-test paths or unrewritable commands return None (ineligible for P0)
    assert resolve_inplace_slot("/app/src/core.py", py_slot) is None
    assert resolve_inplace_slot("/app/tests/test_a.py", {**py_slot, "command": "pytest -k foo"}) is None


def test_base_anchor_cache_binds_checkpoint_slot_and_code_identity(tmp_path: Path):
    slot = {
        "checkpoint": {"image_id": "img1", "head": "abc123"},
        "command": "pytest tests/t.py",
        "workdir": "/app",
        "files": [{"destination": "/app/tests/t.py"}],
        "build_commands": [],
        "env": {},
    }
    k1 = compute_base_anchor_key(slot, "code_v1")
    k2 = compute_base_anchor_key(slot, "code_v2")
    assert k1 != k2

    (tmp_path / "base_anchor.json").write_text(
        f'{{"anchor_key": "{k1}", "clean": true, "base_ev": {{"outcome": "returned", "value": 1}}}}'
    )
    hit1, ev1, clean1 = load_cached_base_anchor(tmp_path, expected_key=k1)
    assert hit1 is True and clean1 is True and ev1 == {"outcome": "returned", "value": 1}

    # Same directory / candidate ID with different wrapped code MUST NOT hit cache
    hit2, ev2, _ = load_cached_base_anchor(tmp_path, expected_key=k2)
    assert hit2 is False and ev2 is None


def test_phase1_review_cohort_bf_block_pct_and_p0_validity_and_separation():
    # Pure cohort bf_block_pct must NOT conflate `mixed -> both_fail` with `raw both_fail` denominator,
    # and P0 bypass rows are excluded from LLM `reviewed_alarms` while counted in overall detections.
    review_rows = [
        {"case": "S085", "operator": "base_regression", "raw_oracle_criterion": None, "final_criterion": "revealed_gap", "base_anchor_used": False, "tool_calls": 0, "tokens_prompt": 0, "tokens_cached": 0, "tokens_completion": 0},
        {"case": "S1", "operator": "stage3_atomic_test", "raw_oracle_criterion": "both_fail", "final_criterion": "withheld", "base_anchor_used": True, "tool_calls": 1, "tokens_prompt": 100, "tokens_cached": 50, "tokens_completion": 20},
        {"case": "S2", "operator": "stage3_atomic_test", "raw_oracle_criterion": "both_fail", "final_criterion": "both_fail", "base_anchor_used": True, "tool_calls": 1, "tokens_prompt": 100, "tokens_cached": 50, "tokens_completion": 20},
        {"case": "S3", "operator": "stage3_atomic_test", "raw_oracle_criterion": "revealed_gap_with_mixed_bf", "final_criterion": "both_fail", "base_anchor_used": True, "tool_calls": 1, "tokens_prompt": 100, "tokens_cached": 50, "tokens_completion": 20},
    ]
    for row in review_rows[1:]:
        row["confirmed_contracts"] = [] if row["final_criterion"] == "withheld" else [{"criterion": "both_fail"}]
    rev_sum = summarize_review_rows(review_rows, target="delivered")
    assert rev_sum["reviewed_alarms"] == 3  # excludes P0 bypass!
    assert rev_sum["p0_base_regression_cases"] == ["S085"]
    assert rev_sum["revealed_gap_cases"] == ["S085"]
    assert rev_sum["llm_revealed_gap_atoms"] == 0
    assert rev_sum["raw_both_fail_atoms"] == 2
    assert rev_sum["kept_bf_from_raw_bf_atoms"] == 1
    assert rev_sum["mixed_to_both_fail_atoms"] == 1
    assert rev_sum["both_fail_atoms"] == 2
    assert rev_sum["bf_block_pct"] == 50.0

    # Oracle summary also separates P0 bypass from LLM-evaluated atoms
    ora_rows = [
        {"case": "S085", "operator": "base_regression", "criterion": "revealed_gap", "tool_calls": 0, "tokens_prompt": 0, "tokens_cached": 0, "tokens_completion": 0},
        {"case": "S1", "operator": "stage3_atomic_test", "criterion": "both_pass", "tool_calls": 1, "tokens_prompt": 100, "tokens_cached": 20, "tokens_completion": 10},
    ]
    ora_rows[1].update(reference_alarm=False, contract_grades=[{"criterion": "both_pass"}])
    ora_sum = summarize_oracle_rows(ora_rows)
    assert ora_sum["atoms"] == 1
    assert ora_sum["p0_base_regression_cases"] == ["S085"]
    assert ora_sum["revealed_gap_cases_any"] == ["S085"]
    assert ora_sum["llm_revealed_gap_cases_any"] == []

    # P0 reference grading reserves `both_fail` strictly for valid executed test failures (not collection/usage errors!)
    def _g(res, cmd="python -m pytest tests/a.py"):
        return grade_p0_reference_result(
            res,
            command=cmd,
        )

    assert _g({"status": "timeout", "native_ok": False, "returncode": -1, "output_tail": ""}) == (False, False, "ungraded", "timeout")
    assert _g({"status": "build_failed", "native_ok": False, "returncode": 1, "output_tail": ""}) == (False, False, "ungraded", "build_failed")
    assert _g({"status": "container_error", "native_ok": False, "returncode": None, "output_tail": ""}) == (False, False, "ungraded", "container_error")
    # Pytest exit 4 (unresolved selector) & exit 2 (collection error) -> ungraded, NOT both_fail!
    assert _g({"status": "completed", "native_ok": False, "returncode": 4, "output_tail": "ERROR: not found\nno tests ran"}) == (False, False, "ungraded", "completed:rc_4")
    assert _g({"status": "completed", "native_ok": False, "returncode": 2, "output_tail": "ERROR collecting tests/a.py"}) == (False, False, "ungraded", "completed:rc_2")
    assert _g({"status": "completed", "native_ok": False, "returncode": 1, "output_tail": "No test files found"}, cmd="npx vitest run a.test.ts") == (False, False, "ungraded", "completed:rc_1")
    # Real pytest rc=1 failure & passing test
    assert _g({"status": "completed", "native_ok": False, "returncode": 1, "output_tail": "FAILED tests/a.py::test_case - AssertionError\n1 failed"}) == (True, False, "both_fail", "completed")
    assert _g({"status": "completed", "native_ok": True, "returncode": 0, "output_tail": "1 passed"}) == (True, True, "revealed_gap", "completed")

    # Pipeline summary separates P0 from LLM stage metrics while counting both in overall revealed_gap_cases
    pipe_rows = [
        {"case": "S085", "operator": "base_regression", "ref_valid": True, "obs_diff_deliv_vs_ref": True, "oracle_criterion": None, "delivered_alarm": True, "final_criterion": "revealed_gap", "oracle_tokens_total": 0, "review_tokens_total": 0},
        {"case": "S015", "operator": "stage3_atomic_test", "ref_valid": True, "obs_diff_deliv_vs_ref": True, "oracle_criterion": "revealed_gap", "delivered_alarm": True, "final_criterion": "revealed_gap", "oracle_tokens_total": 500, "review_tokens_total": 300},
    ]
    pipe_rows[1].update(delivered_valid=True, reference_alarm=False, confirmed_contracts=[{"criterion": "revealed_gap"}], primary_criterion="revealed_gap")
    ps = summarize_pipeline_rows(
        pipe_rows,
        {"S085": {"tokens_total": 0}, "S015": {"tokens_total": 1000}, "S019": {"tokens_total": 800}},
        case_ids=["S085", "S015", "S019"],
    )
    assert ps["cases_n"] == 3
    assert ps["revealed_gap_cases"] == ["S015", "S085"]
    assert ps["p0_base_regression_cases"] == ["S085"]
    assert ps["llm_admitted"] == 1
    assert ps["llm_oracle_differential_cases"] == ["S015"]
    assert ps["llm_revealed_gap_cases"] == ["S015"]
    assert ps["tokens_construct"] == 1800
