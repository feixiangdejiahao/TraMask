"""Replay condition coverage, then compare the closure with the same ten positions."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.material_connection_search import material_roles
from eviweave.usage_closure import UsageContext, complete
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    TRIALS,
    cases,
    read,
)

STUDY = ROOT.with_name("20261214_usage_closure")


def prepare(case):
    t = case["trial"]
    d = read(Path(f"{ROOT}_domain_r02") / (t + ".json.gz"))
    programs = d["material"] + read_json(Path(f"{ROOT}_inputs_r07") / (t + ".json"))
    initial = read_json(Path(f"{ROOT}_pilot_r14") / (t + ".json"))
    indices = [(p["a"], p["b"]) for p in initial]
    assert [(programs[a]["id"], programs[b]["id"]) for a, b in indices] == [
        (r["A"], r["B"]) for r in initial
    ]
    snapshot = read(Path(f"{STUDY}_snapshot_r01") / (t + ".json.gz"))
    history = read(TRIALS / case["model"] / (t + ".json.gz"))
    assert snapshot["head"] == history["state"]["base"]
    return programs, indices, d, history, snapshot["files"]


def run(case, out):
    t = case["trial"]
    programs, pairs, d, history, files = prepare(case)
    start = len(programs)
    links = complete(
        programs,
        pairs,
        d["sources"],
        d["issue"],
        d["patch"],
        UsageContext(
            files,
            history["state"]["initial"],
            read_json(Path(f"{STUDY}_citations_r02/papers.json")),
        ),
        excluded=set(material_roles(d["material"])["excluded"]),
    )
    rows = [
        {"rank": n, "a": a, "b": b, "A": programs[a]["id"], "B": programs[b]["id"]}
        for n, (a, b) in enumerate(pairs, 1)
    ]
    assert len(rows) <= 10 and len({r["B"] for r in rows}) == len(rows) == len(
        {frozenset((r["A"], r["B"])) for r in rows}
    )
    write_json(out / (t + ".json"), rows)
    write_json(
        out / (t + ".contexts.json"),
        {
            "links": list(links.values()),
            "extra": {j: programs[j] for _, j in pairs if j >= start},
        },
    )
    return t, len(links)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--workers", type=int, default=20)
    p.add_argument("--trials", nargs="+")
    args = p.parse_args()
    args.out.mkdir()
    with ProcessPoolExecutor(args.workers) as pool:
        futures = [
            pool.submit(run, c, args.out)
            for c in cases()
            if not args.trials or c["trial"] in args.trials
        ]
        for job in as_completed(futures):
            print(*job.result(), flush=True)
