"""Compare planning latency from recorded calls, without a repair or generation run."""

import argparse
from pathlib import Path
from statistics import mean, median

from eviweave import linked_trace, llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_links_20261213.audit import write_table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    DEFAULT,
    SAMPLE,
    inputs,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def measure(path, sid, arm):
    stages = ["trace", "factors", "decisions"] if arm == "base" else ["discover"]
    valid = 0
    requests = []
    seconds = {}
    for stage in [*stages, "design"]:
        p = path / stage
        if stage == "design" and not p.exists():
            assert (path / "failure.json").exists() or all(
                "invalid" in x for x in read_json(path / "selection.json")
            )
            continue
        req = read_json(p / "request.json")
        assert req["model"] == llm.MODEL and not {
            "reasoning_effort",
            "thinking",
        }.intersection(req)
        if stage == "discover":
            _, pieces, hints = inputs(sid)
            system, body = linked_trace.discovery_input(
                *pieces, hints if arm == "links" else {}
            )
            assert [x["content"] for x in req["messages"]] == [system, redact(body)]
        requests.append(read_json(p / "usage.json")["usage"])
        seconds[stage] = read_json(p / "http.json")["seconds"]
    if (path / "selection.json").is_file():
        valid = sum("invalid" not in x for x in read_json(path / "selection.json"))
    first = max(seconds[k] for k in stages)
    chosen = seconds.get("design", 0)
    return {
        "case": sid,
        "arm": arm,
        "calls": len(requests),
        "discover_s": first,
        "design_s": chosen,
        "plan_s": round(first + chosen, 3),
        "plans": valid,
        "first_prompt": sum(r["prompt_tokens"] for r in requests[: len(stages)]),
        "first_cached": sum(
            r["prompt_cache_hit_tokens"] for r in requests[: len(stages)]
        ),
        "first_reasoning": sum(
            r["completion_tokens_details"]["reasoning_tokens"]
            for r in requests[: len(stages)]
        ),
        "prompt": sum(r["prompt_tokens"] for r in requests),
        "reasoning": sum(
            r["completion_tokens_details"]["reasoning_tokens"] for r in requests
        ),
        "tokens": sum(r["total_tokens"] for r in requests),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    data = {}
    for arm in ["base", "plain", "links"]:
        src = DEFAULT if arm == "base" else args.run / arm
        data[arm] = {s: measure(src / s, s, arm) for s in SAMPLE}
    args.out.mkdir(parents=True)
    write_table(
        args.out / "times.tsv", [r for runs in data.values() for r in runs.values()]
    )
    common = [s for s in SAMPLE if all(v[s]["plans"] == 10 for v in data.values())]
    stats = {}
    for arm, rows in data.items():
        stats[arm] = {"all": {}, "all_complete": {}}
        for key, group in (("all", SAMPLE), ("all_complete", common)):
            x = [rows[s] for s in group]
            stats[arm][key] = {
                k: round(mean(r[k] for r in x), 3)
                for k in (
                    "discover_s",
                    "design_s",
                    "plan_s",
                    "first_prompt",
                    "first_cached",
                    "first_reasoning",
                    "prompt",
                    "tokens",
                    "reasoning",
                )
            }
            stats[arm][key].update(
                median_s=median(r["plan_s"] for r in x),
                n=len(x),
                valid=sum(r["plans"] for r in x),
            )
    diffs = [data["plain"][s]["plan_s"] - data["links"][s]["plan_s"] for s in SAMPLE]
    stats["paired_plain_minus_links_s"] = {
        "median": median(diffs),
        "mean": mean(diffs),
        "mean_excluding_largest_saving": mean(sorted(diffs)[:-1]),
        "links_faster": sum(x > 0 for x in diffs),
    }
    write_json(args.out / "summary.json", stats)


if __name__ == "__main__":
    main()
