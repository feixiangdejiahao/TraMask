"""Verify retained author requests against the final selection and account for runs."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from eviweave.combination_guidance import writer_input
from eviweave.probe import detect_slot_runner
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.report import COST, COUNTS
from experiments.behavioral_masking.ecgc_order_20261216.evaluate import stats
from experiments.behavioral_masking.ecgc_paths_20261216.evaluate import http_records
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def collect(prefix, domain, initial, guarded, out):
    out.mkdir()
    authors = read_rows(initial / "authors.tsv")
    extra = read_rows(guarded / "authors.tsv")
    slots = load_delivered_only_context(sorted({row["case"] for row in authors}))
    variants = {}
    exclusions = []
    for row in authors + extra:
        sid = row["case"]
        slot = slots[sid]["__delivered_slot__"]
        destination = slot["files"][0]["destination"]
        delivered = read(domain / sid / "choices.json")[int(row["rank"]) - 1]
        system, user = writer_input(
            read(domain / sid / "uses.json"),
            delivered,
            destination,
            detect_slot_runner(destination, slot["command"]),
        )
        request = read(Path(row["directory"]) / "request.json")
        if [system, redact(user)] != [m["content"] for m in request["messages"]]:
            exclusions.append(row)
            continue
        key = (sid, row["repeat"])
        assert key not in variants
        for field in (*COUNTS, *COST, "history", "status"):
            row[field] = (float if field == "seconds" else int)(row[field])
        variants[key] = row
    assert set(variants) == {(r["case"], r["repeat"]) for r in authors}
    selected = [variants[k] for k in sorted(variants)]
    save(out / "matched.tsv", selected)
    save(out / "different.tsv", exclusions)
    attempts, cost = http_records(prefix)
    more, guard = http_records(prefix.with_name(prefix.name + "_guard_r01") / "guard")
    save(out / "http.tsv", attempts + [dict(r, group="guard") for r in more])
    cost["guard"] = guard["writers"]
    total = sum(cost.values(), Counter())
    write(
        out / "summary.json",
        {"matched": stats(selected), "requests": cost, "total": total},
    )
    print(stats(selected), total)


if __name__ == "__main__":
    collect(*map(Path, sys.argv[1:]))
