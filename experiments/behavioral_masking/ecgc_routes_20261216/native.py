"""Evaluate a frozen Python writer on both snapshots, after ranking and authorship."""

import argparse
import subprocess
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.path_trace import assess_delivery, instrument_rows, trace_requirements
from eviweave.probe import (
    parse_graft_observations,
    select_probe_event,
    wrap_stage3_atomic_test,
)
from experiments.behavioral_masking.ecgc_all_20261215.panel import TASKS, read
from experiments.behavioral_masking.ecgc_joint_20261216.materials import jobs


def execute(folder, patch, data, requirements):
    folder.mkdir()
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--pull=never",
        "--entrypoint",
        "bash",
        "-w",
        "/app",
        "-v",
        f"{patch.resolve()}:/tmp/variant.patch:ro",
        "-v",
        f"{folder.parent.resolve()}/probe.py:/tmp/probe.py:ro",
        data["image"],
        "-ec",
        (
            'test "$(git rev-parse HEAD)" = "$1"\ngit apply /tmp/variant.patch\n'
            "cp /tmp/probe.py tests/test_ew_probe.py\n"
            "python -m pytest -qs tests/test_ew_probe.py"
        ),
        "evaluation",
        data["state"]["base"],
    ]
    write_json(folder / "command.json", cmd)
    log = folder / "execution.log"
    with log.open("x") as stream:
        try:
            code = subprocess.run(
                cmd, stdout=stream, stderr=subprocess.STDOUT, timeout=100, check=False
            ).returncode
            state = "completed"
        except subprocess.TimeoutExpired:
            code = None
            state = "timeout"
    text = log.read_text()
    event, status, _ = select_probe_event(
        {"arms": parse_graft_observations(text), "status": state, "returncode": code}
    )
    trace = assess_delivery(text, status, event, requirements)
    write_json(folder / "trace.json", trace)
    return {
        "sha256": sha256(patch.read_bytes()).hexdigest(),
        "code": code,
        "status": status,
        "event": event,
        "reached": trace["reached"],
        "issues": trace["issues"],
    }


def evaluate(args):
    run = args.panel / args.key
    choice = read_json(run / "choices.json")[args.rank - 1]
    assert choice["rank"] == args.rank and 1 <= args.rank <= 10
    frozen = read_json(args.original / args.key / "choices.json")[args.rank - 1]
    for field in ("host", "donor", "keep", "control", "variant", "read"):
        assert frozen[field] == choice[field], field
    assert frozen.get("support") == choice.get("support")
    for label in (
        choice["host"],
        choice["donor"],
        *([choice["support"]] if "support" in choice else []),
    ):
        texts = [
            next(p["text"] for p in read_json(r / "uses.json") if p["label"] == label)
            for r in (run, args.original / args.key)
        ]
        assert texts[0] == texts[1]
    requirements = trace_requirements(choice["path"])
    reply = read_json(args.wave / args.key / "parsed.json")
    destination = "/app/tests/test_ew_probe.py"
    probe = wrap_stage3_atomic_test(
        instrument_rows(reply, destination, requirements),
        slot_dest=destination,
        slot_cmd="pytest",
        check_submission=True,
    )
    out = args.out
    out.mkdir()
    write_json(
        out / "inputs.json",
        {"choice": choice, "requirements": requirements, "reply": reply},
    )
    assert probe["ok"], probe
    (out / "probe.py").write_text(probe["code"])
    case, trial, _ = dict(jobs())[args.key]
    data = read(trial)
    delivered = Path(case["patch"])
    assert delivered.read_bytes() == Path(data["case"]["patch"]).read_bytes()
    runs = {}
    for name, patch in (
        ("D0", delivered),
        ("D", delivered),
        ("R0", TASKS / case["task"] / "solution/solution.patch"),
        ("R", TASKS / case["task"] / "solution/solution.patch"),
    ):
        runs[name] = execute(out / name, patch, data, requirements)
        print(name, runs[name]["status"], runs[name]["reached"], runs[name]["issues"])
    stable = {
        side: runs[side] == runs[side + "0"]
        and read_json(out / side / "trace.json")
        == read_json(out / (side + "0") / "trace.json")
        for side in ("D", "R")
    }
    write_json(
        out / "summary.json", {"runs": runs, "stable": stable, "observation_only": True}
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("original", "wave", "panel", "out"):
        parser.add_argument(field, type=Path)
    parser.add_argument("key")
    parser.add_argument("rank", type=int)
    evaluate(parser.parse_args())
