"""Charge one complete transfer arm and optionally link its frozen probes to reviews."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import score as native
from experiments.behavioral_masking.construct_lean_20261212 import score as lean
from research.v6_host_graft_20261206.case_inputs import ROOT

LIMIT = 8_000_000
MINIMUM_HITS = 30


def planning_usage(plan, *, model=native.projection.MODEL):
    root = ROOT / plan["ranked"]
    design = read_json(root / "plan.json")
    if design["arm"] != plan["transfer"] or not design["stages"]:
        raise ValueError(f"{root}: design does not match the generation arm")
    if "source" in design:
        root = ROOT / design["source"]
    for sid in native.projection.CASES:
        for stage in design["stages"]:
            if not (root / "cases" / sid / stage / "request.json").is_file():
                if design.get("method", "").startswith("grounded"):
                    case = root / "cases" / sid
                    fixed = len(read_json(case / "evidence.json")["changes"])
                    if fixed == native.SLOTS:
                        break
                    if stage == "challenge" and all(
                        "invalid" in item
                        for item in read_json(case / "selection.json")[fixed:]
                    ):
                        break
                raise ValueError(f"{sid}: missing planned request for {stage}")
            if (
                sid in design.get("failures", {})
                and stage == design["failures"][sid]["stage"]
            ):
                break
    # An experiment may reuse a complete, frozen planning stage via a directory
    # link. Include every stage, including invalid answers and requests with no reply.
    requests = {p.parent for p in root.glob("cases/*/*/request.json")}
    replies = {p.parent for p in root.glob("cases/*/*/response.json")}
    if not replies <= requests:
        raise ValueError(f"{root}: missing planning request")
    # With no replies the recorded usage is zero, the unanswered count is not.
    usage = Counter(dict.fromkeys(native.TOKENS, 0))
    usage.update(requests=len(requests), responses=len(replies))
    for path in requests:
        if read_json(path / "request.json")["model"] != model:
            raise ValueError(f"{path}: unexpected planning model")
    for path in replies:
        reply = read_json(path / "response.json")
        if reply["model"] != model:
            raise ValueError(f"{path}: unexpected reply model")
        usage.update(lean._tokens(reply["usage"], path))
    return dict(usage)


def generation_summary(run, plan):
    """Check the same ten slots before replay or manual assessment is available."""
    cases = native.projection.CASES
    if sorted(plan["cases"]) != cases:
        raise ValueError("unexpected generation case list")
    slots = []
    attempts = {}
    for sid in cases:
        case = run / "cases" / sid
        selected = ROOT / plan["ranked"] / "cases" / sid / "selection.json"
        if read_json(selected) != read_json(case / "agentic_construct/selection.json"):
            raise ValueError(f"{sid}: slots differ from the pre-execution ranking")
        rows = native.audit_slots(case, allow_fewer=True, model=plan["model"])
        slots.extend(rows)
        attempts[sid] = sum(row["attempts"] for row in rows)
    counts = Counter(row["status"] for row in slots)
    usage = {k: sum(row[k] for row in slots) for k in ("responses", *native.TOKENS)}
    usage["requests"] = usage["responses"] + counts["request_error"]
    return {
        "model": plan["model"],
        "submissions": len(cases),
        "slot_counts": counts,
        "native_attempts": sum(attempts.values()),
        "max_attempts_per_case": max(attempts.values()),
        "usage": usage,
    }


def generation_requests(run, model):
    requests = set(
        run.glob("cases/*/agentic_construct/exec/*/agent/turn_*_request.json")
    )
    for path in requests:
        if read_json(path)["model"] != model:
            raise ValueError(f"unexpected request model in {path}")
    returned = {
        path.with_name(path.name.removesuffix("response.json") + "request.json")
        for path in run.glob(
            "cases/*/agentic_construct/exec/*/agent/turn_*_response.json"
        )
    }
    if not returned <= requests:
        raise ValueError(f"{run}: missing generation request")
    return len(requests)


def budget(summary, static, *, not_sent=0):
    generation = summary["usage"]
    lean._tokens(generation, "generation")
    usage = {key: generation[key] + static[key] for key in generation}
    missing = usage["requests"] - usage["responses"] - not_sent
    if not_sent > generation["requests"] - generation["responses"]:
        raise ValueError("more connection failures than unanswered requests")
    within_slots = summary["max_attempts_per_case"] <= native.SLOTS
    within_budget = missing == 0 and usage["total_tokens"] <= LIMIT
    result = {
        "model": summary["model"],
        "submissions": summary["submissions"],
        "slot_limit": native.SLOTS,
        "slot_counts": summary["slot_counts"],
        "native_attempts": summary["native_attempts"],
        "max_attempts_per_case": summary["max_attempts_per_case"],
        "within_slots": within_slots,
        "static_usage": static,
        "generation_usage": generation,
        "usage": usage,
        "connection_failures_before_send": not_sent,
        "requests_without_usage": missing,
        "usage_complete": missing == 0,
        "limit_inclusive": LIMIT,
        "within_budget": within_budget,
    }
    if "hit_count" in summary:
        result.update(
            hit_count=summary["hit_count"],
            direct_count=summary["direct_count"],
            text_only_count=summary["text_only_count"],
            minimum_hits=MINIMUM_HITS,
            reference_comparisons=summary["reference_comparisons"],
            meets_original_goal=within_slots
            and within_budget
            and summary["hit_count"] >= MINIMUM_HITS,
            meets_goal=within_slots
            and within_budget
            and summary["direct_count"] >= MINIMUM_HITS,
        )
    return result


def score(run, evaluation, out, reviews):
    plan = read_json(run / "plan.json")
    static = planning_usage(plan, model=plan["model"])
    requests = generation_requests(run, plan["model"])
    errors = read_json(run / "summary.json")["errors"]
    # As in V3, a failure to establish the connection spends a slot but sends
    # no request body. A read timeout cannot be treated this way.
    not_sent = sum(
        err.startswith(("ConnectError ", "ConnectTimeout ")) for err in errors.values()
    )
    if evaluation is None:
        summary = generation_summary(run, plan)
        out.mkdir(parents=True)
    else:
        summary = native.score(run, evaluation, out, reviews)
    if requests != summary["usage"]["requests"]:
        raise ValueError("generation requests disagree with frozen slot records")
    result = budget(summary, static, not_sent=not_sent)
    result["arm"] = plan["transfer"]
    write_json(out / "budget.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("evaluation", type=Path, nargs="?")
    parser.add_argument("out", type=Path)
    parser.add_argument("--reviews", nargs="+", type=Path)
    parser.add_argument("--cost-only", action="store_true")
    args = parser.parse_args()
    if args.cost_only:
        if args.evaluation or args.reviews:
            parser.error("use RUN OUT --cost-only without evaluation or reviews")
    elif not (args.evaluation and args.reviews):
        parser.error("use RUN EVALUATION OUT --reviews ...")
    result = score(args.run, args.evaluation, args.out, args.reviews)
    print(
        f"{result['arm']} {result['usage']['total_tokens']} recorded tokens, "
        f"{result['requests_without_usage']} missing receipts, "
        f"within_budget={result['within_budget']}"
    )
    if not args.cost_only:
        print(
            f"{result['direct_count']}/{result['submissions']} direct hits, {result['text_only_count']} text-only, "
            f"meets_goal={result['meets_goal']}"
        )


if __name__ == "__main__":
    main()
