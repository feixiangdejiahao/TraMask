"""Post-freeze contract grading and stage/cohort summary accounting."""

from __future__ import annotations

from collections import Counter
from typing import Any

from eviweave.contracts import evaluate_contract
from research.v6_host_graft_20261206.p0_regression import (
    has_missing_build_error,
    is_valid_native_test_failure,
    is_valid_native_test_pass,
)


def strip_epoch_ms(obj: Any) -> Any:
    """Replace millisecond Unix timestamps with a stable placeholder for equality comparison."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int) and 1_600_000_000_000 <= obj <= 2_100_000_000_000:
        return "<EPOCH_MS>"
    if isinstance(obj, list):
        return [strip_epoch_ms(x) for x in obj]
    if isinstance(obj, dict):
        return {k: strip_epoch_ms(v) for k, v in obj.items()}
    return obj


# "revealed_gap" denotes the D-fail/R-pass execution proxy only.
_PAIRS = {
    ("fail", "pass"): "revealed_gap",
    ("pass", "fail"): "reference_only",
    ("fail", "fail"): "both_fail",
    ("pass", "pass"): "both_pass",
}


def evaluate_failing_contracts(contracts, event):
    """Review indices refer to this blind subset, never to the full list."""
    return [
        {"contract_index": i, "contract": ct, "check": check}
        for i, ct in enumerate(contracts)
        if (check := evaluate_contract(ct, event))["status"] == "fail"
    ]


def _alarm_criterion(items):
    labels = {item["criterion"] for item in items}
    if "revealed_gap" in labels and "both_fail" in labels:
        return "revealed_gap_with_mixed_bf"
    if "reference_only" in labels and "both_fail" in labels:
        return "reference_only_with_mixed_bf"
    for label in ("revealed_gap", "reference_only", "both_fail"):
        if label in labels:
            return label
    return "ungraded"


def grade_oracle_contracts(*, contracts, delivered_ev, reference_ev, ref_valid, verdict="predict"):
    """Grade both sides of every predicate, including R-only failures on mixed probes."""
    pairs = []
    failing = {"delivered": [], "reference": []}
    for i, ct in enumerate(contracts):
        d = evaluate_contract(ct, delivered_ev)
        r = (evaluate_contract(ct, reference_ev) if ref_valid else
             {"status": "ungraded", "reason": "invalid_reference_execution"})
        pair = {"contract_index": i, "contract": ct, "delivered": d, "reference": r,
                "criterion": _PAIRS.get((d["status"], r["status"]), "ungraded")}
        pairs.append(pair)
        for side, items in failing.items():
            if pair[side]["status"] == "fail":
                items.append({"contract_index": i, "contract": ct, "check": pair[side]})
    if not pairs:
        criterion = verdict if verdict != "predict" else "ungraded"
    elif failing["delivered"] or failing["reference"]:
        alarms = failing["delivered"] or failing["reference"]
        criterion = _alarm_criterion(pairs[item["contract_index"]] for item in alarms)
    else:
        criterion = "both_pass" if all(p["criterion"] == "both_pass" for p in pairs) else "ungraded"
    return {
        "contract_grades": pairs,
        "delivered_alarm": bool(failing["delivered"]),
        "reference_alarm": bool(failing["reference"]),
        "criterion": criterion,
        "failing_delivered": failing["delivered"],
        "failing_reference": failing["reference"],
    }


def grade_confirmed_contract(contract, reference_ev, ref_valid):
    """Single D failure, for the original primary-only audit."""
    if not ref_valid:
        return "ungraded"
    return _PAIRS.get(("fail", evaluate_contract(contract, reference_ev)["status"]), "ungraded")


def grade_review(grade, review, *, target="delivered", reviewed_indices=None):
    """Map each audit to the actual predicate displayed at the time of review."""
    failures = grade["failing_" + target]
    if reviewed_indices is None:
        reviewed_indices = [f["contract_index"] for f in failures]
    confirmed = []
    excluded = []
    primary = None
    if review is None:
        decision, reason = None, ""
        final = "not_reviewed" if failures else "no_alarm"
        if grade["criterion"] in ("error", "protocol_error", "construct_only", "abstain", "ungraded") and not failures:
            final = grade["criterion"]
    else:
        decision, reason = review["decision"], review["reason"]
        if decision == "confirm_alarm":
            for i in review["confirmed_indices"]:
                p = grade["contract_grades"][reviewed_indices[i]]
                item = {**p, "review_index": i, "primary": i == review["confirmed_index"]}
                if p[target]["status"] != "fail":
                    excluded.append(item)
                    continue
                if item["primary"]:
                    primary = p["criterion"]
                confirmed.append(item)
            final = _alarm_criterion(confirmed) if confirmed else "ungraded"
        else:
            final = {"withhold": "withheld" if failures else "ungraded", "protocol_error": "protocol_error", "error": "error"}[decision]
    if decision in ("confirm_alarm", "withhold") and final == "ungraded" and not confirmed:
        decision = "ungraded"
    return {
        "review_decision": decision, "review_reason": reason,
        "reviewed_indices": reviewed_indices if review is not None else [],
        "confirmed_indices": [c["review_index"] for c in confirmed],
        "confirmed_index": next((c["review_index"] for c in confirmed if c["primary"]), -1),
        "confirmed_contracts": confirmed, "excluded_confirmations": excluded,
        "primary_criterion": primary, "final_criterion": final,
    }


def grade_p0_reference_result(
    r_res: dict[str, Any] | None,
    *,
    command: str = "",
) -> tuple[bool, bool, str, str]:
    """Grade post-freeze `reference` execution of a P0 `base_regression` test.

    Returns `(ref_valid, ref_pass, final_criterion, ref_status)`.
    Infrastructure, build, collection, and selector errors remain `ungraded` (`ref_valid=False`)
    rather than being misclassified as `both_fail`.
    """
    if r_res is None:
        return False, False, "ungraded", "ineligible_slot"
    status = str(r_res.get("status") or "")
    tail = str(r_res.get("output_tail") or "")
    if has_missing_build_error(tail):
        return False, False, "ungraded", "missing_build"
    if status != "completed":
        return False, False, "ungraded", status
    if is_valid_native_test_pass(r_res, command=command):
        return True, True, "revealed_gap", status
    if is_valid_native_test_failure(r_res, command=command):
        return True, False, "both_fail", status
    return False, False, "ungraded", f"{status}:rc_{r_res.get('returncode')}"


def _tokens(rows):
    prompt = sum(r["tokens_prompt"] for r in rows)
    cached = sum(r["tokens_cached"] for r in rows)
    completion = sum(r["tokens_completion"] for r in rows)
    return {
        "tokens_prompt": prompt, "tokens_cached": cached, "tokens_completion": completion,
        "tokens_total": prompt + completion,
        "cache_hit_pct": round(100 * cached / prompt, 1) if prompt else None,
        "tool_calls": sum(r["tool_calls"] for r in rows),
    }


def _cases(rows, key, labels):
    return sorted({r["case"] for r in rows if r[key] in labels})


_DIFF = {"revealed_gap", "revealed_gap_with_mixed_bf"}
_SHARED = {"both_fail", "revealed_gap_with_mixed_bf", "reference_only_with_mixed_bf"}


def _cohorts(rows, key):
    p0 = [r for r in rows if r["operator"] == "base_regression"]
    llm = [r for r in rows if r["operator"] != "base_regression"]
    return llm, {
        "p0_base_regression_cases": _cases(p0, key, _DIFF),
        "p0_base_regression_atoms": len(p0),
        "p0_counts": dict(Counter(r[key] for r in p0)),
        "counts": dict(Counter(r[key] for r in llm)),
    }


def summarize_oracle_rows(sub):
    llm, stats = _cohorts(sub, "criterion")
    return {
        **stats, **_tokens(llm), "atoms": len(llm),
        "revealed_gap_cases_any": _cases(sub, "criterion", _DIFF),
        "llm_revealed_gap_cases_any": _cases(llm, "criterion", _DIFF),
        "both_fail_cases_any": _cases(llm, "criterion", _SHARED),
        "reference_alarm_cases": sorted({r["case"] for r in llm if r["reference_alarm"]}),
        "predicate_counts": dict(Counter(p["criterion"] for r in llm for p in r["contract_grades"])),
    }


def summarize_review_rows(sub, *, target="delivered"):
    llm, stats = _cohorts(sub, "final_criterion")
    raw_bf = [r for r in llm if r["raw_oracle_criterion"] == "both_fail"]
    kept_bf = sum(r["final_criterion"] in _SHARED for r in raw_bf)
    withheld = sum(r["final_criterion"] == "withheld" for r in raw_bf)
    return {
        **stats, **_tokens(llm), "target": target, "reviewed_alarms": len(llm),
        "confirmed_cases": sorted({r["case"] for r in llm if r["confirmed_contracts"]}),
        "confirmed_atoms": sum(bool(r["confirmed_contracts"]) for r in llm),
        "confirmed_predicates": sum(len(r["confirmed_contracts"]) for r in llm),
        "revealed_gap_cases": _cases(sub, "final_criterion", _DIFF),
        "llm_revealed_gap_atoms": sum(r["final_criterion"] in _DIFF for r in llm),
        "both_fail_atoms": sum(r["final_criterion"] in _SHARED for r in llm),
        "raw_both_fail_atoms": len(raw_bf),
        "kept_bf_from_raw_bf_atoms": kept_bf,
        "mixed_to_both_fail_atoms": sum(
            r["raw_oracle_criterion"] == "revealed_gap_with_mixed_bf" and r["final_criterion"] == "both_fail"
            for r in llm
        ),
        "bf_block_pct": round(100 * withheld / len(raw_bf), 1) if raw_bf and target == "delivered" else None,
        "base_anchor_clean": sum(r["base_anchor_used"] for r in llm),
    }


def summarize_pipeline_rows(sub_rows, construct_stats_by_case, *, case_ids=None):
    ids = sorted(set(case_ids) if case_ids is not None else {r["case"] for r in sub_rows})
    llm, stats = _cohorts(sub_rows, "final_criterion")
    failed = [sid for sid in ids if "error" in construct_stats_by_case[sid]]
    incomplete = [sid for sid in ids if "protocol_error" in construct_stats_by_case[sid]]
    construct = sum(construct_stats_by_case[sid]["tokens_total"] for sid in ids)
    oracle = sum(r["oracle_tokens_total"] for r in llm)
    review = sum(r["review_tokens_total"] for r in llm)
    return {
        **stats, "cases_n": len(ids),
        "revealed_gap_cases": _cases(sub_rows, "final_criterion", _DIFF),
        "revealed_gap_atoms": sum(r["final_criterion"] in _DIFF for r in sub_rows),
        "both_fail_cases": _cases(sub_rows, "final_criterion", _SHARED),
        "both_fail_atoms": sum(r["final_criterion"] in _SHARED for r in sub_rows),
        "llm_admitted": len(llm),
        "llm_delivered_valid": sum(r["delivered_valid"] for r in llm),
        "llm_ref_valid": sum(r["ref_valid"] for r in llm),
        "llm_observation_diff_cases": sorted({r["case"] for r in llm if r["obs_diff_deliv_vs_ref"]}),
        "llm_oracle_differential_cases": _cases(llm, "oracle_criterion", _DIFF),
        "llm_delivered_alarms": sum(r["delivered_alarm"] for r in llm),
        "llm_reference_alarms": sum(r["reference_alarm"] for r in llm),
        "llm_revealed_gap_cases": _cases(llm, "final_criterion", _DIFF),
        "llm_confirmed_predicates": sum(len(r["confirmed_contracts"]) for r in llm),
        "llm_primary_differential_cases": _cases(llm, "primary_criterion", _DIFF),
        "construct_error_cases": failed,
        "construct_protocol_error_cases": incomplete,
        "errors": len(failed) + sum(r["final_criterion"] == "error" for r in llm),
        "protocol_errors": len(incomplete) + sum(r["final_criterion"] == "protocol_error" for r in llm),
        "tokens_construct": construct, "tokens_oracle": oracle, "tokens_review": review,
        "tokens_total": construct + oracle + review,
    }
