"""Join manual same-cause labels to one complete default-effort run."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_joint_20261213.compare import (
    corrections,
    native,
)
from experiments.behavioral_masking.construct_transfer_20261212.score import (
    MINIMUM_HITS,
)


def profile(root):
    groups = defaultdict(list)
    for side in ("plan", "gen"):
        for req in (root / side).rglob("*request.json"):
            stage = (
                req.parent.name
                if side == "plan"
                else req.name.removesuffix("_request.json")
            )
            groups[stage].append(req)
    for stage, paths in sorted(groups.items()):
        seconds = []
        usage = []
        for p in paths:
            response = p.with_name(p.name.replace("request", "response"))
            http = p.with_name(p.name.replace("request", "http"))
            if http.exists():
                seconds.append(read_json(http)["seconds"])
            if response.exists():
                usage.append(read_json(response)["usage"])
        yield {
            "stage": stage,
            "requests": len(paths),
            "usage_records": len(usage),
            "tokens": sum(u["total_tokens"] for u in usage),
            "reasoning_tokens": sum(
                u["completion_tokens_details"]["reasoning_tokens"] for u in usage
            ),
            "mean_http_s": mean(seconds) if seconds else "",
            "median_http_s": median(seconds) if seconds else "",
            "max_http_s": max(seconds) if seconds else "",
        }


def read_rows(path):
    with path.open() as f:
        return list(csv.DictReader(f, delimiter="\t"))


def report(root, out):
    timing = read_json(root / "timing/summary.json")
    score = read_json(root / "score/budget.json")
    decisions = read_rows(root / "score/evidence.tsv")
    proposals = {(r["case"], r["slot"]): r for r in read_rows(root / "audit/slots.tsv")}
    direct = [r for r in decisions if r["judgment"] == "direct"]
    hits = [proposals[r["case"], r["slot_rank"]] for r in direct]
    stats = list(profile(root))
    if sum(row["tokens"] for row in stats) != score["usage"]["total_tokens"]:
        raise ValueError("usage profile differs from scored request archive")
    trials = list(native(root))
    edits = list(corrections(root))
    result = {
        "run": root.name,
        "direct": len(direct),
        "reference_contrast": sum(r["comparison"] == "contrast" for r in direct),
        "text_only": score["text_only_count"],
        "unknown": sum(r["judgment"] == "unknown" for r in decisions),
        "direct_citing_pair": sum(int(r["cited_pair"]) for r in hits),
        "direct_citing_step": sum(int(r["cited_step"]) for r in hits),
        "direct_citing_neither": sum(
            r["cited_pair"] == r["cited_step"] == "0" for r in hits
        ),
        "edits": len(edits),
        "admitted_after_edit": sum(r["status"] == "admitted" for r in edits),
        "timed_out": sum(r["timed_out"] is True for r in trials),
        "tokens": score["usage"]["total_tokens"],
        "missing_usage": score["requests_without_usage"],
        "meets_updated_goal": len(direct) >= MINIMUM_HITS
        and score["within_slots"]
        and timing["within_target_with_shared"]
        and timing["effort_fields_absent"],
        "timing": timing,
    }
    method = read_json(root / "plan/plan.json")["method"]
    if method in {"linked", "contrast", "interleave"}:
        result["direct_citing_hinted_primary_pair"] = sum(
            int(r["cited_pair_with_hint"]) for r in hits
        )
        result["direct_citing_ambiguous_step"] = sum(
            int(r["ambiguous_step_refs"]) > 0 for r in hits
        )
    if method in {"contrast", "interleave"}:
        result["primary_preserved"] = sum(
            int(r["primary_preserved"]) for r in proposals.values()
        )
        result["requested_by_primary_view"] = Counter(
            r["primary_view"] for r in proposals.values()
        )
        result["direct_by_primary_view"] = Counter(r["primary_view"] for r in hits)
    out.mkdir(parents=True)
    table(out / "stages.tsv", stats)
    table(out / "executions.tsv", trials)
    if edits:
        table(out / "edits.tsv", edits)
    write_json(out / "summary.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    info = report(args.run, args.out)
    print({k: v for k, v in info.items() if k != "timing"})
