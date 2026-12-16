"""Replay both directions of a selected order contrast in selected Kea clients.

This is a manual native evaluation adapter. It does not supply algorithm inputs.
The setting expressions, allocation, receiver, first action and read all come
from the selected rows. Compare with the reference only after freezing them.
"""

import argparse
import json
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    ROOT,
    TASKS,
    TRIALS,
    read,
)
from experiments.behavioral_masking.ecgc_diagnosis_20261216.order_probe import (
    execute,
    run,
)
from experiments.behavioral_masking.ecgc_diagnosis_20261216.paired import CASES
from experiments.behavioral_masking.ecgc_joint_20261216.materials import PANEL, inputs


def fixture(uses, choices, rank):
    primary = choices[rank - 1]
    path = primary["path"]
    text = next(p["text"] for p in uses if p["label"] == primary["host"])
    allocation, action = (
        text.encode()[slice(*p["span"])].decode() for p in path["window"]
    )
    receiver = action.split(".")[0]
    observer = path["edit"]["observer"]
    member, invocation, suffix = observer.partition("()")
    assert member.startswith(receiver + ".") and member.count(".") == 1
    expression = f"value.call({receiver}){suffix}" if invocation else "value"
    rows = [
        r
        for r in choices
        if r["host"] == primary["host"]
        and r["path"]["slot"] == path["slot"]
        and r["path"]["edit"]["observer"] == observer
        and r["path"]["window"] == path["window"]
    ]
    assert len(rows) == 2 and text.startswith("import ")
    lines = [text.splitlines()[0]]
    if "beforeEach" in text:
        lines.append(text[text.index("beforeEach") : text.index("test(")])
    for row in rows:
        edit = row["path"]["edit"]
        initial, final, new = edit["before"].split(", then ")
        assert (
            new == allocation
            and edit["after"] == f"{initial}, then {new}, then {final}"
        )
        for move in (False, True):
            steps = edit["after" if move else "before"].split(", then ")
            steps[steps.index(allocation)] = f"const {receiver} = {allocation}"
            counters = [
                line
                for line in text.split("const " + receiver + " = ")[0].splitlines()
                if line.strip().startswith("let ")
            ]
            steps[:0] = counters
            steps.append(action)
            meta = json.dumps(
                {
                    "rank": row["rank"],
                    "move": move,
                    "start": row != primary,
                    "initial": initial,
                    "final": final,
                }
            )
            lines.extend(
                [
                    f'test("rank {row["rank"]} moved {move}", () => {{',
                    *steps,
                    f"const out = {meta}",
                    "try {",
                    f"const value = {member}",
                    "out.type = typeof value",
                    f"out.observation = {expression}",
                    "} catch (e) {out.exception = e.name + ' ' + e.message}",
                    "console.log('ORDER ' + JSON.stringify(out))",
                    f"{receiver}.unmount()",
                    "})",
                ]
            )
    return "\n".join(lines) + "\n"


def main(output, targets, frozen):
    output.mkdir()
    summaries = {}
    for requested in targets:
        key, rank = requested.split("/")
        dest = output / key
        dest.mkdir()
        args, _, obs = inputs(key, not key.startswith("S"))
        if frozen:
            choices = read_json(frozen / key / "choices.json")
            assert read_json(frozen / key / "uses.json") == json.loads(
                json.dumps(args[0]["uses"])
            )
        else:
            choices = select(*args, observed=obs, issues=[])
        write_json(dest / "choices.json", choices)
        host = next(
            p for p in args[0]["uses"] if p["label"] == choices[int(rank) - 1]["host"]
        )
        write_json(dest / "host.json", host)
        (dest / "order.js").write_text(fixture(args[0]["uses"], choices, int(rank)))
        if key.startswith("S"):
            case = read_json(CASES / key / "case.json")
            data = {"image": case["image"], "state": {"base": case["base_commit"]}}
            delivered = execute(
                dest / key, Path(case["patch"]).resolve(), data, case["trial"]
            )
        else:
            case = deliveries()[key]
            folder = (
                TRIALS
                if case["trial"]
                in {r["trial"] for r in read_json(TRIALS / "trials.json")}
                else ROOT / "20261215_ecgc_all_inputs_r01"
            )
            data = read(folder / case["model"] / (case["trial"] + ".json.gz"))
            delivered = run(key, folder, dest)
        ref = execute(
            dest / "reference",
            (TASKS / case["task"] / "solution/solution.patch").resolve(),
            data,
            "reference",
        )
        summaries[key] = {
            "panel": str(PANEL),
            "choices": str(frozen) if frozen else "live select",
            "submitted": delivered,
            "reference": ref,
        }
        print(
            key,
            [
                (v["returncode"], [r.get("type") for r in v["rows"]])
                for v in (delivered, ref)
            ],
            flush=True,
        )
    write_json(output / "observations.json", summaries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("targets", nargs="+")
    parser.add_argument("--frozen", type=Path)
    args = parser.parse_args()
    main(args.output, args.targets, args.frozen)
