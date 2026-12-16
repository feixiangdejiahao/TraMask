"""Score an independent replay of every executed program using fresh case reviews."""

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.condition_selection_20261214.domain import rows
from experiments.behavioral_masking.construct_projection_20261212.score import CASES
from experiments.behavioral_masking.construct_reuse_20261214.compare import (
    paired_changes,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save


def score(base, new, replay, reviews, out):
    events = read_json(replay / "events.json")
    labels = [d for p in reviews for d in rows(p)]
    marks = {(d["run"], d["case"]): d for d in labels}
    assert len(marks) == len(labels) == 2 * len(CASES)
    programs = {
        str(p)
        for run in (base, new)
        for p in run.glob("gen/cases/*/agentic_construct/exec/*/exec/*/probe_run.txt")
    }
    assert {e["program"] for e in events} == programs
    paired = {sid: {"case": sid} for sid in CASES}
    summary = {}
    for arm, run in (("base", base), ("new", new)):
        group = run.name.rsplit("_", 1)[1]
        original = {
            (d["case"], int(d["slot_rank"])): d
            for d in rows(run / "score/slots.tsv")
            if int(d["attempts"])
        }
        slots = {
            (e["case"], int(e["slot"].removeprefix("slot_"))): e
            for e in events
            if e["run"] == run.name
        }
        assert slots.keys() == original.keys()
        for (sid, rank), e in slots.items():
            folder = (
                run / "gen/cases" / sid / "agentic_construct/exec" / f"slot_{rank:02d}"
            )
            program = Path(e["program"])
            assert program.is_relative_to(folder)
            assert sha256(program.read_bytes()).hexdigest() == e["sha256"]
        before = {k for k, item in original.items() if item["status"] == "admitted"}
        valid = {k for k, e in slots.items() if e["D0"]["status"] == "ok"}
        count = Counter()
        compared = 0
        for sid, pair in paired.items():
            mark = marks[group, sid]
            verdict, rank = mark["judgment"], int(mark["slot"])
            count[verdict] += 1
            if verdict in ("direct", "text_only"):
                e = slots[sid, rank]
                assert (sid, rank) in valid and e["D"]["status"] == "ok"
                if mark["reference"] == "contrast":
                    assert verdict == "direct" and e["R"]["status"] == "ok"
                    compared += 1
                else:
                    assert mark["reference"] == "blocked"
            else:
                assert verdict in ("miss", "unknown") and rank == 0
            for key in ("judgment", "slot", "reference", "note"):
                pair[arm + "_" + key] = mark[key]
            pair[arm + "_direct"] = int(verdict == "direct")
        summary[arm] = {
            "programs": len(slots),
            "judgments": count,
            "direct_contrast": compared,
            "first_read_ok": len(valid),
            "restored": sorted(valid - before),
            "lost": sorted(before - valid),
            "all_programs": {
                side: Counter(e[side]["status"] for e in slots.values())
                for side in ("D0", "D", "R")
            },
            "after_first_read": {
                side: Counter(slots[k][side]["status"] for k in valid)
                for side in ("D", "R")
            },
        }
    assert len(events) == sum(d["programs"] for d in summary.values())
    items = list(paired.values())
    for d in items:
        d["change"] = d["new_direct"] - d["base_direct"]
    summary.update(paired_changes(items))
    out.mkdir(parents=True)
    save(out / "paired.tsv", items)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for name in ("base", "new", "replay", "out"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--reviews", type=Path, nargs="+", required=True)
    args = cli.parse_args()
    score(args.base, args.new, args.replay, args.reviews, args.out)
