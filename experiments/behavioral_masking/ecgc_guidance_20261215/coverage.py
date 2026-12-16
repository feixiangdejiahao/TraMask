"""Reconcile the final ranking against the manually assessed first freeze."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    ROOT,
    read_rows,
    save,
)


def batch(view):
    return ROOT / ("20261215_ecgc_guidance_" + view)


def delta(tag, sid):
    first, final = [
        read_json(batch(f"{tag}_r0{i}") / sid / "choices.json") for i in (1, 2)
    ]

    def site(row):
        return tuple(row[k] for k in ("host", "donor", "control", "variant"))

    # Keep original ordering and compare equal interventions, allowing a deletion.
    a, b = list(map(site, first)), list(map(site, final))
    assert [x for x in a if x in b] == b
    changes = []
    for x, y in zip([r for r in first if site(r) in b], final, strict=True):
        changes.extend(k for k in ("keep", "read") if x[k] != y[k])
    return {
        "final_n": len(final),
        "dropped": ",".join(str(i) for i, x in enumerate(a, 1) if x not in b),
        "changed": ",".join(sorted(set(changes))),
    }


def main(out):
    dev = read_rows(batch("dev_review_r01") / "review.tsv")
    ext = read_rows(batch("external_review_r01") / "review.tsv")
    records = []
    for row in dev:
        sid = row["case"]
        update = delta("dev", sid)
        assert int(row["new_n"]) == update["final_n"]
        # Preserve the binding of the known witnesses. The changed observations
        # in S040 and the deleted pass-case query are separately inspected.
        for rank, file in [("new_rank", "choices"), ("new_mix", "mixed")]:
            if not row[rank] or row[rank] == "0":
                continue
            a, b = [
                read_json(batch(f"dev_r0{i}") / sid / (file + ".json"))[
                    int(row[rank]) - 1
                ]
                for i in (1, 2)
            ]
            assert all(a[k] == b[k] for k in ("host", "donor", "control", "variant"))
        records.append(
            {
                "id": sid,
                "group": "dev",
                "old_n": row["old_n"],
                "first_n": row["new_n"],
                **update,
                "witness": row["new_rank"],
            }
        )
    for row in ext:
        sid = row["key"]
        update = delta("external", sid)
        if row["status"] == "clear":
            assert not update["dropped"]
        records.append(
            {
                "id": sid,
                "group": row["status"],
                "old_n": row["old_count"],
                "first_n": row["new_count"],
                **update,
                "witness": row["retained_named"],
            }
        )
    totals = {}
    for name, group in [
        ("dev", records[: len(dev)]),
        ("external", records[len(dev) :]),
    ] + [(k, [r for r in records if r["group"] == k]) for k in ("clear", "pass")]:
        totals[name] = {"n": len(group)}
        for key in ("old_n", "first_n", "final_n"):
            totals[name][key] = {
                "candidates": sum(int(r[key]) for r in group),
                "deliveries": sum(int(r[key]) > 0 for r in group),
            }
    out.mkdir()
    save(out / "coverage.tsv", records)
    write_json(out / "summary.json", totals)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
