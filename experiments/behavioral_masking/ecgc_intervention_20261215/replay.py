"""Time the public ranking entry from raw manifests, with inference disabled."""

import sys
import time
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path

import eviweave.combination_guidance as cg
from eviweave.artifacts import read_json, write_json


def measure(job, *, save_materials=True):
    out, folder, sid = job
    manifest = Path(read_json(folder / sid / "timings.json")["manifest"])
    stats = {"question": False, "prompt": 0}

    def timed(fn):
        def call(*args, **kwargs):
            start = time.perf_counter()
            result = fn(*args, **kwargs)
            stats[fn.__name__] = round(time.perf_counter() - start, 4)
            return result

        return call

    def capture(system, prompt):
        stats["question"] = True
        stats["prompt"] = len(prompt)
        stats["system_sha256"] = sha256(system.encode()).hexdigest()
        stats["prompt_sha256"] = sha256(prompt.encode()).hexdigest()
        if save_materials:
            write_json(out / sid / "request.json", {"system": system, "prompt": prompt})
        return {"abstain": "dry run without inference"}

    orig = {
        k: getattr(cg, k)
        for k in (
            "recover_materials",
            "validation_domain",
            "validation_candidates",
            "panel",
            "observed_uses",
        )
    }
    for k, fn in orig.items():
        setattr(cg, k, timed(fn))
    start = time.perf_counter()
    try:
        result = cg.rank_manifest(manifest, ask=capture)
    finally:
        for k, fn in orig.items():
            setattr(cg, k, fn)
    stats["elapsed"] = round(time.perf_counter() - start, 4)
    slots = result["choices"]
    choices = [row for row in slots if "invalid" not in row]
    rejected = [row for row in slots if "invalid" in row]
    stats.update(
        slots=len(slots),
        choices=len(choices),
        invalid=len(rejected),
        abstained=sum(row["invalid"] == "abstained" for row in rejected),
    )
    if save_materials:
        write_json(out / sid / "uses.json", result["uses"])
        write_json(out / sid / "unresolved.json", result["unresolved"])
    write_json(out / sid / "rejected.json", rejected)
    write_json(out / sid / "choices.json", choices)
    write_json(out / sid / "timing.json", stats)
    print(sid, stats["elapsed"], flush=True)
    return sid, stats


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
                        cases,
                        key=lambda sid: read_json(folder / sid / "timings.json")[
                            "inclusive"
                        ]["recover_materials"]["wall_s"],
                        reverse=True,
                    )
                ],
            )
        )
    write_json(out / "summary.json", rows)
