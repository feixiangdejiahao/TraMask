"""Index the actual packets used by the final comparison. No automatic causal labelling."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    ROOT,
    read_rows,
    save,
)


def main(panel, trial, scope, evaluation, out):
    items = read_json(panel / "inputs.json")["cases"]
    rows = read_rows(evaluation / "results.tsv")
    cases = []
    misses = []
    for sid, item in items.items():
        outcomes = {}
        packet = [r for r in rows if r["case"] == sid]
        for arm in "ABCDEN":
            observations = [r for r in packet if r["arm"] == arm]
            if not observations:
                continue
            outcomes[arm] = sum(int(r["hit"]) for r in observations)
            for r in observations:
                if arm not in ("D", "N"):
                    continue
                key = r["request"]
                if r["history"]:
                    base = ROOT / f"20261215_construct_format_gen_r0{r['repeat']}"
                    key = r["history"]
                else:
                    base = scope if key[0] in "FGH" else trial
                loc = base / "requests" / sid / key
                if arm == "D":
                    assert (
                        read_json(loc / "request.json")["messages"][1]["content"]
                        == item["texts"]["D"]
                    )
                if r["hit"] == "1" and r["separates"] == "1":
                    continue
                misses.append(
                    {
                        "case": sid,
                        "arm": arm,
                        "repeat": r["repeat"],
                        "hit": r["hit"],
                        "auto": int(arm == "N" or bool(item["automatic"])),
                        "raw": r["raw"],
                        "reasoning": r["reasoning"],
                        "request_dir": str(loc),
                        "note": r["note"],
                    }
                )
        cases.append(
            {
                "case": sid,
                "auto": int(bool(item["automatic"])),
                "context": int(bool(item["setup"])),
                **{a: outcomes.get(a, "") for a in "ABCDEN"},
            }
        )
    out.mkdir()
    save(out / "cases.tsv", cases)
    save(out / "misses.tsv", misses)
    focus = [r for r in misses if r["arm"] == "D" and r["hit"] == "0"]
    write_json(
        out / "summary.json",
        {
            "D_missed": len(focus),
            "D_missing_relation": sum(not r["auto"] for r in focus),
            "D_raw_difference_without_hit": sum(int(r["raw"]) for r in focus),
            "D_hits_with_relation": sum(r["D"] for r in cases if r["auto"]),
            "D_total_with_relation": 2 * sum(r["auto"] for r in cases),
            "D_hits_without_relation": sum(r["D"] for r in cases if not r["auto"]),
            "D_total_without_relation": 2 * sum(not r["auto"] for r in cases),
        },
    )


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
