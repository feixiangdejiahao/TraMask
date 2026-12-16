"""Ablate pair links, then replace the workspace with the earlier material selection."""

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from eviweave.path_selection import select
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs
from experiments.behavioral_masking.ecgc_paths_20261216.changes import signature
from experiments.behavioral_masking.ecgc_paths_20261216.domain import inputs as archived


def one(job):
    sid, stats, base, out = job
    ext = stats["external"]
    current = read_json(base / sid / "choices.json")
    selected = list(map(signature, current))
    pool = read_json(base / sid / "program.json")
    rows = []
    for alt, load in (("omit_prior", inputs), ("prior_workspace", archived)):
        args, manifest, obs = load(sid, ext)
        if alt == "omit_prior":
            args = (*args[:3], [], *args[4:])
        study = {}
        actual = select(
            *args,
            observed=obs,
            issues=[],
            study=study,
            callback_check=CallbackCheck(manifest),
        )
        write_json(out / alt / sid / "choices.json", actual)
        write_json(out / alt / sid / "uses.json", args[0]["uses"])
        changed = list(map(signature, actual))
        rows.append(
            {
                "sid": sid,
                "split": "external" if ext else "dev",
                "arm": alt,
                "raw": study["raw"],
                "unique": len(study["program"]),
                "n": len(actual),
                "any": int(bool(actual)),
                "base_n": len(current),
                "base_any": int(bool(current)),
                "delta_raw": int(study["raw"] != stats["candidates"]),
                "delta_unique": int(len(study["program"]) != len(pool)),
                "delta_instructions": int(selected != changed),
                "base_linked": sum(bool(c["path"]["context_flows"]) for c in pool),
                "base_links_selected": sum(
                    bool(c["path"]["context_flows"]) for c in current
                ),
            }
        )
    return rows


if __name__ == "__main__":
    base, out = map(Path, sys.argv[1:])
    out.mkdir()
    with ProcessPoolExecutor(6) as pool:
        rows = [
            r
            for batch in pool.map(
                one,
                [
                    (key, v, base, out)
                    for key, v in read_json(base / "summary.json").items()
                ],
            )
            for r in batch
        ]
    save(out / "changes.tsv", rows)
    summary = {}
    for r in rows:
        group = r["split"] + "_" + r["arm"]
        summary.setdefault(group, Counter()).update(
            {k: v for k, v in r.items() if isinstance(v, int)}
        )
    write_json(out / "summary.json", summary)
    print(summary)
