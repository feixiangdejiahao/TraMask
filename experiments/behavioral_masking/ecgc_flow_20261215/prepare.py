"""Project only input data. Freeze the exact requests before external inference."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.input_bindings import input_bindings
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.observation_gaps import (
    CONTRACT,
    contract_input,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import panel


def materials(folder, sid):
    src = read_json(folder / "inputs.json")
    cfg = Path(src["panel"])
    pool = read(Path(read_json(cfg / "sources.json")[sid]) / "pool.pkl.gz")
    programs = pool["material"]
    ws = panel(
        programs,
        pool["sites"],
        pool["links"],
        pool["selected"],
        pool["issue"],
        pool["patch"],
    )
    source = Path(read_json(cfg / "batch.json")["manifests"])
    manifest = Path(read_json(source / sid / "timings.json")["manifest"])
    obs = Path(src["observed"]) / sid
    for i, uid in read_json(obs / "ids.json").items():
        assert programs[int(i)]["id"] == uid
    observed = {int(k): v for k, v in read_json(obs / "observed.json").items()}
    return pool, ws, manifest, observed


def data(folder, sid):
    pool, ws, manifest, observed = materials(folder, sid)
    programs = pool["material"]
    index = Uses(ws, programs, pool["sites"], pool["prior"], pool["issue"], observed)
    sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
    bindings = input_bindings(index, sources)
    return pool, ws, index, bindings, manifest, observed


def project(job):
    folder, sid = job
    pool, ws, index, bindings, _, _ = data(folder, sid)
    prompt = redact(contract_input(pool["issue"], ws, index, bindings))
    write_json(folder / sid / "workspace.json", ws)
    write_json(folder / sid / "uses.json", ws["uses"])
    write_json(folder / sid / "request.json", dict(system=CONTRACT, prompt=prompt))
    return sid, len(prompt)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("panel", type=Path)
    p.add_argument("observed", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    args.out.mkdir()
    cases = list(read_json(args.panel / "sources.json"))
    write_json(
        args.out / "inputs.json",
        dict(panel=str(args.panel), observed=str(args.observed), cases=cases),
    )
    with ProcessPoolExecutor(10) as pool:
        records = dict(pool.map(project, [(args.out, sid) for sid in cases]))
    print(records)


if __name__ == "__main__":
    main()
