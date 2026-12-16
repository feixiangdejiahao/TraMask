"""Score a frozen Construct run and charge both design and generation tokens."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import score as native
from research.v6_host_graft_20261206.case_inputs import ROOT

V2_TOKENS = 37_172_068
V2_RANKING = ROOT / "results/behavioral_masking/20261212_construct_binding_n37_r02"
LIMIT_EXCLUSIVE = V2_TOKENS // 2
MINIMUM_HITS = 30


def _tokens(usage, source):
    if usage["prompt_tokens"] + usage["completion_tokens"] != usage["total_tokens"]:
        raise ValueError(f"{source}: inconsistent token counts")
    return {k: usage[k] for k in native.TOKENS}


def design_usage(archive):
    root = ROOT / archive["root"]
    model = native.projection.MODEL
    if archive["stage"] in {"v2", "paired"}:
        # The V2 denominator includes the selected design calls only. Discarded
        # experiments in the same ledger are outside this frozen portfolio.
        summary = read_json(root / "summary.json")
        used = summary["used"]
        if summary["model"] != model or (used["replies"], used["total_tokens"]) != (
            740,
            10_014_137,
        ):
            raise ValueError(f"{root}: unexpected V2 design baseline")
        if archive["stage"] == "paired":
            used = Counter()
            for stage, counts in summary["used_by_stage"].items():
                if stage != "activation":
                    used.update(counts)
            if (used["replies"], used["total_tokens"]) != (370, 7_651_675):
                raise ValueError(f"{root}: incomplete paired design")
        return {
            "requests": used["replies"],
            "responses": used["replies"],
            **_tokens(used, root),
        }

    cases = root / "cases"
    if sorted(p.name for p in cases.iterdir() if p.is_dir()) != native.projection.CASES:
        raise ValueError(f"{root}: unexpected design cases")
    usage = Counter()
    for sid in native.projection.CASES:
        # Include every response, even when the proposal could not be parsed.
        requests = {p.parent for p in (cases / sid).rglob("request.json")}
        replies = {p.parent for p in (cases / sid).rglob("response.json")}
        if not requests or not replies <= requests:
            raise ValueError(f"{root}/{sid}: missing design request")
        for folder in requests:
            if read_json(folder / "request.json")["model"] != model:
                raise ValueError(f"{folder}: unexpected request model")
        for folder in replies:
            response = read_json(folder / "response.json")
            if response["model"] != model:
                raise ValueError(f"{folder}: unexpected response model")
            usage.update(_tokens(response["usage"], folder))
        usage.update(requests=len(requests), responses=len(replies))
    return {k: usage[k] for k in ("requests", "responses", *native.TOKENS)}


def budget(summary, design, *, connection_failures=0):
    static = Counter()
    for item in design:
        static.update(item["usage"])
    generation = summary["usage"]
    _tokens(generation, "generation")
    usage = {k: generation[k] + static[k] for k in generation}
    # ConnectError/ConnectTimeout precede sending a request body. They still
    # spend a test slot. Never make the same inference for an HTTP or read error.
    missing = usage["requests"] - usage["responses"] - connection_failures
    if missing < 0:
        raise ValueError("more connection failures than unanswered requests")
    saved = V2_TOKENS - usage["total_tokens"]
    within_budget = missing == 0 and usage["total_tokens"] < LIMIT_EXCLUSIVE
    within_slots = summary["max_attempts_per_case"] <= native.SLOTS
    return {
        "model": summary["model"],
        "submissions": summary["submissions"],
        "hit_count": summary["hit_count"],
        "direct_count": summary["direct_count"],
        "text_only_count": summary["text_only_count"],
        "reference_comparisons": summary["reference_comparisons"],
        "minimum_hits": MINIMUM_HITS,
        "slot_limit": native.SLOTS,
        "max_attempts_per_case": summary["max_attempts_per_case"],
        "within_slots": within_slots,
        "design": design,
        "static_usage": static,
        "generation_usage": generation,
        "usage": usage,
        "connection_failures_before_send": connection_failures,
        "requests_without_usage": missing,
        "usage_complete": missing == 0,
        "v2_tokens": V2_TOKENS,
        "limit_exclusive": LIMIT_EXCLUSIVE,
        "saved_tokens": saved if not missing else None,
        "saved_fraction": saved / V2_TOKENS if not missing else None,
        "within_budget": within_budget,
        "meets_original_goal": within_budget
        and within_slots
        and summary["hit_count"] >= MINIMUM_HITS,
        "meets_goal": within_budget
        and within_slots
        and summary["direct_count"] >= MINIMUM_HITS,
    }


def score(run, evaluation, out, reviews):
    plan = read_json(run / "plan.json")
    archives = plan["design"]
    roots = {(ROOT / a["root"]).resolve() for a in archives}
    if not archives or len(roots) != len(archives):
        raise ValueError("expected distinct frozen design archives")
    if (ROOT / plan["ranked"]).resolve() == V2_RANKING.resolve() and not any(
        a["stage"] == "v2" for a in archives
    ):
        raise ValueError("reusing the V2 ranking requires the full V2 design charge")
    if any(a["stage"] == "paired" for a in archives):
        if not plan["paired"]:
            raise ValueError("paired design does not pay for per-slot variations")
        for sid in plan["cases"]:
            path = Path("cases") / sid / "selection.json"
            original = read_json(V2_RANKING / path)
            for item in original:
                del item["variation"]
            if read_json(ROOT / plan["ranked"] / path) != original:
                raise ValueError(f"{sid}: paired inputs must omit only variations")
    design = [dict(a, usage=design_usage(a)) for a in archives]
    summary = native.score(run, evaluation, out, reviews)
    failures = read_json(run / "summary.json")["errors"]
    not_sent = sum(
        err.startswith(("ConnectError ", "ConnectTimeout "))
        for err in failures.values()
    )
    result = budget(summary, design, connection_failures=not_sent)
    write_json(out / "budget.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--reviews", nargs="+", required=True, type=Path)
    args = parser.parse_args()
    result = score(args.run, args.evaluation, args.out, args.reviews)
    print(
        f"{result['direct_count']}/{result['submissions']} direct hits, {result['text_only_count']} text-only, "
        f"{result['usage']['total_tokens']} recorded tokens, "
        f"{result['requests_without_usage']} missing receipts, "
        f"meets_goal={result['meets_goal']}"
    )


if __name__ == "__main__":
    main()
