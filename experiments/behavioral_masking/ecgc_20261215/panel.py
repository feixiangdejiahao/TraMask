"""Freeze the unseen (no evaluation material) portion of the static search for each submission."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import write_json
from experiments.behavioral_masking.combination_pool_20261215.project import POOL, read
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import (
    ACCEPTANCE,
    DESIGN,
    manifest_panel,
    message,
    panel,
)


def freeze(dest, issue, inputs, system):
    prompt = redact(message(issue, inputs))
    write_json(dest / "workspace.json", inputs)
    write_json(dest / "request.json", {"system": system, "prompt": prompt})
    write_json(dest / "uses.json", inputs["uses"])
    return dest.name, len(inputs["indices"]), len(prompt)


def project(job):
    folder, out, system = job
    sid = folder.name
    pool = read(folder / "pool.pkl.gz")
    inputs = panel(
        pool["material"],
        pool["sites"],
        pool["links"],
        pool["selected"],
        pool["issue"],
        pool["patch"],
    )
    dest = out / sid
    dest.mkdir()
    return freeze(dest, pool["issue"], inputs, system)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--pool", type=Path, default=POOL)
    p.add_argument(
        "--manifest", type=Path, help="ordinary replay manifest for a single delivery"
    )
    p.add_argument("--cases", nargs="+")
    p.add_argument("--acceptance", action="store_true")
    p.add_argument("--recovered", type=Path, help="newly regenerated pool subset")
    args = p.parse_args()
    system = ACCEPTANCE if args.acceptance else DESIGN
    args.out.mkdir()
    if args.manifest:
        issue, inputs, _, _, _, _, unresolved = manifest_panel(args.manifest)
        write_json(args.out / "unresolved.json", unresolved)
        print(*freeze(args.out, issue, inputs, system))
        raise SystemExit
    files = sorted(
        f.parent
        for f in args.pool.glob("S*/pool.pkl.gz")
        if not args.cases or f.parent.name in args.cases
    )
    if args.recovered:
        rooms = {d.name: d for d in files}
        for file in args.recovered.glob("S*/pool.pkl.gz"):
            if file.parent.name in rooms:
                rooms[file.parent.name] = file.parent
        files = list(rooms.values())
    write_json(args.out / "sources.json", {f.name: str(f) for f in files})
    with ProcessPoolExecutor(4) as workers:
        for result in workers.map(project, [(d, args.out, system) for d in files]):
            print(*result, flush=True)
