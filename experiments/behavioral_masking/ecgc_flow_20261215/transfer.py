"""Freeze independent requests with actual paths and recorded read witnesses."""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.script_observations import script_observations
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.observation_gaps import (
    TRANSFER,
    transfer_input,
)
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data


def project(job):
    src, sid, dest = job
    pool, ws, index, bindings, manifest, obs = data(src, sid)
    assert ws["indices"] == read_json(src / sid / "workspace.json")["indices"]
    runs = script_observations(manifest, obs, index.programs, indices=ws["indices"])
    prompt = redact(transfer_input(pool["issue"], ws, index, bindings, runs))
    write_json(dest / sid / "request.json", {"system": TRANSFER, "prompt": prompt})
    return sid, len(prompt)


def main(src, dest):
    cfg = read_json(src / "inputs.json")
    dest.mkdir()
    write_json(dest / "inputs.json", dict(cfg, source=str(src)))
    with ProcessPoolExecutor(10) as jobs:
        print(dict(jobs.map(project, [(src, sid, dest) for sid in cfg["cases"]])))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
