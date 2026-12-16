"""Check each paid request against the source and bind masked proposal judgments."""

import argparse
from pathlib import Path
from random import Random
from statistics import mean, median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.top10_combinations_20261213.audit import REVIEW
from experiments.behavioral_masking.top10_combinations_20261213.direct import variants
from experiments.behavioral_masking.top10_combinations_20261213.paired import requests
from experiments.behavioral_masking.top10_combinations_20261213.views import arm_labels


def cost(path, source, prompt):
    req = read_json(source / "trace/request.json")
    for m, t in zip(req["messages"], prompt, strict=True):
        m["content"] = t
    if read_json(path / "request.json") != req:
        raise ValueError(f"{path}: input or effort mismatch")
    usage = read_json(path / "usage.json")["usage"]
    reasoning = usage["completion_tokens_details"]["reasoning_tokens"]
    return {
        "n": len(read_json(path / "parsed.json")["uses"]),
        "prompt": usage["prompt_tokens"],
        "cached": usage["prompt_cache_hit_tokens"],
        "reasoning": reasoning,
        "output": usage["completion_tokens"] - reasoning,
        "total": usage["total_tokens"],
        "seconds": read_json(path / "http.json")["seconds"],
    }


def compare(run, out):
    info = read_json(run / "protocol.json")
    source = Path(info["source"]) / "plan/cases"
    inventory = read_json(run / "inventory.json")
    calls = {}
    for job in read_rows(run / "requests.tsv"):
        sid, arm = job["case"], job["arm"]
        if job["error"]:
            raise ValueError(job)
        prompt = requests(source / sid, inventory[sid]["choices"])[arm]
        calls[sid, arm] = {**job, **cost(run / sid / arm, source / sid, prompt)}
    table(out / "trace.tsv", list(calls.values()))
    families = {
        g["family"]: g
        for g in read_rows(out / "families.tsv")
        if g["case"] in info["cases"]
    }
    scores = []
    for r in read_rows(REVIEW / "proposals.tsv"):
        g = families.pop(r["family"])
        sid = g["case"]
        labels = arm_labels(sid)
        ranks = {arm: int(r[k]) for k, arm in labels.items()}
        for arm, i in ranks.items():
            if not 0 <= i <= calls[sid, arm]["n"]:
                raise ValueError(r)
        scores.append(
            {
                "case": sid,
                "family": r["family"],
                "level": g["level"],
                "X_arm": labels["X"],
                **ranks,
                "why": r["why"],
            }
        )
    if families:
        raise ValueError(families)
    table(out / "proposals.tsv", scores)
    summary = {}
    for metric in ["n", "prompt", "cached", "reasoning", "output", "total", "seconds"]:
        a, b = (
            [calls[sid, k][metric] for sid in info["cases"]] for k in ("open", "menu")
        )
        diff = [y - x for x, y in zip(a, b, strict=True)]
        rng = Random(20261213)
        sample = sorted(mean(rng.choices(diff, k=len(diff))) for _ in range(10000))
        summary[metric] = {
            "open": mean(a),
            "menu": mean(b),
            "delta": mean(diff),
            "median_delta": median(diff),
            "lower": sum(d < 0 for d in diff),
            "paired_95": [sample[249], sample[9749]],
        }
    for key in ["family", "case"]:
        common = {r[key] for r in scores}
        x, y = ({r[key] for r in scores if r[arm]} for arm in ("open", "menu"))
        summary[key] = {
            "n": len(common),
            "open": len(x),
            "menu": len(y),
            "both": sorted(x & y),
            "open_only": sorted(x - y),
            "menu_only": sorted(y - x),
        }
    write_json(out / "trace.json", summary)


def direct(run, out, distinct):
    info = read_json(run / "protocol.json")
    source = Path(info["source"]) / "plan/cases"
    calls = []
    labels = {
        (r["repeat"], r["case"], r["arm"]): r
        for r in read_rows(REVIEW / "direct.tsv")
        if r["run"] == run.name
    }
    for r in read_rows(run / "requests.tsv"):
        sid, arm = r["case"], r["arm"]
        if r["error"]:
            raise ValueError(r)
        src = source / sid
        system, bodies = variants(src, distinct=distinct)
        c = cost(run / r["repeat"] / sid / arm, src, (system, bodies[arm]))
        label = labels.pop((r["repeat"], sid, arm))
        calls.append({**label, **c})
    if labels:
        raise ValueError(labels)
    table(out / f"{run.name}.tsv", calls)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("raw", type=Path)
    parser.add_argument("dedup", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    compare(args.run, args.out)
    direct(args.raw, args.out, False)
    direct(args.dedup, args.out, True)
