"""Count recorded tokens of the static design runs, excluding native probes."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.llm import MODEL
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM

# Original request directories only. The assembled indices link to these same calls.
STAGES = {
    "intent": ("intent_n37_r01",),
    "cross": ("cross_n37_r01",),
    "relations": ("relations_n37_r01",),
    "risks": ("risks_n37_r02", "risks_n3_r01"),
    "rank_usage": ("rank_usage_n37_r01",),
    "rank_code": ("rank_code_n34_r01", "rank_code_n3_r01"),
    "sensitivity": ("sensitivity_n37_r01",),
    "axes": ("axes_n37_r02",),
    "weave": ("weave_n37_r01", "weave_n1_r01"),
    "activation": ("activation_n37_r01",),
    "binding": ("binding_n37_r02",),
    "discarded": ("risks_n37_r01", "axes_n37_r01", "binding_n37_r01"),
}
FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "prompt_cache_hit_tokens",
)


def calls(stage, batch):
    root = (RESULTS_BM / f"20261212_construct_{batch}" / "cases").resolve(strict=True)
    for req in sorted(root.rglob("*request.json")):
        if read_json(req)["model"] != MODEL:
            raise ValueError(f"{req}: expected {MODEL}")
        folder = req.parent
        key = folder.relative_to(root)
        row = {"batch": batch, "call": str(key)}
        response = folder / req.name.replace("request", "response")
        if not response.exists():
            yield dict(row, status="no_response")
            continue
        raw = read_json(response)
        if raw["model"] != MODEL:
            raise ValueError(f"{response}: expected {MODEL}")
        usage = raw["usage"]
        row.update({k: usage[k] for k in FIELDS})
        row["reasoning_tokens"] = usage["completion_tokens_details"]["reasoning_tokens"]
        row["finish"] = raw["choices"][0]["finish_reason"]
        if stage == "intent":
            used = folder.name == "acceptance" and (folder / "notes.txt").exists()
        else:
            used = stage != "discarded" and (folder / "parsed.json").exists()
        yield dict(row, status="used" if used else "unused")


def totals(rows):
    counts = Counter()
    for row in rows:
        if row["status"] == "no_response":
            continue
        counts["replies"] += 1
        counts.update({k: row[k] for k in (*FIELDS, "reasoning_tokens")})
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    rows, stages = [], {}
    for stage, batches in STAGES.items():
        group = [row for batch in batches for row in calls(stage, batch)]
        if stage != "discarded":
            expected = CASES
            if stage == "intent":
                expected = [f"{sid}/acceptance" for sid in CASES]
            elif stage == "activation":
                expected = [f"{sid}/{i:02d}" for sid in CASES for i in range(1, 11)]
            used = [r for r in group if r["status"] == "used"]
            if sorted(r["call"] for r in used) != expected:
                raise ValueError(f"{stage}: incomplete or duplicate case coverage")
            stages[stage] = totals(used)
        rows.extend(group)

    with (out / "calls.tsv").open("w", newline="") as stream:
        fields = ["batch", "call", "status", "finish", *FIELDS, "reasoning_tokens"]
        writer = csv.DictWriter(stream, fields, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    summary = {
        "model": MODEL,
        "requests": len(rows),
        "no_response": sum(r["status"] == "no_response" for r in rows),
        "used": totals(r for r in rows if r["status"] == "used"),
        "unused": totals(r for r in rows if r["status"] == "unused"),
        "all_recorded": totals(rows),
        "used_by_stage": stages,
    }
    write_json(out / "summary.json", summary)
    print(summary["requests"], "requests,", summary["no_response"], "without response")
    for name in ("used", "unused", "all_recorded"):
        print(name, summary[name])


if __name__ == "__main__":
    main()
