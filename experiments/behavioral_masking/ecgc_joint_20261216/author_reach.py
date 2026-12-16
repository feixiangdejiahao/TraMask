"""Compare author-placed execution marks on repeated delivered runs only."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.path_trace import assess, assess_delivery
from eviweave.probe import named_rows
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_order_20261216.agenda import assigned
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import identity


def capture(obs, gated, required):
    output = Path(obs["output"]).read_text(errors="replace") if obs["output"] else ""
    if required is not None:
        return assess_delivery(output, obs["status"], obs["event"], required)
    parse, rows = named_rows(obs["event"])
    trace = assess(output, rows, gated=gated)
    if obs["status"] != "ok" or parse != "ok":
        trace["issues"].append(f"{obs['status']}/{parse}")
        trace["strength"] = "partial" if trace["points"] else "none"
    return trace


def collect(out, *waves, events=False):
    results = []
    out.mkdir()
    for job, d in assigned(waves).values():
        row = job["row"]
        required = row["requirements"] if events else None
        gated = required["gated"] if events else row["gated"]
        sid, rank, rep, arm = job["sid"], row["rank"], row["rep"], identity(row)
        trial = read_json(d / "trial.json")
        report = {
            "case": sid,
            "rank": rank,
            "repeat": rep,
            "arm": arm,
            "gated": gated,
            "http": read_json(d / "http.json")["status"],
            "strength": "none",
            "stable": False,
            "issues": trial["reason"],
            "source": str(d),
        }
        if events:
            report.update(process_ok=False, reached=False)
        if trial["ok"]:
            obs = read_json(
                d / "run" / sid / f"P{rank}" / str(rep) / arm / "observation.json"
            )
            traces = {side: capture(obs[side], gated, required) for side in ("D0", "D")}
            write_json(out / sid / arm / "trace.json", traces)
            report["stable"] = bool(traces["D0"]["points"]) and typed_equal(
                traces["D0"], traces["D"]
            )
            report["issues"] = ",".join(
                sorted({s for t in traces.values() for s in t["issues"]})
            )
            if report["stable"]:
                report["strength"] = traces["D"]["strength"]
            elif any(t["points"] for t in traces.values()):
                report["strength"] = "unstable"
            if events:
                report["process_ok"] = all(obs[side]["native_ok"] for side in traces)
                report["reached"] = report["stable"] and traces["D"]["reached"]
        results.append(report)
    save(out / "reach.tsv", results)
    summary = {
        "total": len(results),
        "by_strength": Counter(x["strength"] for x in results),
    }
    if events:
        summary.update(
            process_ok=sum(x["process_ok"] for x in results),
            reached=sum(x["reached"] for x in results),
            process_ok_unconfirmed=sum(
                x["process_ok"] and not x["reached"] for x in results
            ),
            observation_only=True,
        )
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("waves", nargs="+", type=Path)
    parser.add_argument(
        "--events", action="store_true", help="Check frozen execution obligations"
    )
    args = parser.parse_args()
    collect(args.out, *args.waves, events=args.events)
