"""Regrade the frozen v12.1 run from native receipts and original model replies.

No test execution, model call or target patch edit. The v12.1 prompt format is
decoded here only. New runs store the predicate indices at scoring time.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.oracle import parse_oracle_verdict
from eviweave.review import parse_review_response
from research.v6_host_graft_20261206.case_inputs import collect_frozen_candidates
from research.v6_host_graft_20261206.evaluation import (
    grade_oracle_contracts,
    grade_p0_reference_result,
    grade_review,
    summarize_pipeline_rows,
)
from research.v6_host_graft_20261206.exp_runtime import read_slot_result
from research.v6_host_graft_20261206.p0_regression import (
    is_valid_native_test_failure,
    is_valid_native_test_pass,
)


def reviewed_indices(prompt, contracts):
    """Match the literal predicate displayed at each v12.1 review index."""
    block = prompt.rsplit("=== FAILING FROZEN CONTRACTS (0..", 1)[1]
    last, body = block.split(") ===\n", 1)
    lines = re.findall(r"^\[\d+\] op=.*", body, re.MULTILINE)
    if len(lines) != int(last) + 1:
        raise ValueError("Incomplete archived review prompt")
    rendered = [
        f"op={ct['op']} path={json.dumps(ct['path'])} "
        f"expected={json.dumps(ct.get('value'), ensure_ascii=False)[:400]} "
        f"| quote={json.dumps(ct['issue_quote'], ensure_ascii=False)[:200]}"
        for ct in contracts
    ]
    indices = []
    for i, line in enumerate(lines):
        text = line.rsplit(" | eval_reason=", 1)[0]
        matches = [j for j, ct in enumerate(rendered) if text == f"[{i}] {ct}"]
        if len(matches) != 1 or indices and matches[0] <= indices[-1]:
            raise ValueError(f"Unaligned archived contract {text}")
        indices.append(matches[0])
    return indices


def _terminal(directory, result):
    return read_json(directory / f"turn_{result['turns']:02d}_response.json")


def _prompt(directory):
    return read_json(directory / "turn_01_request.json")["messages"][1]["content"]


def _review(directory, grade, contracts, target):
    if not directory.exists():
        return grade_review(grade, None, target=target)
    old = read_json(directory / "review_result.json")
    indices = reviewed_indices(_prompt(directory), contracts)
    rev = parse_review_response(_terminal(directory, old), len(indices))
    if rev is None:
        rev = {"decision": "protocol_error", "reason": "no_terminal_review"}
    current = [f["contract_index"] for f in grade["failing_" + target]]
    return {
        **grade_review(grade, rev, reviewed_indices=indices, target=target),
        "changed_review_input": current != indices,
        "original_review_decision": old["decision"], "review_tokens_total": old["tokens_total"],
    }


def _native(path, side):
    receipt = read_json(path / f"native_{side}" / "result.json")
    return read_slot_result(receipt)


def _p0(root, job):
    sid, cid = job["case"], job["candidate_id"]
    prefix = root / "cases" / sid / "p0_base_reg" / cid.removesuffix("_base_regression")
    delivered = prefix.with_name(prefix.name + "_deliv")
    command = read_json(delivered / "native_delivered/plan.json")["command"]
    if not is_valid_native_test_failure(_native(delivered, "delivered"), command=command):
        raise ValueError(f"{cid} lacks a named submitted failure")
    base = (read_json(prefix.with_name(prefix.name + "_rebuilt_base") / "result.json")
            if job["rebuilt_base_used"] else _native(prefix.with_name(prefix.name + "_base"), "base"))
    if not is_valid_native_test_pass(base, command=command):
        raise ValueError(f"{cid} lacks a base pass")
    ref = root / "post_freeze_reference" / sid / cid
    ref_valid, passed, criterion, status = grade_p0_reference_result(
        _native(ref, "reference"), command=read_json(ref / "native_reference/plan.json")["command"],
    )
    return {**job, "ref_valid": ref_valid, "ref_status": status, "criterion": criterion,
            "final_criterion": criterion, "obs_diff_deliv_vs_ref": passed if ref_valid else None}


def regrade(root):
    portfolio, jobs = collect_frozen_candidates(root)
    rows, reference_reviews = [], []
    for job in jobs:
        if not job["is_stage3"]:
            rows.append(_p0(root, job))
            continue
        sid, cid = job["case"], job["candidate_id"]
        case = root / "cases" / sid
        odir = case / "oracle" / cid
        old = read_json(odir / "oracle_result.json")
        prompt = _prompt(odir)
        issue = prompt.split("=== ISSUE SPECIFICATION ===\n", 1)[1].split("\n\n=== BASE REPO FILE HINTS", 1)[0]
        if job["test_code"] not in prompt:
            raise ValueError(f"{cid} Oracle test differs from frozen test")
        oracle = parse_oracle_verdict(_terminal(odir, old), issue)
        if oracle is None:
            oracle = {"verdict": "protocol_error", "reason": "no_terminal_oracle", "valid_contracts": []}
        contracts = oracle["valid_contracts"]
        if contracts and not typed_equal(contracts, old["valid_contracts"]):
            raise ValueError(f"Oracle predicate order changed for {cid}")
        dv, rv = job["delivered_valid"], job["ref_valid"]
        d, r = job["delivered_graft_ev"], job["reference_graft_ev"]
        grade = grade_oracle_contracts(contracts=contracts, delivered_ev=d if dv else None,
                                       reference_ev=r, ref_valid=rv, verdict=oracle["verdict"])
        review = _review(case / "review" / cid, grade, contracts, "delivered")
        row = {k: v for k, v in job.items() if k not in ("test_code", "wrapped_code", "tested_interaction", "base_safe_files")}
        row["review_tokens_total"] = 0
        row.update(
            **grade, **review, oracle_criterion=grade["criterion"],
            oracle_verdict=oracle["verdict"], oracle_reason=oracle["reason"],
            oracle_tokens_total=old["tokens_total"],
        )
        rows.append(row)
        rdir = case / "review_reference" / cid
        if rdir.exists() or grade["reference_alarm"]:
            reference_reviews.append({"case": sid, "candidate_id": cid, "frozen_id": job["frozen_id"],
                                      "reference_alarm": grade["reference_alarm"],
                                      **_review(rdir, grade, contracts, "reference")})
    stats = {sid: entry["construct_stats"] for sid, entry in portfolio["per_case"].items()}
    summary = summarize_pipeline_rows(rows, stats, case_ids=portfolio["cases"])
    summary["construct_dir"] = str(root)
    summary["predicate_counts"] = dict(Counter(p["criterion"] for r in rows if r["is_stage3"] for p in r["contract_grades"]))
    summary["oracle_counts"] = dict(Counter(r["oracle_criterion"] for r in rows if r["is_stage3"]))
    for side, group in (("delivered", rows), ("reference", reference_reviews)):
        summary[side + "_review"] = {
            "original": dict(Counter(r["original_review_decision"] for r in group if "original_review_decision" in r)),
            "protocol_errors": [r["candidate_id"] for r in group if r["review_decision"] == "protocol_error"],
            "changed_failure_list": [r["candidate_id"] for r in group if r.get("changed_review_input")],
            "confirmed_probes": sum(bool(r.get("confirmed_contracts")) for r in group),
            "confirmed_predicates": sum(len(r.get("confirmed_contracts", [])) for r in group),
            "confirmed_cases": sorted({r["case"] for r in group if r.get("confirmed_contracts")}),
        }
    return rows, reference_reviews, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--construct-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows, references, summary = regrade(args.construct_dir)
    args.out.mkdir(parents=True)
    write_json(args.out / "graded_rows.json", rows)
    write_json(args.out / "reference_review_rows.json", references)
    write_json(args.out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
