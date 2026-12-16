"""Research invariants for blind review, frozen evidence and human attribution."""
import json

import pytest

from research.v6_host_graft_20261206.adjudicate import (
    apply_judgments,
    evidence_rows,
    summarize,
)
from research.v6_host_graft_20261206.case_inputs import (
    collect_frozen_candidates,
    frozen_identity,
)
from research.v6_host_graft_20261206.evaluation import (
    evaluate_failing_contracts,
    grade_oracle_contracts,
    grade_review,
    summarize_pipeline_rows,
)
from research.v6_host_graft_20261206.exp_runtime import recorded_usage
from research.v6_host_graft_20261206.rescore_v121 import reviewed_indices
from research.v6_host_graft_20261206.run_slim_review_replay import bind_oracle_rows


def _ct(key):
    return {"op": "equals", "path": [key], "value": 1, "issue_quote": "returns one"}


def _event(**values):
    return {"outcome": "returned", "value": values}


def _confirm(*indices):
    return {"decision": "confirm_alarm", "reason": "evidence", "confirmed_indices": list(indices),
            "confirmed_index": indices[0]}


def test_independent_failures_on_both_sides_and_secondary_only_match():
    d = _event(a=0, b=1, c=0)
    r = _event(a=0, b=0, c=1)
    contracts = [_ct(k) for k in "abc"]
    grade = grade_oracle_contracts(contracts=contracts, delivered_ev=d, reference_ev=r, ref_valid=True)
    assert grade["failing_delivered"] == evaluate_failing_contracts(contracts, d)
    assert [item["contract_index"] for item in grade["failing_reference"]] == [0, 1]
    assert [p["criterion"] for p in grade["contract_grades"]] == ["both_fail", "reference_only", "revealed_gap"]
    reviewed = grade_review(grade, _confirm(0, 1))
    assert reviewed["primary_criterion"] == "both_fail"
    assert reviewed["final_criterion"] == "revealed_gap_with_mixed_bf"
    ref = grade_review(grade, _confirm(1), target="reference")
    assert ref["final_criterion"] == "reference_only"
    assert ref["confirmed_contracts"][0]["contract_index"] == 1


def test_archived_review_never_moves_a_confirmed_index_to_a_new_failure():
    contracts = [_ct(k) for k in "abc"]
    prompt = """=== FAILING FROZEN CONTRACTS (0..1) ===
[0] op=equals path=["a"] expected=1 | quote="returns one" | eval_reason=exception
    multiline stack
[1] op=equals path=["c"] expected=1 | quote="returns one" | eval_reason=op=equals"""
    indices = reviewed_indices(prompt, contracts)
    assert indices == [0, 2]
    grade = grade_oracle_contracts(contracts=contracts, delivered_ev=_event(b=0, c=0),
                                   reference_ev=_event(a=1, b=1, c=1), ref_valid=True)
    review = grade_review(grade, _confirm(0), reviewed_indices=indices)
    assert review["final_criterion"] == "ungraded" and not review["confirmed_contracts"]
    assert review["excluded_confirmations"][0]["contract_index"] == 0
    with pytest.raises(ValueError, match="Unaligned"):
        reviewed_indices(prompt, [contracts[0], contracts[2], contracts[2]])


def test_invalid_reference_is_neither_pass_nor_counterevidence():
    grade = grade_oracle_contracts(contracts=[_ct("a")], delivered_ev=_event(a=0),
                                   reference_ev=_event(a=0), ref_valid=False)
    assert grade["delivered_alarm"] and not grade["reference_alarm"]
    assert grade_review(grade, _confirm(0))["final_criterion"] == "ungraded"
    assert grade_review(grade, {"decision": "protocol_error", "reason": "truncated"})["final_criterion"] == "protocol_error"


def test_p0_bypass_preserves_invalid_reference_and_replay_rejects_same_id_different_test():
    p0 = {"case": "P", "candidate_id": "P0", "is_stage3": False, "ref_valid": False, "final_criterion": "ungraded"}
    assert bind_oracle_rows([p0], [p0], "delivered") == ([], [p0])
    source = {"case": "S", "candidate_id": "same", "is_stage3": True, "test_code": "return 1"}
    job = {**source, "frozen_id": frozen_identity(source)}
    other = {**source, "test_code": "return 0"}
    with pytest.raises(ValueError, match="matching frozen"):
        bind_oracle_rows([job], [{**other, "frozen_id": frozen_identity(other)}], "delivered")


def test_empty_construct_failure_keeps_recorded_cost(tmp_path):
    (tmp_path / "turn_01_response.json").write_text(json.dumps({"usage": {"prompt_tokens": 7, "completion_tokens": 2}}))
    stats = {"S": {**recorded_usage(tmp_path), "error": "failed second turn"}}
    summary = summarize_pipeline_rows([], stats, case_ids=["S"])
    assert summary["tokens_total"] == 9 and summary["errors"] == 1
    assert summary["construct_error_cases"] == ["S"] and summary["cases_n"] == 1


def test_only_annotated_identity_counts_as_benchmark_hit_and_roots_are_deduplicated():
    d, r = _event(a=0, b=0, c=0), _event(a=1, b=1, c=1)
    grade = grade_oracle_contracts(contracts=[_ct(k) for k in "abc"], delivered_ev=d, reference_ev=r, ref_valid=True)
    row = {"case": "S", "candidate_id": "test", "probe_sha256": "v1", "is_stage3": True,
           "delivered_graft_ev": d, "reference_graft_ev": r, **grade, **grade_review(grade, _confirm(0, 1, 2))}
    evidence = evidence_rows([row], [])
    assert not summarize(evidence)["benchmark_defect"]["review"]["cases"]
    labels = [{**item, "judgment": "benchmark_defect", "defect_id": "same", "evidence": "confirmed by control"}
              for item in evidence if item["index"] in ("1", "2")]
    apply_judgments(evidence, labels)
    counts = summarize(evidence)
    assert counts["benchmark_defect"]["review"] == {"cases": ["S"], "defects": 1}
    assert counts["benchmark_defect"]["primary"]["cases"] == []
    assert counts["D_confirmed"]["unassessed"] == 1
    with pytest.raises(ValueError, match="Unknown or duplicate"):
        apply_judgments(evidence_rows([{**row, "probe_sha256": "v2"}], []), labels)


def test_portfolio_binds_to_the_selected_attempt_and_its_native_event(tmp_path):
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    cid = "S-S3_test"
    write(tmp_path / "frozen_portfolio.json", {"cases": ["S"], "per_case": {
        "S": {"admitted_ids": [cid], "base_safe_files": []},
    }})
    root = tmp_path / "cases/S/agentic_construct"
    spec = {"exec_dir": "01_" + cid, "test_code": "return 1", "tested_interaction": "test"}
    write(root / "discovered_context.json", {"admitted_specs": {cid: spec}})
    delivered = root / "exec" / spec["exec_dir"]
    reference = tmp_path / "post_freeze_reference/S" / cid
    later = root / "exec" / ("02_" + cid)
    later.mkdir(parents=True)
    (later / "probe_run.txt").write_text("different test")
    row = {"case": "S", "candidate_id": cid, "suite": "suite", "operator": "stage3_atomic_test",
           "is_stage3": True, "ref_valid": True, "obs_diff_deliv_vs_ref": True}
    for side, path, value in (("delivered", delivered, 0), ("reference", reference, 1)):
        path.mkdir(parents=True)
        (path / "probe_run.txt").write_text("same wrapped code")
        row[side + "_graft_ev"] = _event(a=value)
        payload = {"arm": "graft", "kind": "value", "payload": _event(a=value)}
        output = path / "stdout"
        output.write_text("EVIWEAVE_GRAFT_OBS " + json.dumps(payload))
        write(path / f"native_{side}/result.json", {"status": "completed", "sources": {"before": {}},
                                                   "execution": {"output": str(output), "returncode": 0}})
    write(tmp_path / "graded_rows.json", [row])
    _, jobs = collect_frozen_candidates(tmp_path)
    assert jobs[0]["exec_dir"] == "01_" + cid
    assert jobs[0]["construct_rank"] == 1
    write(tmp_path / "graded_rows.json", [{**row, "delivered_graft_ev": _event(a=False)}])
    with pytest.raises(ValueError, match="event does not belong"):
        collect_frozen_candidates(tmp_path)
    (reference / "probe_run.txt").write_text("different test")
    with pytest.raises(ValueError, match="0 matching"):
        collect_frozen_candidates(tmp_path)
