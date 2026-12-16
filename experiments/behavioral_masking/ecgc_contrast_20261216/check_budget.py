"""Exhaust the open slots with invalid entries to measure what actually survives."""

import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from eviweave.path_selection import select
from eviweave.path_trace import trace_instructions, trace_requirements
from experiments.behavioral_masking.ecgc_enumeration_20261216.report import signature
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def one(job):
    parent, key, stats = job
    path = parent / key
    args, manifest, observed = inputs(key, stats["external"])
    original = read_json(path / "choices.json")
    asked = []
    counts = Counter()
    for c in original:
        p = c["path"]
        trace_instructions(p)
        q = trace_requirements(p)
        for k in (
            "guard_arguments",
            "capture",
            "consumption",
            "preparation",
            "member_field",
            "checkpoint",
            "local_callee",
            "creation_order",
        ):
            counts[k] += int(k in q)
        counts["nonlocal_consumer"] += int(
            list(p["decision"]["consumed_at"]) != [p["at"]["use"], p["at"]["call"]]
        )
        if list(p["decision"]["consumed_at"]) != [p["at"]["use"], p["at"]["call"]]:
            counts["unchecked_consumer"] += int(
                not ("creation_order" in q or "consumption" in q)
            )
            counts["multi_step"] += int(len(q.get("consumption", ())) > 1)

    def stress(system, text):
        assert not asked and read_json(path / "question.json") == {
            "system": system,
            "text": text,
        }
        asked.append(True)
        for line in text.splitlines():
            if re.match(r"^R\d+ ", line):
                for a, b in re.findall(r"([UX]\d+)\.\d+ vs ([UX]\d+)\.\d+", line):
                    counts["comparisons"] += 1
                    counts["same_fragment"] += int(a == b)
        return {"selected": [{} for _ in range(10)]}

    result = select(
        *args,
        ask=stress,
        issues=[],
        observed=observed,
        callback_check=CallbackCheck(manifest) if manifest else None,
    )
    assert bool(asked) == stats["question"] and len(result) <= 10
    retained = [c for c in result if "invalid" not in c]
    signatures = {signature(c) for c in retained}
    ranks = [c["rank"] for c in original if signature(c) in signatures]
    assert len(ranks) == len(retained)
    counts["retained"] += len(ranks)
    counts["invalid"] += len(result) - len(ranks)
    return key, {"protected_ranks": ranks, "counts": counts}


if __name__ == "__main__":
    parent, dest = map(Path, sys.argv[1:])
    dest.mkdir()
    panel = read_json(parent / "summary.json")
    with ProcessPoolExecutor(5) as pool:
        data = dict(pool.map(one, ((parent, k, v) for k, v in panel.items())))
    write_json(dest / "cases.json", data)
    summary = {}
    for external in [True, False]:
        counts = Counter()
        for k, v in panel.items():
            if v["external"] == external:
                counts.update(data[k]["counts"])
        summary["external" if external else "dev"] = counts
    write_json(dest / "summary.json", summary)
