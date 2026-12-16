"""Audit reviewer citations against delivered evidence, after both rankings are closed."""

import argparse
import re
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    RUN,
    read,
    rows,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save

STUDY = Path("research/condition_selection_20261214")
PILOT = Path(f"{ROOT}_pilot_r09")
BASE = Path(f"{RUN}_fusion_r04")


def reviews():
    # Each reviewer kept their original adjudication and notes separately.
    for r in rows(STUDY / "deepseek/paired_r04_r09.tsv"):
        yield (
            r["trial_name"],
            r["r04_status"],
            r["r04_refs"],
            r["r04_basis"],
            r["r09_status"],
            r["r09_refs"],
            r["r09_basis"],
        )
    for r in rows(STUDY / "glm/paired_fusion_r04_pilot_r09.tsv"):
        yield (
            r["trial"],
            r["fusion_r04"],
            r["fusion_witness"],
            r["fusion_basis"],
            r["pilot_r09"],
            r["pilot_witness"],
            r["pilot_basis"],
        )
    for r in rows(STUDY / "luna/paired_r09.tsv"):
        yield (
            r["trial"],
            r["fusion_r04"],
            r["old_refs"],
            r["old_basis"],
            r["pilot_r09"],
            r["new_refs"],
            r["new_basis"],
        )


def supported(status):
    return status in {"supported", "single", "multi"}


def locate(trial, refs, reviewed, delivered, packages, material, extras):
    """Unchanged evidence can move between positions. Every cited byte must remain available."""
    locations = []
    for r, k in re.findall(r"P(\d+)([AB])", refs):
        prior = reviewed[int(r) - 1]
        identity = prior[k]
        index = prior[k.lower()]
        expected = material[index] if index < len(material) else extras[str(index)]
        assert expected["id"] == identity
        options = [
            (row["rank"], side, packages[row["complete_identity"]][i])
            for row in delivered
            for i, side in enumerate("AB")
            if row[side] == identity
        ]
        assert options, (trial, r, k)
        rank, side, program = min(options, key=lambda x: (x[:2] != (int(r), k), x[0]))
        for field in ("id", "text", "path", "sha256", "ranges"):
            assert expected[field] == program[field], (trial, r, k, field)
        locations.append(
            {
                "trial": trial,
                "reviewed": f"P{r}{k}",
                "delivered": f"P{rank}{side}",
                "id": identity,
                "kind": program["kind"],
                "path": program["path"],
                "sha256": program["sha256"],
            }
        )
    assert locations, trial
    return locations


def support_type(refs):
    return "single" if len(set(re.findall(r"P(\d+)", refs))) == 1 else "multi"


def summarize(records):
    return dict(
        n=len(records),
        **{
            k: sum(r[k] for r in records)
            for k in [
                "historical",
                "baseline",
                "material",
                "conservative",
                "gain",
                "loss",
            ]
        },
    )


def evaluate(run, out):
    original = {r["trial"]: r for r in rows(Path(f"{RUN}_compare_r01/comparison.tsv"))}
    manual = {t: review for t, *review in reviews()}
    audits = {r["trial"]: r for r in rows(run / "audit.tsv")}
    negative = {r["trial"]: r["reason"] for r in rows(STUDY / "negative_controls.tsv")}
    assert (
        manual.keys() == original.keys() == audits.keys()
        and negative.keys() <= manual.keys()
    )
    records, proof = [], []
    for t, r in original.items():
        report = audits[t]
        folder = Path(report["model"]) / t
        old, old_refs, old_basis, new, refs, basis = manual[t]
        historical = int(supported(r["fused_new"]))
        before, after = int(supported(old)), int(supported(new))
        if before:
            base = read_json(BASE / folder / "choices.json")
            assert all(
                base[int(i) - 1][k] for i, k in re.findall(r"P(\d+)([AB])", old_refs)
            )
        if after:
            hits = locate(
                t,
                refs,
                read_json(PILOT / (t + ".json")),
                read_json(run / folder / "choices.json"),
                read(run / folder / "packages.json.gz"),
                read(Path(f"{ROOT}_domain_r01") / (t + ".json.gz"))["material"],
                read_json(PILOT / (t + ".extras.json")),
            )
            proof.extend(hits)
            cited = ",".join(x["delivered"] for x in hits)
            added = sorted(
                {x["kind"] for x in hits}
                & {"validation_invocation", "interface_projection"}
            )
            inputs = "+".join(added) if added else "existing_programs"
        else:
            cited = inputs = ""
        conservative = int(after and t not in negative)
        records.append(
            {
                "trial": t,
                "task": report["task"],
                "model": r["model"],
                "group": r["group"],
                "historical": historical,
                "baseline": before,
                "material": after,
                "conservative": conservative,
                "gain": int(conservative > before),
                "loss": int(conservative < before),
                "old_mode": support_type(old_refs) if before else old,
                "mode": support_type(cited) if after else new,
                "old_refs": old_refs,
                "new_refs": cited,
                "inputs": inputs,
                "negative_control": negative.get(t, ""),
                "old_basis": old_basis,
                "reviewed_refs": refs,
                "reviewed_basis": basis,
            }
        )
    out.mkdir()
    save(out / "paired.tsv", records)
    save(out / "witnesses.tsv", proof)
    summary = {"overall": summarize(records)}
    for field in ("model", "group"):
        summary[field] = {
            key: summarize([r for r in records if r[field] == key])
            for key in sorted({r[field] for r in records})
        }
    summary["input_of_gain"] = dict(Counter(r["inputs"] for r in records if r["gain"]))
    summary["material_mode"] = dict(
        Counter(r["mode"] for r in records if r["material"])
    )
    summary["conservative_mode"] = dict(
        Counter(r["mode"] for r in records if r["conservative"])
    )
    summary["old_mode"] = dict(Counter(r["old_mode"] for r in records if r["baseline"]))
    summary["unique_tasks"] = len({r["task"] for r in records})
    summary["timing_and_budget"] = {
        k: median(float(row[k]) for row in audits.values())
        for k in ("search_s", "total_s", "unique_bytes", "programs")
    }
    summary["pairs"] = sum(int(row["pairs"]) for row in audits.values())
    summary["full"] = sum(int(row["pairs"]) == 10 for row in audits.values())
    summary["cited_endpoints"] = len(proof)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    evaluate(a.run, a.out)
