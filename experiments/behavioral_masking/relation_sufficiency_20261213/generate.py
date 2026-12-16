"""Fixed upstream pairs with a single additional field in the treatment condition."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.probe import detect_slot_runner, wrap_stage3_atomic_test
from eviweave.relation_probe import SYSTEM, prompt, relation_record
from eviweave.static_variations import concrete_edits
from eviweave.validation_use import context_differences
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    LATER,
    ROOT,
    TOP,
    archive,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.upstream_alignment_20261213.compare import TRACE
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context

GENERAL = "same_operation_and_source_connections"


def cases():
    for src in sorted(TRACE.iterdir()):
        pairs = read_json(src / "evidence.json")["pairs"]
        if not any("projected_spans" in p[k] for p in pairs for k in "AB"):
            yield src.name


def choices(sid):
    root = LATER / sid
    rels = archive(root / "match_relations.json.gz")
    for row in read_json(root / "choices.json"):
        (rel,) = [
            r["relation"]
            for r in rels[row["complete_identity"]]
            if r["origin"] == row["origin"]
            and all(r["relation"][k] == row[k] for k in "AB")
        ]
        yield row, rel


def primary(row, rel):
    if row["origin"] != GENERAL:
        return row["origin"] != "declared_member"
    return bool(
        rel["source_frames"]
        or any(k["atom"][0] != "source_definition" for k in rel["source_relations"])
    )


def panel(mode):
    groups = defaultdict(list)
    other = defaultdict(set)
    if mode == "coverage":
        for g in read_rows(LATER.parent / "evaluation/per_gap.tsv"):
            if g["experimental_first_confirmed_rank"]:
                other[g["case"]].add(g["experimental_first_confirmed_pair"])
    for sid in cases():
        for row, rel in choices(sid):
            if mode == "coverage":
                use = not primary(row, rel) and row["complete_identity"] in other[sid]
            elif mode == "repeat":
                use = row["origin"] not in (GENERAL, "declared_member")
            else:
                use = primary(row, rel)
            if use:
                groups[sid].append((row, rel))
    return groups


def contexts(sid, row, pair):
    old = TOP / sid
    source = old / "portfolio/cases" / sid
    (pick,) = [
        v
        for v in read_json(source / "choices.json")
        if all(row[k] == v[k] for k in "AB")
    ]
    prior = archive(source / "packages.json.gz")[pick["complete_identity"]]
    for a, b in zip(prior, pair, strict=True):
        if any(
            a[k] != b[k]
            for k in ("path", "ranges", "text", "parts", "sha256", "source")
        ):
            raise ValueError(f"{sid}: unmatched context")
    supports = [
        r
        for name in ("control", "component_grafts")
        for r in archive(old / "native/cases" / sid / f"{name}_evidence.json.gz")
        if all(row[k] == r[k] for k in "AB")
    ]
    return context_differences(supports)


def materials(groups, *, edit=False):
    slots = load_delivered_only_context(list(groups))
    for sid, items in groups.items():
        slot = slots[sid]["__delivered_slot__"]
        destination = slot["files"][0]["destination"]
        runner = detect_slot_runner(destination, slot["command"])
        packages = archive(LATER / sid / "packages.json.gz")
        attachments = archive(LATER / sid / "source_parts.json.gz")
        for row, rel in items:
            pair = packages[row["complete_identity"]]
            if [q["id"] for q in pair] != [row[k] for k in "AB"]:
                raise ValueError("wrong direction")
            if edit:
                match = {"origin": row["origin"], "relation": rel}
                changes = list(dict.fromkeys(concrete_edits(pair[0], [match])))
                if changes:
                    text = prompt(pair, attachments, destination, runner, None)
                    text += "\n\nSTATIC MATCH\n" + "\n".join(changes)
                    yield sid, slot, row, changes, {"edit": redact(text)}
                continue
            extra = []
            if (
                row["origin"] == GENERAL
                and not rel["source_frames"]
                and not rel["source_relations"]
            ):
                extra = contexts(sid, row, pair)
            record = relation_record(row["origin"], rel, *pair, extra)
            texts = {
                a: redact(prompt(pair, attachments, destination, runner, v))
                for a, v in (("ab", None), ("relation", record))
            }
            if not texts["relation"].startswith(texts["ab"] + "\n\nSTATIC MATCH\n"):
                raise ValueError(sid)
            yield sid, slot, row, record, texts


def trial(d, slot, text):
    try:
        reply = llm.complete(SYSTEM, text, d, root=ROOT, timeout=540)
    except httpx.HTTPError as exc:
        return {"ok": False, "reason": type(exc).__name__}
    except ValueError as exc:
        if not (d / "response.json").exists():
            raise
        return {"ok": False, "reason": str(exc)[:180]}
    if not all(isinstance(reply.get(k), str) for k in ("body", "imports")):
        return {"ok": False, "reason": "invalid program fields"}
    return wrap_stage3_atomic_test(
        reply, slot_dest=slot["files"][0]["destination"], slot_cmd=slot["command"]
    )


def run(mode, out):
    selection = panel("primary" if mode == "edit" else mode)
    items = list(materials(selection, edit=mode == "edit"))
    groups = defaultdict(list)
    for sid, _, row, _, _ in items:
        groups[sid].append(row)
    repeats = {"primary": 1, "coverage": 1, "repeat": 2, "edit": 3}[mode]
    if any(len(v) * repeats > 10 for v in groups.values()):
        raise ValueError("probe budget")
    out.mkdir(parents=True)
    write_json(
        out / "protocol.json",
        {
            "mode": mode,
            "source": str(LATER),
            "repeats": repeats,
            "pairs": [
                {
                    "case": sid,
                    "rank": row["rank"],
                    "identity": row["complete_identity"],
                    "origin": row["origin"],
                    "match": record,
                }
                for sid, _, row, record, _ in items
            ],
        },
    )
    coded = []
    log = []
    with ThreadPoolExecutor(24) as pool:
        for start in range(0, len(groups), 6):
            jobs = []
            for i, (sid, slot, row, record, texts) in enumerate(items):
                if sid not in list(groups)[start : start + 6]:
                    continue
                for rep in range(1, repeats + 1):
                    for arm in list(texts) if (i + rep) % 2 else list(reversed(texts)):
                        d = out / sid / f"P{row['rank']}" / str(rep) / arm
                        job = pool.submit(trial, d, slot, texts[arm])
                        jobs.append(
                            (
                                {
                                    "case": sid,
                                    "rank": row["rank"],
                                    "repeat": rep,
                                    "arm": arm,
                                },
                                d,
                                job,
                            )
                        )
            for key, d, job in jobs:
                result = job.result()
                if result["ok"]:
                    coded.append({**key, "code": result["code"]})
                error = "" if result["ok"] else result["reason"]
                log.append({**key, "error": error})
                print(key, error, flush=True)
    table(out / "requests.tsv", log)
    write_json(out / "frozen.json", coded)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["primary", "coverage", "repeat", "edit"])
    p.add_argument("out", type=Path)
    a = p.parse_args()
    run(a.mode, a.out)
