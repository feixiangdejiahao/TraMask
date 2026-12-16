"""Replay the frozen manifests and retain the directed domain before each choice."""

import argparse
import gzip
import json
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from sys import monitoring
from time import monotonic

from eviweave.artifacts import read_json
from eviweave.condition_selection import choose
from eviweave.material_combinations import select_combinations, write_combinations
from eviweave.operation_contexts import operation_sites
from eviweave.uniform_material_selection import rank_uniform_materials

BASE = Path("results/behavioral_masking/20261214_construct_review_argument_slots_r01")


def save(path, obj):
    with gzip.open(path, "xb", compresslevel=1) as stream:
        pickle.dump(obj, stream, protocol=5)


def capture(sid, manifest, out):
    start = monotonic()
    dest = out / sid
    dest.mkdir()
    data, views = {}, []

    def record(code, offset, result):
        f = sys._getframe(1).f_locals
        if code == rank_uniform_materials.__code__:
            if f["relation_unit"] == "context_pair":
                view = {
                    k: f[k]
                    for k in (
                        "pairs",
                        "pair_relations",
                        "pair_frames",
                        "candidates",
                        "candidate_cells",
                        "program_cells",
                        "atom_receipts",
                    )
                }
                view.update(
                    ids=[p["id"] for p in f["programs"]],
                    values=result["atom_table"],
                    choices=result["choices"],
                )
                save(dest / f"view{len(views)}.pkl.gz", view)
                views.append(result["summary"])
        elif code == choose.__code__:
            data["initial"] = list(result)
        else:
            for key in (
                "material",
                "links",
                "prior",
                "selected",
                "new_links",
                "issue",
                "patch",
            ):
                data[key] = f[key]
            data["sites"] = [operation_sites(p) for p in f["profiles"]]
            data["qualified"] = f["native"]["condition_domain"]["qualified"]
            save(dest / "pool.pkl.gz", data)

    monitoring.use_tool_id(3, "combination_pool")
    monitoring.register_callback(3, monitoring.events.PY_RETURN, record)
    codes = [
        fn.__code__ for fn in (rank_uniform_materials, choose, select_combinations)
    ]
    for code in codes:
        monitoring.set_local_events(3, code, monitoring.events.PY_RETURN)
    try:
        write_combinations(Path(manifest), dest / "selection")
    finally:
        for code in codes:
            monitoring.set_local_events(3, code, 0)
        monitoring.register_callback(3, monitoring.events.PY_RETURN, None)
        monitoring.free_tool_id(3)
    old = BASE / sid / "selection"
    new = dest / "selection"
    metrics = dict(
        sid=sid,
        views=views,
        wall_s=monotonic() - start,
        same_choices=read_json(old / "choices.json") == read_json(new / "choices.json"),
        before=read_json(old / "summary.json")["candidates"],
        after=read_json(new / "summary.json")["candidates"],
        qualified=len(data["qualified"]),
        links=len(data["links"]),
        prior=len(data["prior"]),
        completion=len(data["new_links"]),
    )
    (dest / "metrics.json").write_text(json.dumps(metrics, indent=2))
    return sid, len(views), metrics["same_choices"], metrics["before"], metrics["after"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--cases", nargs="+")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    jobs = {
        p.parent.name: read_json(p)
        for p in BASE.glob("S*/timings.json")
        if args.cases is None or p.parent.name in args.cases
    }
    queue = sorted(
        jobs,
        key=lambda s: jobs[s]["inclusive"]["write_combinations"]["wall_s"],
        reverse=True,
    )
    with ProcessPoolExecutor(
        max_workers=args.workers, max_tasks_per_child=1
    ) as workers:
        futures = [
            workers.submit(capture, s, jobs[s]["manifest"], args.out) for s in queue
        ]
        for future in as_completed(futures):
            print(*future.result(), flush=True)
