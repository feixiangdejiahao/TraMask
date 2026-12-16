"""Link frozen admissions to exact tool arguments and count visible prompt features."""

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from research.v6_host_graft_20261206.case_inputs import upstream_pair_file

V = Path("results/behavioral_masking/20261211_v121_refactored_all37_xmcp_dsflash_r01")
WORDS = re.compile(
    r"\b(?:seeded|injected|planted) (?:bugs?|divergences?|defects?)\b", re.IGNORECASE
)


def audit(sid, ids, cause):
    base = V / "cases" / sid / "agentic_construct"
    ctx = read_json(base / "discovered_context.json")
    prompts = read_json(base / "agent/turn_01_request.json")["messages"]
    shown = prompts[1]["content"].split("=== UPSTREAM TRAJECTORY EVIDENCE PAIRS")[1]
    pairs = [
        read_json(upstream_pair_file(sid, rank))
        for rank in range(1, 11)
        if upstream_pair_file(sid, rank).exists()
    ]
    top = pairs[:5]
    assert shown.count("[P") == len(top)
    for pair in top:
        assert all(pair[key]["path"] in shown for key in "AB")
    first_mention = None
    calls = []
    for turn in range(1, ctx["turns"] + 1):
        response = read_json(base / f"agent/turn_{turn:02d}_response.json")
        msg = response["choices"][0]["message"]
        if WORDS.search(msg.get("reasoning_content") or "") and first_mention is None:
            first_mention = turn
        for tc in msg.get("tool_calls") or []:
            fn = tc["function"]
            if fn["name"] != "run_probe_test":
                continue
            args = json.loads(fn["arguments"])
            tid = re.sub(r"[^A-Za-z0-9_]+", "_", args["test_id"]).strip("_")[:28]
            code = (args["imports"].strip() + "\n\n" + args["body"].strip()).strip()
            calls.append((turn, sid + "-S3_" + tid, code))
    first_run = calls[0][0]
    matched = {}
    for cid in ids:
        spec = ctx["admitted_specs"][cid]
        (t,) = [n for n, k, c in calls if cid == k and c == spec["test_code"]]
        matched[cid] = t
    last = [k for k, t in matched.items() if t == ctx["turns"]]
    hit = cause["stage"] in {"C", "M", "O", "S"}
    return {
        "case": sid,
        "stage": cause["stage"],
        "hit": hit,
        "loaded": len(pairs),
        "shown": len(top),
        "local_kind": shown.count("kind=local_difference]"),
        "generic_hint": shown.count(
            "Identify one differing input, setup or observation"
        ),
        "connections": sum(bool(p["code_connections"]) for p in top),
        "tmp": sum(any("/tmp/" in p[s]["path"] for s in "AB") for p in top),
        "raw_chars": sum(len(p[s]["text"]) for p in top for s in "AB"),
        "prompt_mentions": any(WORDS.search(m["content"]) for m in prompts),
        "first_mention": first_mention,
        "first_probe": first_run,
        "last_turn": ctx["turns"],
        "admitted": len(matched),
        "last_batch": len(last),
        "example_last": hit
        and any(k.startswith(sid + "-S3_" + cause["probe_prefix"]) for k in last),
        "last_ids": ",".join(last),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    with Path("research/false_alarm_audit_20261212/causes.tsv").open() as f:
        causes = {c["case"]: c for c in csv.DictReader(f, delimiter="\t")}
    rows = [
        audit(sid, case["admitted_ids"], causes[sid])
        for sid, case in sorted(
            read_json(V / "frozen_portfolio.json")["per_case"].items()
        )
        if case["admitted_ids"]
    ]
    args.out.mkdir(parents=True)
    with (args.out / "per_case.tsv").open("w") as f:
        writer = csv.DictWriter(
            f, delimiter="\t", fieldnames=rows[0], lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    mentioned = [r for r in rows if r["first_mention"]]
    summary = {
        "agents": len(rows),
        "totals": {
            k: sum(r[k] for r in rows)
            for k in (
                "loaded",
                "shown",
                "local_kind",
                "generic_hint",
                "connections",
                "tmp",
                "prompt_mentions",
                "admitted",
                "last_batch",
                "hit",
            )
        },
        "median_raw_chars": median(r["raw_chars"] for r in rows),
        "max_raw_chars": max(r["raw_chars"] for r in rows),
        "last_batch_size": Counter(r["last_batch"] for r in rows),
        "example_in_last_batch": [r["case"] for r in rows if r["example_last"]],
        "mentioned": len(mentioned),
        "mentioned_among_hits": sum(r["hit"] for r in mentioned),
        "before": sum(r["first_mention"] < r["first_probe"] for r in mentioned),
        "during": sum(r["first_mention"] == r["first_probe"] for r in mentioned),
    }
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
