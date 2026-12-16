"""Replay the observation boundary against raw D0, D and R runner output."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import parse_graft_observations, select_probe_event


def records(run):
    for path in run.glob(
        "gen/cases/*/agentic_construct/exec/*/discovered_context.json"
    ):
        for row in read_json(path)["probe_attempts"]:
            output = path.parent / "exec" / row["exec_dir"] / "native_delivered"
            yield "D0", output, row["align_status"]
    for path in run.glob("eval/cases/*/*/observation.json"):
        row = read_json(path)
        yield "D", path.parent / "native_delivered", row["delivered_status"]
        yield "R", path.parent / "native_reference", row["ref_status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args()
    counts = Counter()
    changes = []
    for run in args.runs:
        for phase, folder, frozen in records(run):
            report = read_json(folder / "result.json")
            execution = report["execution"]
            if execution is None:
                counts[phase + "_no_test_output"] += 1
                continue
            path = folder / "container/calls/test/output.bin"
            arms = parse_graft_observations(path.read_text(errors="replace"))
            _, status, _ = select_probe_event(
                {
                    "status": report["status"],
                    "returncode": execution["returncode"],
                    "arms": arms,
                }
            )
            counts[phase] += 1
            if status != frozen:
                changes.append(
                    dict(
                        phase=phase,
                        file=str(path),
                        frozen=frozen,
                        actual=status,
                        arms=arms,
                    )
                )
    args.out.mkdir(parents=True)
    write_json(args.out / "changes.json", changes)
    summary = {"counts": counts, "changes": len(changes)}
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
