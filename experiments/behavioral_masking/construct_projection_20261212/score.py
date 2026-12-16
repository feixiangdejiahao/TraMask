"""Join manual mechanism reviews with their named, frozen probe events."""

import argparse
import csv
import hashlib
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from research.v6_host_graft_20261206.adjudicate import evidence_rows
from research.v6_host_graft_20261206.case_inputs import (
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
)

CASES = sorted(SUITE_DEV14 + SUITE_HOLDOUT13 + SUITE_PY10)
MODEL = "ds/deepseek-flash"


def read_reviews(paths):
    reviews = {}
    for path in paths:
        with Path(path).open() as f:
            for row in csv.DictReader(f, delimiter="\t"):
                sid = row["case"]
                if sid in reviews:
                    raise ValueError(f"duplicate judgment {sid}")
                if row["status"] not in {"hit", "miss", "unknown"} or (
                    row["status"] == "hit"
                ) != (int(row["rank"]) > 0):
                    raise ValueError(f"invalid judgment {sid}")
                if not row["evidence"].strip():
                    raise ValueError(f"missing support {sid}")
                reviews[sid] = row
    assert sorted(reviews) == CASES
    return reviews


def collect(run, batches):
    graded = {}
    locations = {}
    for directory in batches:
        plan = read_json(directory / "plan.json")
        if Path(plan["run"]).resolve() != run.resolve():
            raise ValueError(f"wrong generation root for {directory}")
        for sid in plan["cases"]:
            if sid in graded:
                if not plan.get("rebuild") or plan["rebuild"][0] != sid:
                    raise ValueError(f"duplicate assessment {sid}")
                if read_json(locations[sid] / "plan.json").get("rebuild"):
                    raise ValueError(f"duplicate rebuild {sid}")
                # All probes from the misbuilt snapshot are superseded together.
                # An incomplete rebuilt case fails the frozen sequence check below.
            locations[sid] = directory
            graded[sid] = []
        for row in read_json(directory / "graded_rows.json"):
            graded[row["case"]].append(row)
    if sorted(graded) != CASES:
        raise ValueError("unexpected replay case list")
    for sid, rows in graded.items():
        frozen = read_json(run / "cases" / sid / "frozen.json")
        if frozen["case"] != sid:
            raise ValueError(f"wrong frozen case {sid}")
        for i, (p, r) in enumerate(zip(frozen["probes"], rows, strict=True), 1):
            if (
                r["source_candidate_id"] != p["candidate_id"]
                or r["construct_rank"] != i
            ):
                raise ValueError(f"{sid} #{i}: wrong candidate or replay order")
            if (
                r["probe_sha256"]
                != hashlib.sha256(p["graft_arm_code"].encode()).hexdigest()
            ):
                raise ValueError(
                    f"{sid} #{i}: replayed script differs from frozen probe"
                )
            if r["evidence_id"] != evidence_rows([r], [])[0]["evidence_id"]:
                raise ValueError(f"{sid} #{i}: observation differs from evidence_id")
            r["receipt"] = str(
                locations[sid] / "cases" / sid / f"{i:02d}" / "observation.json"
            )
    return graded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--reference-reviews", type=Path)
    parser.add_argument(
        "--phase",
        action="append",
        nargs=3,
        metavar=("GENERATION", "REPLAYS", "REVIEWS"),
        required=True,
        help="Generation directory followed by comma-separated replay roots and TSV reviews",
    )
    args = parser.parse_args()
    progress = []
    results = []
    all_runs = []
    hits = set()
    paired = set()
    by_case = {s: [] for s in CASES}
    cumulative_cap = 0
    for number, (run_str, evaluations, judgments) in enumerate(args.phase, 1):
        run = Path(run_str)
        plan = read_json(run / "plan.json")
        assert plan["model"] == MODEL and sorted(plan["cases"]) == CASES
        assert [Path(r).resolve() for r in plan.get("previous", [])] == all_runs
        all_runs.append(run.resolve())
        raw = read_json(run / "summary.json")
        assert not raw["errors"] and sorted(raw["cases"]) == CASES
        interrupted = Counter()
        for failed in raw.get("excluded_unfrozen", []):
            folder = Path(failed["path"])
            for reply in folder.glob("**/agent/turn_*_response.json"):
                r = read_json(reply)
                if r["model"] != MODEL:
                    raise ValueError(f"unexpected model in {reply}")
                interrupted["total_tokens"] += r["usage"]["total_tokens"]
                interrupted["responses"] += 1
        # A changed model, a missing terminal case, or a probe from another
        # checkpoint invalidates comparison across successive budgets.
        usage = Counter()
        for sid, stat in raw["cases"].items():
            folder = run / "cases" / sid / "agentic_construct"
            replies = list(folder.glob("**/agent/turn_*_response.json"))
            assert len(replies) == stat["turns"]
            for reply in replies:
                r = read_json(reply)
                if r["model"] != MODEL:
                    raise ValueError(f"{sid}: {r['model']}")
                for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    usage[k] += r["usage"][k]
                usage["requests"] += 1
            assert stat["admitted_count"] <= plan["tests"]
        reviews = read_reviews(judgments.split(","))
        graded = collect(run, list(map(Path, evaluations.split(","))))
        old_hits = hits.copy()
        standalone = []
        cumulative_cap += plan["tests"]
        for sid in CASES:
            row = reviews[sid]
            rank = int(row["rank"])
            rec = {
                "phase": number,
                **row,
                "supporting_rank_in_portfolio": "",
                "candidate_id": "",
                "ref_status": "",
                "reproduced": "",
                "evidence_id": "",
                "receipt": "",
            }
            if rank > 0:
                event = graded[sid][rank - 1]
                if event["delivered_status"] != "ok":
                    raise ValueError(f"invalid D event {sid} #{rank}")
                hits.add(sid)
                standalone.append(sid)
                if event["ref_status"] == "ok":
                    paired.add(sid)
                rec.update(
                    supporting_rank_in_portfolio=len(by_case[sid]) + rank,
                    candidate_id=event["candidate_id"],
                    ref_status=event["ref_status"],
                    reproduced=event["reproduced_delivered"],
                    evidence_id=event["evidence_id"],
                    receipt=event["receipt"],
                )
            results.append(rec)
            by_case[sid].extend(graded[sid])
        flat = [e for l in graded.values() for e in l]
        progress.append(
            {
                "phase": number,
                "root": run_str,
                "max_total_probes_per_case": cumulative_cap,
                "phase_probes": len(flat),
                "valid_D": sum(e["delivered_valid"] for e in flat),
                "valid_both": sum(e["obs_diff_deliv_vs_ref"] is not None for e in flat),
                "raw_differences": sum(
                    e["obs_diff_deliv_vs_ref"] is True for e in flat
                ),
                "independently_observed_in_phase": standalone,
                "added": sorted(hits - old_hits),
                "total_hit_count": len(hits),
                "total_hits": sorted(hits),
                "total_hits_with_ok_reference_event": sorted(paired),
                "outstanding": sorted(set(CASES) - hits),
                "sum_batch_seconds": raw["elapsed"],
                "usage": usage,
                "excluded_unfrozen_usage": interrupted,
            }
        )
    summary = {
        "model": MODEL,
        "submissions": len(CASES),
        "hit_count": len(hits),
        "probes": sum(map(len, by_case.values())),
        "phases": progress,
    }
    if args.reference_reviews:
        # A caught setup failure may leave an apparently valid outer JSON object.
        # Comparison requires manual review of the specific outcome of interest.
        cited = {(e["case"], str(e["phase"]), e["rank"]): e for e in results}
        with args.reference_reviews.open() as f:
            supports = list(csv.DictReader(f, delimiter="\t"))
        if sorted(s["case"] for s in supports) != sorted(hits):
            raise ValueError("expected one reference assessment per hit")
        for s in supports:
            row = cited[s["case"], s["phase"], s["rank"]]
            if row["status"] != "hit" or s["comparison"] not in {"contrast", "blocked"}:
                raise ValueError(f"invalid support for {s['case']}")
            ev = read_json(Path(row["receipt"]))
            if ev["evidence_id"] != row["evidence_id"]:
                raise ValueError(f"misaligned observation for {s['case']}")
            if s["comparison"] == "contrast" and not ev["obs_diff_deliv_vs_ref"]:
                raise ValueError(
                    f"contrast without a recorded difference for {s['case']}"
                )
            s.update(row)
        summary["reference_review"] = {
            key: [s["case"] for s in supports if s["comparison"] == key]
            for key in ("contrast", "blocked")
        }
    args.out.mkdir(parents=True)
    if args.reference_reviews:
        with (args.out / "support.tsv").open("w") as f:
            writer = csv.DictWriter(
                f, fieldnames=supports[0], delimiter="\t", lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(supports)
    with (args.out / "evidence.tsv").open("w") as f:
        w = csv.DictWriter(
            f, fieldnames=results[0], delimiter="\t", lineterminator="\n"
        )
        w.writeheader()
        w.writerows(results)
    write_json(args.out / "summary.json", summary)
    print(
        f"{len(hits)}/{len(CASES)} same-cause hits, {len(paired)} with an OK reference event"
    )
    if args.reference_reviews:
        print(len(summary["reference_review"]["contrast"]), "with a reviewed contrast")
    print("Outstanding", *sorted(set(CASES) - hits))


if __name__ == "__main__":
    main()
