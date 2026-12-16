"""Compare the original panel with complete validation uses and callback donors.

All input and observation indices refer to the original recovered catalog. Only
program analysis is rerun. No issue-specific filters or historical edits enter.
"""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import program_workspace
from eviweave.consumer_context import interface_sources
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data


def measure(job):
    sid, out = job
    pool, ws, _, _, manifest, observed = data(FLOW, sid)
    programs, sites = pool["material"], pool["sites"]
    sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
    result = {}
    for key in ("panel", "expanded"):
        start = perf_counter()
        current = ws if key == "panel" else program_workspace(ws, programs, sites)
        issues, study = [], {}
        choices = select(
            current,
            programs,
            sites,
            pool["prior"],
            pool["issue"],
            sources,
            issues=issues,
            observed=observed,
            study=study,
        )
        result[key] = {
            "seconds": round(perf_counter() - start, 6),
            "hosts": len(current["indices"]),
            "clients": len(current["neighbors"]),
            "calls": sum(
                len(sites[i]["sites"])
                for i in current["indices"] + current["neighbors"]
            ),
            "candidates": study["raw"],
            "distinct": len(study["program"]),
            "choices": len(choices),
            "issues": len(issues),
        }
        base = out / sid
        write_json(base / ("panel.json" if key == "panel" else "choices.json"), choices)
        write_json(base / f"{key}_issues.json", issues)

    old_labels = {
        i: u["label"] for i, u in zip(ws["indices"] + ws["neighbors"], ws["uses"])
    }
    uses = [
        {
            "index": i,
            "label": u["label"],
            "original": old_labels.get(i),
            "id": u["id"],
            "path": u["path"],
            "name": u["name"],
            "kind": u["kind"],
        }
        for i, u in zip(current["indices"] + current["neighbors"], current["uses"])
    ]
    write_json(base / "uses.json", uses)
    write_json(
        base / "candidates.json",
        [
            {
                "host": c["host"],
                "donor": c["donor"],
                "slot": c["path"]["slot"],
                "control": c["control"],
                "variant": c["variant"],
                "read": c["read"],
            }
            for c in study["program"]
        ],
    )
    write_json(base / "profile.json", result)
    return sid, result


def main(out):
    out.mkdir()
    with ProcessPoolExecutor(6) as workers:
        results = dict(
            workers.map(
                measure,
                [(sid, out) for sid in read_json(FLOW / "inputs.json")["cases"]],
            )
        )
    write_json(out / "summary.json", results)
    for mode in ("panel", "expanded"):
        print(
            mode,
            {
                k: sum(case[mode][k] for case in results.values())
                for k in next(iter(results.values()))[mode]
            },
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
