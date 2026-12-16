"""Audit recorded tokens, tool arguments and row counts without exporting model text."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json


def usage(response):
    u = response["usage"]
    return Counter(
        n=1,
        prompt=u["prompt_tokens"],
        hit=u["prompt_cache_hit_tokens"],
        output=u["completion_tokens"],
        reasoning=u["completion_tokens_details"]["reasoning_tokens"],
    )


def audit(root):
    stages = {stage: Counter() for stage in ("planner", "turn_01", "turn_02")}
    authors = {}
    for path in sorted(root.glob("plan/cases/*/selection.json")):
        sid = path.parent.name
        items = read_json(path)
        extra = set(read_json(path.parent / "evidence.json").get("complements", []))
        stages["planner"].update(usage(read_json(path.parent / "design/response.json")))
        for p in sorted(
            (root / "gen/cases" / sid).glob(
                "agentic_construct/exec/*/agent/*_response.json"
            )
        ):
            turn = p.name[:7]
            response = read_json(p)
            u = usage(response)
            stages[turn].update(u)
            if turn != "turn_01":
                continue
            slot = int(p.parents[1].name.removeprefix("slot_"))
            item = items[slot - 1]
            m = response["choices"][0]["message"]
            trace = m["reasoning_content"]
            body = json.loads(m["tool_calls"][0]["function"]["arguments"])["body"]
            authors[sid, slot] = dict(
                u,
                body_lines=len(body.splitlines()),
                body_input=body.count("actualInput"),
                input_mentions=trace.count("actualInput"),
                phase_mentions=trace.count("phase"),
                pairs=len(item["pair_ranks"]),
                complementary=bool(extra.intersection(item["pair_ranks"])),
            )
    stages["authors"] = stages["turn_01"] + stages["turn_02"]
    for s in stages.values():
        s["uncached"] = s["prompt"] - s["hit"]
        s["hit_fraction"] = s["hit"] / s["prompt"]
    return stages, authors


def compare(base, reuse, events, scores, out):
    stages_a, a = audit(base)
    stages_b, b = audit(reuse)
    assert a.keys() == b.keys()
    with scores.open() as stream:
        winners = {
            (r["case"], int(r["new_slot"]))
            for r in csv.DictReader(stream, delimiter="\t")
            if r["new_direct"] == "1"
        }
    rows = {}
    for event in read_json(events):
        if not event["run"].endswith(reuse.name):
            continue
        receipt = event["D0"]
        if receipt["status"] == "ok" and receipt["event"]["outcome"] == "returned":
            value = receipt["event"]["value"]
            if isinstance(value, dict) and "rows" in value:
                rows[event["case"], int(event["slot"].removeprefix("slot_"))] = len(
                    value["rows"]
                )
    deltas = Counter()
    slots = []
    for key, current in b.items():
        sid, slot = key
        delta = current["output"] - a[key]["output"]
        deltas[sid] += delta
        slots.append(
            {
                "case": sid,
                "slot": slot,
                "before": a[key],
                "after": current,
                "delta": delta,
                "same_cause_representative": key in winners,
                "rows": rows.get(key),
            }
        )
    result = {
        "base": stages_a,
        "reuse": stages_b,
        "increased": sum(d > 0 for d in deltas.values()),
        "no_actual_input": sum(not item["after"]["body_input"] for item in slots),
        "no_actual_input_delta": sum(
            item["delta"] for item in slots if not item["after"]["body_input"]
        ),
        "winners_by_rows": Counter(rows[key] for key in winners),
        "case_delta": deltas,
        "slots": slots,
    }
    out.mkdir(parents=True)
    write_json(out / "usage.json", result)
    print(stages_a, stages_b, len(slots), len(rows), len(winners))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for field in ("base", "reuse", "events", "scores", "out"):
        cli.add_argument(field, type=Path)
    compare(**vars(cli.parse_args()))
