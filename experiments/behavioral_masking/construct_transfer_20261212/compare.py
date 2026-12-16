"""Compare three frozen Construct arms, checking which evidence reached the model."""

import argparse
import csv
import re
from collections import defaultdict
from itertools import combinations
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.usage_projection import _excerpt, project_uses
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

ARMS = ("real", "shuffled", "none")
PAIR = re.compile(r"^\[P(\d+) \|", re.MULTILINE)
HISTORY = re.compile(r"^\[step \d+,[^\n]+", re.MULTILINE)


def table(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def permutation(real, shuffled, none):
    """A repeated snippet may preserve a genuine pairing despite a different rank."""
    if (
        none["pairs"]
        or none["checks"]
        or not real["checks"]
        or real["checks"] != shuffled["checks"]
    ):
        raise ValueError("inconsistent trajectory evidence")
    source = real["pairs"]
    target = shuffled["pairs"]
    catalog = {p["rank"]: p["B"] for p in source}
    if not source or sorted(p["b_rank"] for p in target) != sorted(catalog):
        raise ValueError("expected a permutation of the B ranks")
    original = {(p["A"]["text"], p["B"]["text"]) for p in source}
    intact = 0
    same_b = 0
    for a, b in zip(source, target, strict=True):
        if a["rank"] != a["b_rank"] or a["rank"] != b["rank"] or a["A"] != b["A"]:
            raise ValueError("changed anchor or incorrect original B")
        if b["B"] != catalog[b["b_rank"]]:
            raise ValueError("shuffled B disagrees with its source rank")
        same_b += a["B"]["text"] == b["B"]["text"]
        intact += (b["A"]["text"], b["B"]["text"]) in original
    return {
        "pairs": len(source),
        "same_b": same_b,
        "intact": intact,
        "broken": len(source) - intact,
        "fully_shuffled": int(not intact),
    }


def request(path, model, pairs):
    q = read_json(path)
    text = "\n".join(m["content"] for m in q["messages"] if m["role"] == "user")
    if q["model"] != model:
        raise ValueError(f"wrong model in {path}")
    if not pairs and (
        PAIR.search(text) or HISTORY.search(text) or "HISTORICAL EXAMPLE" in text
    ):
        raise ValueError(f"trajectory in no-history request {path}")
    return text


def projected_pair(pair):
    """Match the single raw pair shown to the writer, independent of planning tables."""
    row = {"rank": pair["rank"]}
    for side in "AB":
        row[side] = dict(pair[side], text=_excerpt(pair[side]["text"], 1550))
    return redact(project_uses([row], {}))


def audit_inputs(root, sid, evidence, model, stages):
    plan = root / "plan/cases" / sid
    gen = root / "gen/cases" / sid / "agentic_construct"
    pairs = evidence["pairs"]
    billed = 0
    pair_stages = 0
    check_stages = 0
    for stage in stages:
        text = request(plan / stage / "request.json", model, pairs)
        billed += read_json(plan / stage / "response.json")["usage"]["total_tokens"]
        if PAIR.search(text):
            if redact(project_uses(pairs, {})) not in text:
                raise ValueError(f"wrong planning pairs in {plan / stage}")
            pair_stages += 1
        if HISTORY.search(text):
            if redact(evidence["checks"]) not in text:
                raise ValueError(f"wrong planning history in {plan / stage}")
            check_stages += 1
    if pairs and "uses" in stages and not (pair_stages and check_stages):
        raise ValueError(f"missing evidence in {plan}")
    expected = {str(p["rank"]): projected_pair(p) for p in pairs}
    checks = set(HISTORY.findall(evidence["checks"]))
    seen = 0
    paired = 0
    for path in gen.glob("exec/slot_*/agent/turn_*_request.json"):
        text = request(path, model, pairs)
        ranks = PAIR.findall(text)
        if pairs:
            if len(ranks) != 1 or expected[ranks[0]] not in text:
                raise ValueError(f"wrong projected pair in {path}")
            if not set() < set(HISTORY.findall(text)) <= checks:
                raise ValueError(f"wrong projected history in {path}")
        elif "RANKED USES\n\n\n" not in text:
            raise ValueError(f"nonempty pair input in {path}")
        seen += 1
        paired += bool(ranks)
    return {
        "plan_tokens": billed,
        "plans_with_pairs": pair_stages,
        "plans_with_checks": check_stages,
        "generation_requests": seen,
        "requests_with_pairs_and_checks": paired,
    }


def cohort(rows):
    result = {"count": len(rows), "arms": {}, "paired": {}}
    for key in ("pairs", "same_b", "intact", "broken"):
        result[key] = sum(row[key] for row in rows)
    for arm in ARMS:
        fields = (
            "hit",
            "direct",
            "contrast",
            "blocked",
            "unknown",
            "slots",
            "request_errors",
            "attempts",
            "admitted",
            "plan_tokens",
            "generation_tokens",
            "tokens",
            "plans_with_pairs",
            "plans_with_checks",
            "generation_requests",
            "requests_with_pairs_and_checks",
        )
        result["arms"][arm] = {
            k: sum(row[f"{arm}_{k}"] for row in rows) for k in fields
        }
    for a, b in combinations(ARMS, 2):
        stats = {}
        for key in ("hit", "direct", "contrast"):
            left, right = (
                {r["case"] for r in rows if r[f"{arm}_{key}"]} for arm in (a, b)
            )
            stats[key] = {
                f"{a}_only": sorted(left - right),
                f"{b}_only": sorted(right - left),
                "both": len(left & right),
                "neither": len(rows) - len(left | right),
                "net": len(left) - len(right),
            }
        result["paired"][f"{a}_vs_{b}"] = stats
    return result


def compare(roots, out):
    plans = {arm: read_json(root / "plan/plan.json") for arm, root in roots.items()}
    model, cases, stages = (plans["real"][k] for k in ("model", "cases", "stages"))
    records = {sid: {"case": sid} for sid in cases}
    inputs = {}
    for sid, row in records.items():
        folders = {arm: roots[arm] / "plan/cases" / sid for arm in ARMS}
        if len({(f / "checkpoint.json").read_bytes() for f in folders.values()}) != 1:
            raise ValueError(f"{sid}: different submission checkpoints")
        if (
            len({(f / "factors/request.json").read_bytes() for f in folders.values()})
            != 1
        ):
            raise ValueError(f"{sid}: different request-only planning inputs")
        inputs[sid] = {
            arm: read_json(f / "evidence.json") for arm, f in folders.items()
        }
        row.update(permutation(**inputs[sid]))

    for arm, root in roots.items():
        plan = plans[arm]
        score = root / "score"
        budget = read_json(score / "budget.json")
        if (plan["cases"], plan["stages"], plan["arm"], budget["arm"]) != (
            cases,
            stages,
            arm,
            arm,
        ):
            raise ValueError(f"different planning protocol or wrong arm in {root}")
        if (
            plan["model"] != model
            or budget["model"] != model
            or not budget["usage_complete"]
        ):
            raise ValueError(f"different model or incomplete usage in {root}")
        for file in (
            "plan/plan.py",
            "plan/transfer.py",
            "gen/run.py",
            "gen/probe.py",
            "gen/usage_projection.py",
            "gen/contrast_design.py",
            "gen/experiment_input.py",
            "gen/agentic_construct.py",
        ):
            if (root / file).read_bytes() != (roots["real"] / file).read_bytes():
                raise ValueError(f"different algorithms in {root / file}")
        slots = defaultdict(list)
        for slot in table(score / "slots.tsv"):
            slots[slot["case"]].append(slot)
        judged = {r["case"]: r for r in table(score / "evidence.tsv")}
        if set(slots) != records.keys() or judged.keys() != records.keys():
            raise ValueError(f"different case set in {score}")
        allocation = read_json(
            Path(read_json(root / "gen/plan.json")["ranked"]) / "plan.json"
        )
        for sid, row in records.items():
            result = judged[sid]
            failed = allocation.get("failures", {}).get(sid)
            sent = stages[: stages.index(failed["stage"]) + 1] if failed else stages
            metrics = audit_inputs(root, sid, inputs[sid][arm], model, sent)
            if failed and (metrics["generation_requests"] or result["status"] == "hit"):
                raise ValueError(f"{sid}: rejected plan produced a program or a hit")
            metrics.update(
                planning_failure=failed["stage"] if failed else "",
                status=result["status"],
                hit=int(result["status"] == "hit"),
                direct=int(result["judgment"] == "direct"),
                unknown=int(result["status"] == "unknown"),
                comparison=result["comparison"],
                rank=result["rank"],
                contrast=int(result["comparison"] == "contrast"),
                blocked=int(result["comparison"] == "blocked"),
                slot=result["slot_rank"],
                slots=len(slots[sid]),
                request_errors=sum(s["status"] == "request_error" for s in slots[sid]),
                attempts=sum(int(s["attempts"]) for s in slots[sid]),
                admitted=sum(s["status"] == "admitted" for s in slots[sid]),
                generation_tokens=sum(int(s["total_tokens"]) for s in slots[sid]),
            )
            metrics["tokens"] = metrics["plan_tokens"] + metrics["generation_tokens"]
            row.update({f"{arm}_{k}": v for k, v in metrics.items()})
        if (
            sum(r[f"{arm}_tokens"] for r in records.values())
            != budget["usage"]["total_tokens"]
        ):
            raise ValueError(f"case costs disagree with {score}")
        if (
            sum(r[f"{arm}_generation_requests"] for r in records.values())
            != budget["generation_usage"]["requests"]
        ):
            raise ValueError(f"generation requests disagree with {score}")

    rows = list(records.values())
    common = [r for r in rows if not any(r[f"{a}_planning_failure"] for a in ARMS)]
    answered = [r for r in common if not any(r[f"{a}_request_errors"] for a in ARMS)]
    for row in rows:
        for a, b in combinations(ARMS, 2):
            for key in ("hit", "direct", "contrast"):
                row[f"{a}_minus_{b}_{key}"] = row[f"{a}_{key}"] - row[f"{b}_{key}"]
    summary = {
        "model": model,
        "stages": stages,
        "runs": {k: str(v) for k, v in roots.items()},
        "all": cohort(rows),
        "planned_by_all": cohort(common),
        "planned_without_request_errors": cohort(answered),
        "request_error_cases": [r["case"] for r in common if r not in answered],
        "planned_and_fully_shuffled": cohort(
            [r for r in common if r["fully_shuffled"]]
        ),
        "missing_plans": [r["case"] for r in rows if r not in common],
        "fully_shuffled": cohort([r for r in rows if r["fully_shuffled"]]),
        "residual_cases": [r["case"] for r in rows if not r["fully_shuffled"]],
    }
    out.mkdir(parents=True)
    write_json(out / "summary.json", summary)
    with (out / "cases.tsv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in ARMS:
        parser.add_argument(f"--{arm}", type=Path, required=True)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    result = compare({arm: getattr(args, arm) for arm in ARMS}, args.out)
    for key in ("all", "fully_shuffled"):
        print(
            key,
            result[key]["count"],
            {arm: row["hit"] for arm, row in result[key]["arms"].items()},
        )


if __name__ == "__main__":
    main()
