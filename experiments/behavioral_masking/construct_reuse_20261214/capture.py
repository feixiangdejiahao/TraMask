"""Test stream capture with frozen programs, independently of the first-run scores."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import parse_graft_observations, select_probe_event
from research.v6_host_graft_20261206.case_inputs import (
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.exp_runtime import run_in_slot


def invalid_json(folder):
    log = folder / "native_delivered/container/calls/test/output.bin"
    arms = parse_graft_observations(log.read_text(errors="replace"))
    return any(
        str(error).startswith("invalid observation JSON")
        for a in arms.values()
        for error in a["obs_errors"]
    )


def replay(run, program, history, out):
    sid, _, _, folder = program.relative_to(run / "gen/cases").parts[:4]
    raw = program.read_bytes()
    data = {
        "case": sid,
        "run": run.name,
        "slot": folder,
        "program": str(program),
        "sha256": sha256(raw).hexdigest(),
    }
    target = out / run.name / sid / folder
    original = read_json(program.parent / "native_delivered/plan.json")
    slots = {
        s: dict(slot_for(sid, s, history), build_commands=original["build_commands"])
        for s in ("delivered", "reference")
    }
    for key in ("checkpoint", "command", "workdir", "env"):
        assert slots["delivered"][key] == original[key], (sid, key)
    for key, side in (("D0", "delivered"), ("D", "delivered"), ("R", "reference")):
        slot = (
            dict(slots[side], timeout=original["timeout"])
            if key == "D0"
            else slots[side]
        )
        result = run_in_slot(slot, side, raw.decode(), target / key, None)
        event, status, _ = select_probe_event(result)
        if status == "ok" and event == {"outcome": "returned", "value": {"rows": []}}:
            status = "empty_rows"
        data[key] = {"status": status, "event": event}
    write_json(target / "events.json", data)
    return data


def collect(runs, out, workers, all_programs):
    history, _ = load_evaluation_context()
    out.mkdir(parents=True)
    programs = []
    for run in runs:
        items = sorted(
            run.glob("gen/cases/*/agentic_construct/exec/*/exec/*/probe_run.txt")
        )
        assert len(items) == read_json(run / "cost/budget.json")["native_attempts"]
        programs.extend(
            (run, p) for p in items if all_programs or invalid_json(p.parent)
        )
    write_json(out / "programs.json", [str(p) for _, p in programs])
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(replay, r, p, history, out) for r, p in programs]
        for job in as_completed(jobs):
            results.append(job.result())
            if len(results) % 50 == 0:
                print(len(results), flush=True)
    write_json(out / "events.json", sorted(results, key=lambda d: d["program"]))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    cli.add_argument("runs", type=Path, nargs="+")
    cli.add_argument("--all-programs", action="store_true")
    cli.add_argument("--workers", type=int, default=4)
    args = cli.parse_args()
    collect(args.runs, args.out, args.workers, args.all_programs)
