"""Score retained, independently reviewed interventions. No generation or model calls."""

import csv
import sys
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json as read, write_json as save
from experiments.behavioral_masking.ecgc_inspect_20261215.measure import external

ROOT = Path("results/behavioral_masking")
OLD = ROOT / "20261215_ecgc_inspect_replay_r01"
MIX = ROOT / "20261215_ecgc_inspect_ablate_r01"
BASE = ROOT / "20261215_ecgc_inspect_external_r01"
FLOW = ROOT / "20261215_ecgc_flow_input_r01"
EXECUTED = ROOT / "20261215_ecgc_intervention_dev_r02"
KEYS = "host donor keep control variant read".split()


def table(filename):
    with open(filename) as f:
        return list(csv.DictReader(f, delimiter="\t"))


def key(r):
    return tuple(r[k] for k in KEYS)


def timings(folder):
    rows = list(read(folder / "summary.json").values())
    times = [r["elapsed"] for r in rows]
    return dict(
        n=len(times),
        cumulative_s=sum(times),
        median_s=median(times),
        slowest_s=max(times),
        chars=sum(r["prompt"] for r in rows),
        components={
            name: sum(r[name] for r in rows)
            for name in (
                "recover_materials",
                "validation_domain",
                "validation_candidates",
                "observed_uses",
                "panel",
            )
        },
    )


def rank(rows, witnesses, semantic=None):
    for r in rows:
        if "invalid" in r:
            continue
        if r["path"]["origin"] == "program":
            if key(r) in witnesses:
                return r["rank"]
        elif semantic and all(r[k] == semantic[k] for k in KEYS if k != "keep"):
            # Preserve any activation preamble added at delivery.
            assert r["keep"].startswith(semantic["keep"])
            return r["rank"]
    return 0


def compare(dev, ext, replay):
    known = {
        a["sid"]: int(a["current_rank"])
        for a in table("research/ecgc_inspect_20261215/witnesses.tsv")
    }
    semantic = {
        a["sid"]: int(a["rank"])
        for a in table("research/ecgc_20261215/xmcp_subset.tsv")
        if a["grade"] == "E"
    }
    inputs = read(dev / "summary.json")
    summary = sum(map(Counter, inputs.values()), Counter())
    cases = []
    for sid in sorted(inputs):
        before = read(OLD / sid / "choices.json")
        after = read(dev / sid / "choices.json")
        assert len(after) <= 10 and all("invalid" not in r for r in after)
        assert sum(1 for r in after if r["candidate"] == "G" + str(r["rank"])) == len(
            after
        )
        assert after == read(replay / sid / "choices.json"), sid
        assert (
            read(replay / sid / "uses.json")
            == read(FLOW / sid / "workspace.json")["uses"]
        ), sid
        unresolved = read(replay / sid / "unresolved.json")["observations"]
        summary["runs_with_alignment_notes"] += len(unresolved)
        summary["runs_with_ambiguous_or_incomplete_sites"] += sum(
            bool(u["unresolved"]) for u in unresolved
        )
        witnesses = set()
        if sid in known:
            old = before[known[sid] - 1]
            witnesses.add(key(old))
            # S038 snapshots before cleanup. S043 fixes operand order.
            revised = {"S038": {"read"}, "S043": {"keep", "control"}}.get(sid, set())
            retained = [
                r
                for r in after
                if all(r[k] == old[k] for k in ["a", "b", *KEYS] if k not in revised)
                and r["path"]["at"]["span"] == old["path"]["at"]["span"]
            ]
            assert len(retained) == 1, sid
            witnesses.add(key(retained[0]))
        if sid == "S040":
            observed = read(EXECUTED / sid / "choices.json")
            witnesses = {key(observed[i - 1]) for i in (2, 4)}
            assert witnesses <= set(map(key, after))
        static = read(dev / sid / "no_receipts.json")
        # Separate exact two-row retention from retention of the tested
        # intervention. A different donor can supply an equivalent control.
        tested = {(h, k, v, r) for h, _, k, _, v, r in witnesses}
        row = dict(
            sid=sid,
            before=len(before),
            after=len(after),
            old_rank=rank(before, witnesses),
            new_rank=rank(after, witnesses),
            no_receipts_exact=rank(static, witnesses),
            no_receipts_variant=next(
                (
                    r["rank"]
                    for r in static
                    if (r["host"], r["keep"], r["variant"], r["read"]) in tested
                ),
                0,
            ),
        )
        if (dev / sid / "mixed.json").exists():
            idea = None
            if sid in semantic:
                parsed = read(ROOT / "20261215_ecgc_semantic_r03" / sid / "parsed.json")
                idea = parsed["selected"][semantic[sid] - 1]
            row.update(
                old_mix=rank(read(MIX / sid / "mixed.json"), witnesses, idea),
                new_mix=rank(read(dev / sid / "mixed.json"), witnesses, idea),
            )
        cases.append(row)
    for metric in (
        "before",
        "after",
        "old_rank",
        "new_rank",
        "no_receipts_exact",
        "no_receipts_variant",
        "old_mix",
        "new_mix",
    ):
        vals = [r[metric] for r in cases if metric in r]
        summary[metric] = dict(
            n=len(vals), present=sum(bool(v) for v in vals), first=vals.count(1)
        )
    assert read(ext / "inputs.json") == read(BASE / "inputs.json")
    result = dict(development=summary, before=external(BASE), after=external(ext))
    result.update(old_time=timings(OLD), new_time=timings(replay))
    return cases, result


if __name__ == "__main__":
    dev, ext, replay, out = map(Path, sys.argv[1:])
    cases, result = compare(dev, ext, replay)
    out.mkdir()
    save(out / "summary.json", result)
    with (out / "cases.tsv").open("w") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=list(dict.fromkeys(k for r in cases for k in r)),
            delimiter="\t",
        )
        writer.writeheader()
        writer.writerows(cases)
