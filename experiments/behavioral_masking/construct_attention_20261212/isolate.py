"""Two manual follow-up checks, excluded from the original sketch scores."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import write_json
from experiments.behavioral_masking.construct_attention_20261212.controls import (
    edit,
    run,
)

SOURCE = Path("results/behavioral_masking/20261212_construct_sketch_execution_n17_r01")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    jobs = []
    for sid, name, old, revised in [
        ("S015", "P06", "syntax.fork()", "syntax.fork({})"),
        (
            "S045",
            "P10",
            "completed = list(r.batch_as_completed(inputs))",
            "completed = None",
        ),
    ]:
        original = SOURCE / sid / name
        test = out / sid / name / "probe_run.txt"
        test.parent.mkdir(parents=True)
        test.write_text(edit((original / "probe_run.txt").read_text(), old, revised))
        jobs.extend(
            (sid, name, side, original / side / "plan.json", test)
            for side in ("D", "R")
        )
    with ThreadPoolExecutor(max_workers=4) as pool:
        write_json(out / "observations.json", list(pool.map(run, jobs)))


if __name__ == "__main__":
    main()
