"""Report alignment and rendering counts, without publishing stdout content."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import sys

from eviweave.artifacts import read_json as read, write_json as save
from eviweave.script_observations import script_observations
from eviweave.observation_frontier import rendered_reads, frontier
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data

FLOW = Path("results/behavioral_masking/20261215_ecgc_flow_input_r01")


def check(sid):
    _, ws, index, _, manifest, observed = data(FLOW, sid)
    runs = script_observations(
        manifest, observed, index.programs, indices=ws["indices"]
    )
    rendered = rendered_reads(index, runs)
    rows = frontier(index, rendered)
    reasons = Counter()
    stats = Counter(
        bracket=0,
        multi_line=0,
        matches=0,
        runs=sum(map(len, runs.values())),
        sites=len(rendered),
        changing_sites=sum(r["changes_within_run"] for r in rendered),
        joint_changes=sum("joint rendering varies" in t for t in rows),
        labelled=sum("[labelled" in t for t in rows),
    )
    for history in runs.values():
        for run in history:
            if run["reason"]:
                reasons[run["reason"]] += 1
            stats["matched_runs"] += bool(run["observations"])
            for obs in run["observations"]:
                stats["matches"] += 1
                stats["bracket"] += obs["value_text"].strip() in ("[", "{")
                stats["multi_line"] += "\n" in obs["value_text"]
    return sid, dict(stats=stats, reasons=reasons, sites=rendered)


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir()
    with ProcessPoolExecutor(8) as jobs:
        results = dict(jobs.map(check, read(FLOW / "inputs.json")["cases"]))
    save(out / "cases.json", results)
    summary = {"stats": Counter(), "reasons": Counter()}
    for r in results.values():
        for name, counts in summary.items():
            counts.update(r[name])
    save(out / "summary.json", summary)
    print(summary)
