"""Check that cached decisions match the full run, then audit historical IDs."""

import sys
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_intervention_20261215.handoff import (
    RAW,
    measure,
)


def timing(folder):
    cases = read_json(folder / "summary.json")
    times = {k: v["elapsed"] for k, v in cases.items()}
    return {
        "n": len(times),
        "sum_s": round(sum(times.values()), 4),
        "median_s": median(times.values()),
        "slowest": max(times, key=times.get),
        "max_s": max(times.values()),
        "choices": sum(v["choices"] for v in cases.values()),
    }


def verify(raw, dev, external, out):
    cases = read_json(raw / "summary.json")
    assert cases.keys() == read_json(RAW / "summary.json").keys()
    for sid in cases:
        assert read_json(raw / sid / "uses.json") == read_json(RAW / sid / "uses.json")
        top = read_json(raw / sid / "choices.json")
        assert len(top) <= 10 and top == read_json(dev / sid / "choices.json")
    measure(raw, external, out)
    write_json(out / "timing.json", {"prior": timing(RAW), "current": timing(raw)})


if __name__ == "__main__":
    verify(*map(Path, sys.argv[1:]))
