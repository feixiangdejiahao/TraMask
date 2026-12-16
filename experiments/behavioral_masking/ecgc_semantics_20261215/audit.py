"""Offline evidence audit. The old proposals, rankings and labels stay frozen."""

import argparse
import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import _changed_source
from eviweave.program_ranking import _terms
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.interaction_basis import (
    _join_sites,
    _spread,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import _variations

ROOT = Path("results/behavioral_masking")
PANEL = ROOT / "20261215_ecgc_panel_r10"
RESEARCH = Path("research/ecgc_20261215")


def tsv(path):
    with path.open() as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def table(path, rows):
    with path.open("x") as stream:
        writer = csv.DictWriter(
            stream, list(rows[0]), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def inspect_pool(sid, folder, witness):
    pool = read(Path(folder) / "pool.pkl.gz")
    ws = read_json(PANEL / sid / "workspace.json")
    choices = read_json(ROOT / "20261215_ecgc_activated_r01" / sid / "choices.json")
    by_host = defaultdict(dict)
    for edge in pool["qualified"]:
        by_host[edge["a"]][edge["b"]] = edge["common"]
    # Rebuild the groups before the newline join. Argument values can be multiline.
    terms = _terms(pool["issue"])
    names = {i: f"U{j}" for j, i in enumerate(ws["indices"], 1)}
    changed = set(
        re.findall(
            r"\b([a-zA-Z_$][\w$]*)\s*\(",
            "\n".join(p["text"] for p in _changed_source(pool["patch"])),
        )
    )
    groups = list(_variations(pool["material"], pool["sites"], names, terms, changed))[
        :36
    ]
    assert "\n".join(groups) == ws["ports"]
    labels = [set(re.findall(r" \| (U\d+) ", redact(g))) for g in groups]
    joins = _spread(_join_sites(ws, pool["sites"], terms), 16)
    prompt = read_json(PANEL / sid / "request.json")["prompt"]
    assert redact(ws["ports"]) in prompt, sid
    assert all(redact(text) in prompt for text, *_ in joins), sid
    joins = [j for j in joins if j[0] in prompt]
    panels = {"U": set(ws["indices"]), "X": set(ws["neighbors"])}
    for choice in choices:
        a, b = choice["a"], choice["b"]
        host, donor = choice["host"], choice["donor"]
        kind = donor[0]
        p = pool["material"][a]
        sites = pool["sites"][a]["sites"]
        row = dict(
            sid=sid,
            rank=choice["rank"],
            witness=int(choice["rank"] == witness),
            host=host,
            donor=donor,
            sites=int(bool(sites)),
            static_read=int(any(s["possible_reads"] for s in sites)),
            refs=int(bool(p.get("execution_refs"))),
            actions=int(bool(p.get("execution_actions"))),
            qualified="",
            common="",
            same_class="",
            same_class_qualified="",
            ports="",
            join_in_supplement="",
            port_groups="",
        )
        if kind != "D":
            peers = panels[kind] - {a}
            assert b in peers and names[a] == host
            edges = by_host[a]
            shared = [
                g
                for g, group in zip(groups, labels, strict=True)
                if {host, donor} <= group
            ]
            row.update(
                qualified=int(b in edges),
                common=", ".join(edges[b]) if b in edges else "",
                same_class=len(peers),
                same_class_qualified=len(peers.intersection(edges)),
                ports=int(bool(shared)),
                port_groups=" / ".join(g.partition(" | ")[0].strip() for g in shared),
                join_in_supplement=int(
                    any((host, donor) == (x, y) for _, x, y, _ in joins)
                ),
            )
        yield row


def coverage(rows):
    linked = [r for r in rows if r["donor"][0] != "D"]
    return dict(
        slots=len(rows),
        **{
            k: sum(r[k] for r in rows)
            for k in ("sites", "static_read", "refs", "actions")
        },
        two_fragments=len(linked),
        **{
            k: sum(r[k] for r in linked)
            for k in ("qualified", "ports", "join_in_supplement")
        },
        median_choices=median(r["same_class"] for r in linked),
        median_qualified=median(r["same_class_qualified"] for r in linked),
        expected_edges_if_uniform=sum(
            r["same_class_qualified"] / r["same_class"] for r in linked
        ),
        mean_fraction_if_uniform=mean(
            r["same_class_qualified"] / r["same_class"] for r in linked
        ),
    )


def same_inputs():
    report = read_json(ROOT / "20261215_ecgc_report_acceptance_r02/summary.json")
    for r in tsv(RESEARCH / "xmcp_subset.tsv"):
        if r["grade"] == "F":
            continue
        sid = r["sid"]
        folder = ROOT / "20261215_ecgc_semantic_r03" / sid
        msgs = read_json(folder / "request.json")["messages"]
        frozen = read_json(Path(report["source"]) / sid / "request.json")
        assert [m["content"] for m in msgs] == [frozen["system"], frozen["prompt"]]
        # This batch ended after receiving the final HTTP body, before decoding it.
        response = read_json(
            folder / ("response.body" if sid == "S046" else "response.json")
        )
        yield dict(
            sid=sid,
            deepseek=r["grade"],
            codex_hit=int(sid in report["hits"]),
            reasoning=response["usage"]["completion_tokens_details"][
                "reasoning_tokens"
            ],
        )


def compare_rows(event):
    if event["outcome"] != "returned" or not isinstance(event["value"], dict):
        return "unpaired"
    rows = event["value"]["rows"]
    if len(rows) != 2 or any(
        r.get("phase") != "observed" or "value" not in r for r in rows
    ):
        return "unpaired"
    values = {r["input"]: json.dumps(r["value"], sort_keys=True) for r in rows}
    if values.keys() != {"original", "transferred"}:
        return "unpaired"
    return "equal" if values["original"] == values["transferred"] else "different"


def dynamic():
    for r in tsv(ROOT / "20261215_construct_format_view_r01/reviewed.tsv"):
        case, rep, mask = r["case"], r["repeat"], r["mask"]
        folder = ROOT / f"20261215_construct_format_exec_r0{rep}"
        obs = read_json(
            folder / case / "run" / case / "P1" / rep / mask / "observation.json"
        )
        a, b = (compare_rows(obs[k]["event"]) for k in ("D0", "D"))
        yield dict(
            case=case,
            repeat=rep,
            mask=mask,
            arm=r["arm"],
            D0=a,
            D=b,
            group=a if a == b else "inconsistent",
            hit=int(r["hit"]),
            variant_only=int(r["variant_only"]),
        )


def main(out):
    ranks = {
        r["sid"]: int(r["rank"])
        for r in tsv(RESEARCH / "activated.tsv")
        if r["grade"] == "E"
    }
    rows = [
        row
        for sid, folder in read_json(PANEL / "sources.json").items()
        for row in inspect_pool(sid, folder, ranks.get(sid))
    ]
    witnesses = [r for r in rows if r["witness"]]
    assert len(witnesses) == len(ranks)
    models = list(same_inputs())
    runs = list(dynamic())
    comparison = {}
    for key in sorted({r["group"] for r in runs}):
        group = [r for r in runs if r["group"] == key]
        comparison[key] = {
            "n": len(group),
            "hit": sum(r["hit"] for r in group),
            "variant_only": sum(r["variant_only"] for r in group),
        }
    summary = dict(
        all_slots=coverage(rows),
        witnesses=coverage(witnesses),
        matched_requests=len(models),
        deepseek=[r["sid"] for r in models if r["deepseek"] == "E"],
        codex=[r["sid"] for r in models if r["codex_hit"]],
        dynamic=comparison,
    )
    out.mkdir()
    for name, entries in (("slots", rows), ("matched", models), ("dynamic", runs)):
        table(out / f"{name}.tsv", entries)
    write_json(out / "summary.json", summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    main(parser.parse_args().out)
