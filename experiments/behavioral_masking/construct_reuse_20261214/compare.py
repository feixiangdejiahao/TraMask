"""Pair two frozen runs by submission, keeping citation and behavior scores separate."""

import argparse
from collections import Counter
from math import comb
from pathlib import Path
from statistics import mean

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.condition_selection_20261214.domain import rows
from experiments.behavioral_masking.construct_projection_20261212.score import CASES
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save


def observations(run):
    cases = {r["case"]: r for r in rows(run / "verification/cases.tsv")}
    results = {r["case"]: r for r in rows(run / "score/evidence.tsv")}
    probes = {r["evidence_id"]: r for r in rows(run / "verification/probes.tsv")}
    assert sorted(results) == sorted(cases) == CASES
    return cases, results, probes


def paired_changes(paired_rows):
    gains = [d["case"] for d in paired_rows if d["change"] == 1]
    losses = [d["case"] for d in paired_rows if d["change"] == -1]
    n = len(gains) + len(losses)
    tail = sum(comb(n, i) for i in range(min(len(gains), len(losses)) + 1))
    return {"gains": gains, "losses": losses, "paired_exact_p": min(1, 2 * tail / 2**n)}


def paired(base, new, out):
    runs = {"base": base, "new": new}
    outcomes = {k: observations(p) for k, p in runs.items()}
    summary = {}
    for k, path in runs.items():
        data = read_json(path / "verification/summary.json")
        assert data["default_effort"] and data["model"] == "deepseek-flash"
        assert data["max_attempts_per_case"] <= 10 and data["max_slots_per_case"] <= 10
        usage = read_json(path / "cost/budget.json")
        summary[k] = {
            "cases": data["submissions"],
            "plans": data["materials"],
            "attempts": data["attempts"],
            "admitted": data["admitted"],
            "plan_tokens": usage["static_usage"]["total_tokens"],
            "writer_tokens": usage["generation_usage"]["total_tokens"],
            "writer_prompt": usage["generation_usage"]["prompt_tokens"],
            "missing_usage": usage["requests_without_usage"],
            "case_seconds": data["mean_with_shared_s"],
            "total_tokens": data["tokens"],
            "common_read_probes": sum(
                int(p["two_common_outcomes"]) for p in outcomes[k][2].values()
            ),
            "outcomes": data["outcomes"],
        }
    paired_rows = []
    for sid in CASES:
        folders = {k: p / "plan/cases" / sid for k, p in runs.items()}
        evidence = {k: read_json(p / "evidence.json") for k, p in folders.items()}
        for key in ("pairs", "changes", "check_blocks"):
            assert evidence["base"][key] == evidence["new"][key], (key, sid)
        assert read_json(folders["base"] / "checkpoint.json") == read_json(
            folders["new"] / "checkpoint.json"
        )
        extra = set(evidence["new"].get("complements", []))
        record = {"case": sid, "extra": " ".join(map(str, sorted(extra)))}
        for k, (cases, results, probes) in outcomes.items():
            items = read_json(folders[k] / "selection.json")
            valid = [i for i in items if "invalid" not in i]
            uses = [i for i in valid if set(i["pair_ranks"]) & extra]
            r = results[sid]
            direct = r["judgment"] == "direct"
            representative = None
            if direct:
                representative = items[int(r["slot_rank"]) - 1]
                assert (
                    representative["rank"]
                    == int(r["slot_rank"])
                    == int(probes[r["evidence_id"]]["slot_rank"])
                )
            for field, value in {
                "judgment": r["judgment"],
                "comparison": r["comparison"],
                "direct": int(direct),
                "compared": int(direct and r["comparison"] == "contrast"),
                "slot": r["slot_rank"],
                "uses_extra": len(uses),
                "direct_with_extra": int(direct and representative in uses),
                "direct_cross": int(direct and len(representative["pair_ranks"]) > 1),
                "time_s": float(cases[sid]["with_shared_s"]),
                "attempts": int(cases[sid]["attempts"]),
                "admitted": int(cases[sid]["admitted"]),
            }.items():
                record[k + "_" + field] = value
            if k == "new":
                record["new_both_sides"] = sum(
                    any({f"P{n}.A", f"P{n}.B"} <= set(i["sides"]) for n in extra)
                    for i in uses
                )
        record["change"] = record["new_direct"] - record["base_direct"]
        paired_rows.append(record)
    for k in runs:
        counts = Counter(d[k + "_judgment"] for d in paired_rows)
        summary[k]["judgments"] = counts
        for name in (
            "direct",
            "compared",
            "uses_extra",
            "direct_with_extra",
            "direct_cross",
        ):
            summary[k][name] = sum(d[k + "_" + name] for d in paired_rows)
        summary[k]["cases_using_extra"] = sum(
            d[k + "_uses_extra"] > 0 for d in paired_rows
        )
        summary[k]["plan_seconds"] = mean(
            float(d["plan_s"]) for d in outcomes[k][0].values()
        )
    summary["new"]["both_sides_of_extra"] = sum(
        d["new_both_sides"] for d in paired_rows
    )
    summary.update(paired_changes(paired_rows))
    out.mkdir(parents=True)
    save(out / "paired.tsv", paired_rows)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("base", type=Path)
    cli.add_argument("new", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    paired(args.base, args.new, args.out)
