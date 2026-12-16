"""Replay the remaining trials without consulting any benchmark outcomes."""

import argparse
import subprocess
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import read_json
from eviweave.context_material import load_grounded_evidence
from eviweave.grounded_uses import uses
from eviweave.material_combinations import (
    search_combinations,
    write_combination_evidence,
)
from eviweave.slice_behavior import write_behavior_graph
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TASKS,
    TRIALS,
    read,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.observation_ranking_20261214.static import recover
from experiments.behavioral_masking.usage_closure_20261214.pilot import STUDY
from experiments.behavioral_masking.usage_closure_20261214.run import run
from experiments.behavioral_masking.usage_closure_20261214.snapshot import collect


def cohort():
    excluded = {
        p.name.removesuffix(".json.gz")
        for p in Path(f"{STUDY}_snapshot_r01").glob("*.json.gz")
    }
    original = read_json(TRIALS / "trials.json")
    known_tasks = {c["task"] for c in original if c["trial"] in excluded}
    cases = [
        {**c, "new_task": int(c["task"] not in known_tasks)}
        for c in original
        if c["trial"] not in excluded
    ]
    assert len(original) == 265 and len(excluded) == 93
    assert len({c["trial"] for c in cases}) == len(cases) == 172
    return sorted(
        cases,
        key=lambda c: -(TRIALS / c["model"] / (c["trial"] + ".json.gz")).stat().st_size,
    )


def snapshot(case, args):
    row = {k: case[k] for k in ("trial", "model", "task")}
    row.update(files=None, bytes=None, decode_errors=None)
    started = perf_counter()
    try:
        trial, n, size, errors = collect((case, args.out))
    except subprocess.CalledProcessError as exc:
        row["process_failure"] = f"Docker exit {exc.returncode}"
    except subprocess.TimeoutExpired as exc:
        row["process_failure"] = f"Docker timeout {exc.timeout}s"
    else:
        assert trial == case["trial"]
        row.update(files=n, bytes=size, decode_errors=errors, process_failure="")
    row["seconds"] = round(perf_counter() - started, 3)
    return row


def compare(case, args):
    """Run the same production selector twice, changing only the usage context."""
    t = case["trial"]
    local = run(case, args)
    local["new_task"] = case["new_task"]
    current = args.out / case["model"] / t
    control = args.out / "control" / case["model"] / t
    control.mkdir(parents=True)
    data = read(TRIALS / case["model"] / (t + ".json.gz"))
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    patch = Path(case["patch"]).read_bytes().decode()
    agent, stock, sources, submitted, _ = recover(data)
    started = perf_counter()
    previous = search_combinations(
        agent,
        stock,
        sources,
        submitted,
        [],
        issue,
        patch,
        control,
        actions=data["actions"],
    )
    local["control_search_s"] = round(perf_counter() - started, 3)
    write_combination_evidence(control, previous)
    write_behavior_graph(control / "unresolved.json.gz", previous["unresolved"])
    evidence = load_grounded_evidence(control, issue)
    text = uses(evidence["pairs"], evidence["relations"])
    (control / "uses.txt").write_text(text)
    before = [(p["A"], p["B"]) for p in previous["choices"]]
    after = [(p["A"], p["B"]) for p in read_json(current / "choices.json")]
    assert len(before) <= 10
    assert (
        len({b for _, b in before})
        == len({frozenset(x) for x in before})
        == len(before)
    )
    old = {i for row in before for i in row}
    new = {i for row in after for i in row}
    local.update(
        control_pairs=len(before),
        control_programs=len(old),
        control_uses_bytes=len(text.encode()),
        changed=int(before != after),
        added=len(set(after) - set(before)),
        removed=len(set(before) - set(after)),
        gained_programs=len(new - old),
        lost_programs=len(old - new),
    )
    return local


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["snapshot", "compare"])
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--snapshots", type=Path, default=Path(f"{STUDY}_transfer_snapshot_r01/data")
    )
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument(
        "--trial", action="append", help="Replay an explicit trial ID, repeatable."
    )
    parser.set_defaults(
        original_pool=False, citations=None, typescript=None, comparison=None
    )
    args = parser.parse_args()
    cases = cohort()
    if args.trial:
        by_id = {c["trial"]: c for c in cases}
        cases = [by_id[t] for t in dict.fromkeys(args.trial)]
    args.out.mkdir()
    rows = []
    failures = []
    action = snapshot if args.mode == "snapshot" else compare
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = {pool.submit(action, c, args): c["trial"] for c in cases}
        for job in as_completed(jobs):
            if error := job.exception():
                (args.out / (jobs[job] + ".error.txt")).write_text(
                    "".join(traceback.format_exception(error))
                )
                failures.append(error)
                continue
            result = job.result()
            rows.append(result)
            print(
                len(rows),
                result["trial"],
                result["process_failure"] if action is snapshot else result["links"],
                flush=True,
            )
    if rows:
        save(args.out / "audit.tsv", sorted(rows, key=lambda row: row["trial"]))
    if failures:
        raise failures[0]
