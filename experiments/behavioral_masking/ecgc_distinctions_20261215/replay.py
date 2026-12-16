"""Reconstruct all public inputs and verify static or single-proposal rankings."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import monotonic

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import rank_manifest
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def recover(job):
    sid, manifest, source, panel, ranking, out = job
    started = monotonic()
    calls = []

    def ask(system, evidence):
        text = (system + "\n\n" + redact(evidence)).encode()
        key = sha256(text).hexdigest()[:9]
        folder = source / key
        assert (folder / "input.txt").read_bytes() == text
        calls.append(key)
        return read_json(folder / "proposals.json")

    delivery = rank_manifest(manifest, ask if source is not None else None)
    assert len(calls) <= int(source is not None)
    choices = delivery["choices"]
    assert [v["rank"] for v in choices] == list(range(1, len(choices) + 1)) and len(
        choices
    ) <= 10
    write_json(out / sid / "delivery.json", delivery)
    delivery = read_json(out / sid / "delivery.json")
    # The comparison takes place after the full ranking, without accessing grades.
    result = {
        "sid": sid,
        "request": calls[0] if calls else None,
        "slots": len(choices),
        "seconds": round(monotonic() - started, 3),
        "uses_equal": delivery["uses"] == read_json(panel / sid / "uses.json"),
        "ranking_equal": delivery["choices"]
        == read_json(ranking / sid / "choices.json"),
    }
    print(result, flush=True)
    return result


def main(panel, ranking, blind, out, workers):
    out.mkdir()
    start = monotonic()
    source = Path(read_json(panel / "batch.json")["manifests"])
    jobs = [
        (
            sid,
            Path(read_json(source / sid / "timings.json")["manifest"]),
            blind,
            panel,
            ranking,
            out,
        )
        for sid in read_json(panel / "sources.json")
    ]
    with ProcessPoolExecutor(workers) as pool:
        rows = list(pool.map(recover, jobs))
    summary = {
        "seconds": round(monotonic() - start, 3),
        "workers": workers,
        "cases": len(rows),
        "slots": sum(r["slots"] for r in rows),
        "matched": sum(r["uses_equal"] and r["ranking_equal"] for r in rows),
        "median_seconds": median(r["seconds"] for r in rows),
        "rows": rows,
    }
    write_json(out / "summary.json", summary)
    assert summary["matched"] == len(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--blind", type=Path)
    for key in ("panel", "ranking", "out"):
        p.add_argument(key, type=Path)
    p.add_argument("--workers", type=int, default=8)
    main(**vars(p.parse_args()))
