"""Join previously reviewed witnesses only after program selection has finished."""

import sys
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_enumeration_20261216.report import (
    PANEL,
    ROOT,
    signature,
)


def report(a, b, out):
    out.mkdir()
    baseline = read_json(PANEL / "summary.json")
    current = read_json(a / "summary.json")
    second = read_json(b / "summary.json")
    assert current.keys() == baseline.keys() == second.keys()
    refs = {k: {} for k in current}
    for line in read_rows(ROOT / "20261216_ecgc_enumeration_report_r03/positions.tsv"):
        if line["known"] == "1":
            key = line["key"]
            n = int(line["rank"])
            refs[key][n] = signature(read_json(PANEL / key / "choices.json")[n - 1])
    # Separate side experiments used specific frozen instructions.
    capture = ROOT / "20261216_ecgc_contrast_capture_r04"
    state = ROOT / "20261216_ecgc_contrast_state_r04"
    assert all(
        x["native_ok"] and x["reached"]
        for x in read_json(capture / "summary.json")["runs"].values()
    )
    wire = read_json(state / "summary.json")
    assert all(run["ok"] and run["reached"] for run in wire["runs"].values())
    assert wire["repeated_delivery_equal"] and wire["wire_equal"] == {
        "original": True,
        "transferred": False,
    }
    new = {
        "S006": signature(read_json(capture / "inputs.json")["choice"]),
        "S070": signature(read_json(state / "choices.json")[wire["rank"] - 1]),
    }
    cases = []
    for k, summary in current.items():
        base = baseline[k]
        results = read_json(a / k / "choices.json")
        assert len(results) <= 10
        signatures = {signature(c): c["rank"] for c in results}
        assert len(signatures) == len(results)
        paired = {i: signatures.get(t) for i, t in refs[k].items()}
        retained = list(filter(None, paired.values()))
        added = signatures.get(new.get(k))
        kinds = Counter(c["path"]["kind"] for c in results)
        mismatches = []
        for file in ("program", "choices", "question", "issues", "checks", "uses"):
            f = a / k / (file + ".json")
            g = b / k / f.name
            if f.exists() != g.exists() or (
                f.exists() and f.read_bytes() != g.read_bytes()
            ):
                mismatches.append(file)
        row = {
            "key": k,
            "split": "external" if summary["external"] else "dev",
            "previous_pool": base["unique"],
            "pool": summary["unique"],
            "raw": summary["candidates"],
            "previous": base["n"],
            "selected": len(results),
            "prior_hits": len(refs[k]),
            "same": paired,
            "retained": len(retained),
            "new": added or "",
            "confirmed": int(bool(retained or added)),
            "question": int(summary["question"]),
            "seconds": summary["seconds"],
            "repeat_seconds": second[k]["seconds"],
            "previous_seconds": base["seconds"],
            "different": mismatches,
            "dependencies": sum(bool(c["path"]["dependencies"]) for c in results),
            "conditions": sum(bool(c["path"]["conditions"]) for c in results),
            "kinds": dict(kinds),
        }
        cases.append(row)
    save(out / "cases.tsv", cases)
    stats = {}
    for group in ("dev", "external"):
        rows = [r for r in cases if r["split"] == group]
        kinds = Counter()
        for row in rows:
            kinds.update(row["kinds"])
        stats[group] = dict(
            total=len(rows),
            nonempty=sum(bool(r["pool"]) for r in rows),
            prior_cases=sum(bool(r["prior_hits"]) for r in rows),
            retained_cases=sum(bool(r["retained"]) for r in rows),
            dropped=[r["key"] for r in rows if r["retained"] < r["prior_hits"]],
            different=[r["key"] for r in rows if r["different"]],
            added=[r["key"] for r in rows if r["new"]],
            kinds=kinds,
            medians={
                f: round(median(r[f] for r in rows), 3)
                for f in ("seconds", "repeat_seconds", "previous_seconds")
            },
            **{
                f: sum(r[f] for r in rows)
                for f in (
                    "pool",
                    "raw",
                    "previous",
                    "selected",
                    "prior_hits",
                    "retained",
                    "confirmed",
                    "dependencies",
                    "conditions",
                    "question",
                )
            },
        )
    write_json(out / "summary.json", stats)


if __name__ == "__main__":
    report(*map(Path, sys.argv[1:]))
