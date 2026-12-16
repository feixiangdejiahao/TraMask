"""Offline analysis of the 16 rounds, interrupted run, and manual row attribution."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM, ROOT


def read_table(path):
    with path.open() as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def run(n):
    return RESULTS_BM / f"20261214_construct_grounded_r{n:02}"


def rows_at_source(out):
    source = ROOT / "research/construct_grounded_20261214/row_sources.tsv"
    records = read_table(source)
    direct = {
        r["case"]: r
        for r in read_table(run(16) / "score_corrected/evidence.tsv")
        if r["judgment"] == "direct"
    }
    if sorted(r["case"] for r in records) != sorted(direct):
        raise ValueError("Every direct judgment requires one manually identified row")
    for record in records:
        sid = record["case"]
        sample = direct[sid]
        slot = int(record["slot"])
        if slot != int(sample["slot_rank"]):
            raise ValueError(f"{sid}: attribution is for a different slot")
        case = run(16) / "plan/cases" / sid
        assignment = read_json(case / "selection.json")[slot - 1]
        if (record["source"] == "fixed") != assignment["change"].startswith(
            "FIXED CHANGE:"
        ):
            raise ValueError(f"{sid}: incorrect fixed status")
        if (
            record["source"] in {"extra", "also_original"}
            and "EXTRA INPUT:" not in assignment["change"]
        ):
            raise ValueError(f"{sid}: no additional input")
        code = read_json(run(16) / "gen/cases" / sid / "frozen.json")["probes"][
            int(sample["rank"]) - 1
        ]
        replay = read_json(ROOT / sample["receipt"])
        record.update(evidence_id=sample["evidence_id"], receipt=sample["receipt"])
        inputs = []
        for stage, event in (
            ("D0", code["delivered_graft_ev"]),
            ("D", replay["delivered_graft_ev"]),
            ("R", replay["reference_graft_ev"]),
        ):
            row = event["value"]["rows"][int(record["row"]) - 1]
            record[stage] = row
            inputs.append(row["input"])
        if not inputs[0] == inputs[1] == inputs[2]:
            raise ValueError(f"{sid}: input labels differ between replays")
    write_json(out / "row_sources.json", records)
    return Counter(r["source"] for r in records)


def compare_plans(a, b, cases):
    same = answers = identical = 0
    overlap = []
    for sid in cases:
        left, right = (run(n) / "plan/cases" / sid / "design" for n in (a, b))
        if read_json(left / "request.json") != read_json(right / "request.json"):
            continue
        same += 1
        if not all((folder / "parsed.json").exists() for folder in (left, right)):
            continue
        x, y = (read_json(folder / "parsed.json") for folder in (left, right))
        answers += 1
        identical += x == y
        # Membership ignores the order of slots. An empty citation is not a pair.
        p, q = ({k for row in z["selected"] for k in row["pairs"]} for z in (x, y))
        if p | q:
            overlap.append(len(p & q) / len(p | q))
    return {
        "identical_requests": same,
        "both_parsed": answers,
        "identical_plans": identical,
        "mean_jaccard_cited_pairs": sum(overlap) / len(overlap),
        "nonempty_unions": len(overlap),
    }


def diagnose(out):
    out.mkdir()
    cases = read_table(run(17) / "comparison/cases.tsv")
    rejected = Counter(
        r["case"]
        for r in read_table(run(17) / "score/slots.tsv")
        if r["status"] == "request_error"
    )
    fixed = {
        f.parent.name
        for f in (run(1) / "plan/cases").glob("*/evidence.json")
        if read_json(f)["changes"]
    }
    results = []
    totals = Counter()
    for data in cases:
        sid = data["case"]
        labels = [data[f"r{n:02}_judgment"] for n in range(1, 17)]
        comparison = [data[f"r{n:02}_comparison"] for n in range(1, 17)]
        results.append(
            {
                "case": sid,
                "fixed": sid in fixed,
                "direct": labels.count("direct"),
                "contrast": sum(
                    x == "direct" and y == "contrast"
                    for x, y in zip(labels, comparison, strict=True)
                ),
                "text_only": labels.count("text_only"),
                "unknown": labels.count("unknown"),
                "r01": labels[0],
                "r16": labels[-1],
                "r17": data["r17_judgment"],
                "r17_request_error": rejected[sid],
            }
        )
        totals.update(labels)
    table(out / "stability.tsv", results)
    ids = [r["case"] for r in results]
    summaries = [read_json(run(i) / "verification/summary.json") for i in range(1, 17)]
    stages = []
    for sid in ids:
        for n in (16, 17):
            base = run(n) / "plan/cases" / sid
            for stage in ("design", "challenge"):
                path = base / stage / "response.json"
                response = read_json(path)
                text = response["choices"][0]["message"].get("reasoning_content") or ""
                stages.append(
                    {
                        "case": sid,
                        "round": n,
                        "stage": stage,
                        "prompt": response["usage"]["prompt_tokens"],
                        "completion": response["usage"]["completion_tokens"],
                        "analysis_chars": len(text),
                        "analysis_lines": len(text.splitlines()),
                        "source": str(path.relative_to(ROOT)),
                    }
                )
    table(out / "stages.tsv", stages)
    summary = {
        "rounds": 16,
        "cases": len(ids),
        "judgments": totals,
        "contrasts": sum(r["contrast"] for r in results),
        "fixed_case_count": len(fixed),
        "fixed_case_hits": sum(r["direct"] for r in results if r["fixed"]),
        "fixed_slot_hits": sum(
            read_json(run(i) / "comparison/summary.json")[f"r{i:02}"]["allocation"][
                "hits_in_fixed_slots"
            ]
            for i in range(1, 17)
        ),
        "always": [r["case"] for r in results if r["direct"] == 16],
        "never_with_report": [
            r["case"] for r in results if not r["unknown"] and not r["direct"]
        ],
        "stable_difference_cases": sum(x["stable_difference_cases"] for x in summaries),
        "max_slots": max(x["max_slots_per_case"] for x in summaries),
        "max_attempts": max(x["max_attempts_per_case"] for x in summaries),
        "r16_sources": rows_at_source(out),
        "design_r01_r13": compare_plans(1, 13, ids),
        "design_r16_r17": compare_plans(16, 17, ids),
        "r17_request_errors": sum(rejected.values()),
        "r17_interrupted_cases": len(rejected),
        "r17_all_10_rejected": sorted(k for k, v in rejected.items() if v == 10),
    }
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    diagnose(parser.parse_args().out)
