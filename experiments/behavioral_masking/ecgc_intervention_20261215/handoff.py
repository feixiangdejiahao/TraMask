"""Retrospective evidence retention for the original 13 fixed-pair interventions.

This is evaluation only. The unmodified result is frozen before loading cards.
The separate forced panel uses only the two historical identifiers.
"""

import csv
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.activation import _activation, preserve_activation
from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import writer_input
from eviweave.consumer_context import interface_sources
from eviweave.operand_paths import _cells, direct_paths
from eviweave.path_selection import analyze
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import materials
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, ROOT

OLD = ROOT / "20261215_combination_pool_pool_r01"
RAW = ROOT / "20261215_ecgc_intervention_replay_r02"
CARDS = Path("research/construct_format_20261215/cards.json")


def restore(pool, ws, ids, manifest, observed):
    # Put both original endpoints in full, preserving all other entries.
    programs = pool["material"]
    indices = list(dict.fromkeys([*ws["indices"], *ids]))
    neighbors = [n for n in ws["neighbors"] if n not in ids]
    names = {n: f"U{j}" for j, n in enumerate(indices, 1)}
    names.update({n: f"X{j}" for j, n in enumerate(neighbors, 1)})
    rows = [dict(programs[n], label=name) for n, name in names.items()]
    rows.extend(u for u in ws["uses"] if u["label"].startswith("D"))
    panel = dict(ws, indices=indices, neighbors=neighbors, uses=rows)
    sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
    issues = []
    _, _, edits, _ = analyze(
        panel,
        programs,
        pool["sites"],
        pool["prior"],
        pool["issue"],
        sources,
        issues=issues,
        observed=observed,
    )
    pair = {names[i] for i in ids}
    return len(edits), sum({e["host"], e["donor"]} == pair for e in edits), len(issues)


def check(job):
    sid, out, raw = job
    pool, ws, manifest, observed = materials(FLOW, sid)
    issues = []
    sources = interface_sources(pool["material"], BlobStore(manifest.parent / "blobs"))
    index, _, edits, _ = analyze(
        ws,
        pool["material"],
        pool["sites"],
        pool["prior"],
        pool["issue"],
        sources,
        issues=issues,
        observed=observed,
    )
    uses = read_json(raw / sid / "uses.json")
    assert json.loads(json.dumps(ws["uses"])) == uses, sid
    choices = read_json(raw / sid / "choices.json")
    old = read(OLD / sid / "pool.pkl.gz")["material"]
    a, b, *_ = read_json(CARDS)[sid]
    labels = {r["id"]: r["label"] for r in uses if not r["label"].startswith("D")}
    host, donor = [labels.get(old[i]["id"]) for i in (a, b)]
    current_ids = {p["id"]: i for i, p in enumerate(pool["material"])}
    indices = [current_ids[old[i]["id"]] for i in (a, b)]
    target = {(old[i]["path"], old[i]["name"]) for i in (a, b)}

    def match(h, d):
        return {
            (index.uses[label]["path"], index.uses[label]["name"]) for label in (h, d)
        } == target

    forced = restore(pool, ws, indices, manifest, observed)
    pair = {host, donor}
    matched = [e for e in edits if {e["host"], e["donor"]} == pair]
    if sid in {"S034", "S072", "S043"}:
        write_json(
            out / (sid + "_stages.json"),
            dict(
                cells=[
                    dict(at=c.at, port=c.port, value=c.content)
                    for c in _cells(index)
                    if c.at[0] in pair
                ],
                uses=[
                    dict(
                        at=at,
                        call=index.call(at),
                        direct=index.events[at]["direct"],
                        first_read=index.text(at[0], index.events[at]["read"])
                        if index.events[at]["read"]
                        else None,
                        observe=direct_paths(index, at),
                    )
                    for at in index.calls
                    if at[0] in pair
                ],
                unique=[
                    dict(
                        host=e["host"],
                        donor=e["donor"],
                        slot=e["path"]["slot"],
                        change=e["variant"],
                    )
                    for e in edits
                ],
            ),
        )
    top = [r for r in choices if {r["host"], r["donor"]} == pair]
    if sid == "S043":
        r = choices[0]
        sample = dict(r, keep="base")
        programs = pool["material"]
        source = programs[r["b"]]
        alt = source["text"].replace("        world.reset();", "       world.reset( );")
        assert alt != source["text"] and len(alt.encode()) == len(
            source["text"].encode()
        )
        alternate = list(programs)
        alternate[r["b"]] = dict(source, text=alt)
        records = {}
        for name, inputs in [("before", programs), ("spacing_only", alternate)]:
            records[name] = dict(
                host_hooks=_activation(inputs[r["a"]])[0],
                donor_hooks=_activation(inputs[r["b"]])[0],
                keep=preserve_activation([sample], inputs)[0]["keep"],
            )
        write_json(out / "fixture.json", records)
    if sid in {"S034", "S043"}:
        # Render only. No model calls or test execution.
        _, text = writer_input(
            uses,
            choices[0],
            "example.tsx" if sid == "S034" else "example.ts",
            "diagnostic",
        )
        info = dict(
            arm=read_json(CARDS)[sid],
            current_writer=text,
            endpoints=[
                dict(old=old[i]["text"], current=index.uses[label]["text"])
                for i, label in ((a, host), (b, donor))
            ],
        )
        write_json(out / (sid + ".json"), info)
    return dict(
        case=sid,
        pool_a=int(old[a]["id"] in current_ids),
        pool_b=int(old[b]["id"] in current_ids),
        label_a=host,
        label_b=donor,
        unique=len(edits),
        unique_pair=len(matched),
        unique_name=sum(match(e["host"], e["donor"]) for e in edits),
        forced_unique=forced[0],
        forced_pair=forced[1],
        forced_issues=forced[2],
        top10=len(choices),
        top10_pair=len(top),
        top10_name=sum(match(r["host"], r["donor"]) for r in choices),
        issues=len(issues),
    )


def measure(raw, external, out):
    out.mkdir()
    with ProcessPoolExecutor(5) as workers:
        rows = list(workers.map(check, [(sid, out, raw) for sid in read_json(CARDS)]))
    with (out / "retention.tsv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    support = {}
    for tag, folder in [("dev", raw), ("external", external)]:
        choices = [r for path in folder.glob("*/choices.json") for r in read_json(path)]
        support[tag] = dict(
            total=len(choices),
            distinct_third_source=sum(
                "support" in r and r["support"] not in {r["host"], r["donor"]}
                for r in choices
            ),
        )
    write_json(out / "support.json", support)


if __name__ == "__main__":
    measure(RAW, ROOT / "20261215_ecgc_intervention_external_r04", Path(sys.argv[1]))
