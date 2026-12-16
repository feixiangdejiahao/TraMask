"""Time the public ranking entry from raw manifests, with inference disabled."""

import sys
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_intervention_20261215.replay import (
    measure as replay,
)

measure = partial(replay, save_materials=False)


if __name__ == "__main__":
    panel, out = map(Path, sys.argv[1:])
    out.mkdir()
    folder = Path(read_json(panel / "batch.json")["manifests"])
    cases = list(read_json(panel / "sources.json"))
    assert len(cases) == 36
    with ProcessPoolExecutor(max_workers=12) as workers:
        rows = dict(
            workers.map(
                measure,
                [
                    (out, folder, sid)
                    for sid in sorted(
                        cases, key=lambda sid: sid == "S020", reverse=True
                    )
                ],
            )
        )
    write_json(out / "summary.json", rows)
