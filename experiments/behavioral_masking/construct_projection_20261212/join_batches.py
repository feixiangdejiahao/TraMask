"""Index complete frozen cases from disjoint batches of one generation protocol."""

import argparse
import os
from pathlib import Path

from eviweave.artifacts import read_json, write_json


def join(out, batches):
    plan = read_json(batches[0] / "plan.json")
    cases = {}
    elapsed = []
    excluded = []
    for batch in batches:
        current = read_json(batch / "plan.json")
        for key in plan.keys() - {"cases", "workers"}:
            if current[key] != plan[key]:
                raise ValueError(f"generation parameters differ on {key}")
        summary = read_json(batch / "summary.json")
        elapsed.append(summary["elapsed"])
        for sid, error in summary["errors"].items():
            failed = batch / "cases" / sid
            if (failed / "frozen.json").exists():
                raise ValueError(f"cannot exclude frozen case {failed}")
            excluded.append({"path": str(failed), "error": error})
        for sid, stats in summary["cases"].items():
            if sid in cases:
                raise ValueError(f"two completed batches for {sid}")
            cases[sid] = (batch / "cases" / sid, stats)
    if set(plan["cases"]) != set(cases):
        raise ValueError("the completed cases must cover the original plan exactly")
    out.mkdir(parents=True)
    (out / "cases").mkdir()
    for sid, (folder, _) in cases.items():
        (out / "cases" / sid).symlink_to(os.path.relpath(folder, out / "cases"))
    write_json(out / "plan.json", {**plan, "batches": list(map(str, batches))})
    write_json(
        out / "summary.json",
        {
            "cases": {sid: stats for sid, (_, stats) in cases.items()},
            "errors": {},
            "excluded_unfrozen": excluded,
            "elapsed": sum(elapsed),
            "batch_seconds": elapsed,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("batches", type=Path, nargs="+")
    args = parser.parse_args()
    join(args.out, args.batches)
