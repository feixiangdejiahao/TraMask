"""Same submissions and initial panel. Change the static analysis domain only."""

import gzip
import json
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import program_workspace
from eviweave.path_selection import select


def run(job):
    key, catalog, old, out = job
    with gzip.open(catalog / key / "catalog.pkl.gz", "rb") as stream:
        ws, programs, sites, prior, issue, interfaces = pickle.load(stream)
    # The previous catalog pre-dates the extraction changes. Both arms use
    # this one recovery. Report material drift separately.
    same = read_json(old / "workspace.json") == json.loads(json.dumps(ws))
    assert read_json(old / "stats.json")["key"] == key
    stats = {"same_panel": same}
    for stage in ("initial", "expanded"):
        start = time.monotonic()
        w = ws if stage == "initial" else program_workspace(ws, programs, sites)
        issues = []
        rows = select(
            w,
            programs,
            sites,
            prior,
            issue,
            interfaces,
            observed={},
            issues=issues,
        )
        assert len(rows) <= 10
        stats[stage] = {
            "seconds": time.monotonic() - start,
            "n": len(rows),
            "uses": len(w["indices"]) + len(w["neighbors"]),
        }
        write_json(out / key / (stage + ".json"), rows)
        write_json(out / key / (stage + "_issues.json"), issues)
    write_json(out / key / "uses.json", w["uses"])
    return key, stats


def main(catalog, panels, out):
    keys = read_json(catalog / "times.json")
    directories = read_json(panels / "inputs.json")["cases"]
    out.mkdir()
    jobs = [(k, catalog, Path(directories[k]), out) for k in keys]
    with ProcessPoolExecutor(8) as workers:
        summary = dict(workers.map(run, jobs))
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
