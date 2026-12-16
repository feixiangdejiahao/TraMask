"""Recompute static paths on the two frozen, pre-filtered external input batches."""

import gzip
import pickle
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.consumption import consumption_paths
from eviweave.exit_windows import exit_windows
from eviweave.observation_gaps import HOSTS
from eviweave.path_selection import select

ROOT = Path("results/behavioral_masking")


def measure(job):
    sid, folder = job
    with gzip.open(Path(folder) / "inputs.pkl.gz", "rb") as stream:
        ws, programs, sites, prior, issue, sources = pickle.load(stream)
    issues, study = [], {}
    choices = select(
        ws,
        programs,
        sites,
        prior,
        issue,
        sources,
        observed={},
        issues=issues,
        study=study,
    )
    index = Uses(ws, programs, sites, prior, issue, {})
    summary = Counter(links=0, multi=0, direct=0, derived=0, state=0)
    uses = {
        label: summary.copy()
        for label, use in index.uses.items()
        if label.startswith("U") and use["kind"] in HOSTS
    }
    for path in consumption_paths(index):
        label = path.calls[0][0]
        if label in uses:
            uses[label]["links"] += 1
            uses[label]["multi"] += len(path.slots) > 1
            uses[label].update(path.kinds)
    # An edge may occur in several paths. Count edge occurrences and paths
    # separately, using the same validation hosts as the local profile.
    for counts in uses.values():
        summary.update(counts)
    summary.update(
        hosts=len(uses),
        exit_windows=sum(1 for _ in exit_windows(index)),
        candidates=study["raw"],
        distinct=len(study["program"]),
        choices=len(choices),
        chosen_exits=sum(r["path"]["slot"] == "exit_read" for r in choices),
        issues=len(issues),
    )
    return sid, choices, uses, issues, summary


def main(out):
    # hybrid.py applied the exclusions before writing these case maps.
    cases = {}
    for version in ("r03", "r04"):
        batch = ROOT / f"20261215_ecgc_all_hybrid_{version}" / "batch.json"
        cases.update(read_json(batch)["cases"])
    assert len(cases) == 333
    with ProcessPoolExecutor(max_workers=6) as workers:
        results = list(workers.map(measure, cases.items()))
    out.mkdir()
    write_json(out / "inputs.json", {"cases": cases})
    rows, totals = {}, Counter()
    for sid, choices, uses, issues, summary in results:
        write_json(out / sid / "choices.json", choices)
        write_json(out / sid / "uses.json", uses)
        write_json(out / sid / "issues.json", issues)
        rows[sid] = summary
        totals.update(summary)
    write_json(out / "summary.json", rows)
    print(len(rows), totals)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
