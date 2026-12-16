"""Offline diagnostic only. Reviewer citations never enter model planning or ranking."""

import argparse
from collections import Counter
from itertools import combinations
from pathlib import Path

import tomllib

from eviweave.artifacts import read_json, write_json
from eviweave.grounded import design_input, experiments, writer_context
from eviweave.grounded_uses import uses
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    TASKS,
    cases,
    read,
    rows,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.usage_closure_20261214.evaluate import (
    excerpts,
    index,
)
from experiments.behavioral_masking.usage_closure_20261214.pilot import STUDY
from experiments.behavioral_masking.usage_handoff_20261214.plan import inputs


def connected(ranks, adjacency):
    """Can the cited P numbers be traversed without borrowing an uncited pair?"""
    reached = {min(ranks)}
    while more := set().union(*(adjacency[k] for k in reached)) & (ranks - reached):
        reached.update(more)
    return int(reached == ranks)


def joins(pairs, sites, refs):
    """Test simple joins against one human solution. Names are raw static API keys."""
    keys = {p["rank"]: {p[s]["id"] for s in "AB"} for p in pairs}
    wanted = {int(ref[1:-1]) for ref in refs}
    programs = {pairs[int(r[1:-1]) - 1][r[-1]]["id"] for r in refs}
    minimum = next(
        n
        for n in range(1, len(wanted) + 1)
        if any(
            programs <= set().union(*group) for group in combinations(keys.values(), n)
        )
    )
    stats = {"min_pairs_by_id": minimum}
    if len(wanted) == 1:
        return stats
    names = {k: set().union(*(sites[i] for i in ids)) for k, ids in keys.items()}
    for kind in ("same_fragment", "shared_api", "either"):
        adjacent = {i: set() for i in keys}
        for i, j in combinations(keys, 2):
            if (kind != "shared_api" and keys[i] & keys[j]) or (
                kind != "same_fragment" and names[i] & names[j]
            ):
                adjacent[i].add(j)
                adjacent[j].add(i)
        stats[kind] = connected(wanted, adjacent)
        stats[kind + "_edges"] = sum(map(len, adjacent.values())) // 2
    stats["possible_edges"] = len(keys) * (len(keys) - 1) // 2
    stats["chosen_links"] = len(wanted) * (len(wanted) - 1) // 2
    stats["shared_chosen"] = sum(
        bool(names[i] & names[j]) for i, j in combinations(wanted, 2)
    )
    cited = {
        p["rank"]: set().union(
            *(sites[p[s]["id"]] for s in "AB" if f"P{p['rank']}{s}" in refs)
        )
        for p in pairs
        if p["rank"] in wanted
    }
    stats["empty_cited_pair"] = int(not all(cited.values()))
    stats["cited_only_api"] = connected(
        wanted,
        {i: {j for j in wanted if j != i and cited[i] & cited[j]} for i in wanted},
    )
    return stats


def citation_probe(evidence, folder, refs, out):
    """Simulate one writer call's retrieval only. No test design or LLM scoring."""
    ranks = sorted({int(r[1:-1]) for r in refs})
    stub = dict.fromkeys(("keep", "control", "variant", "read"), "retrieval only")
    (item,) = experiments({"selected": [dict(stub, pairs=ranks, checks=[])]}, evidence)
    _, context, _, _ = writer_context(item, evidence)
    cited = [p for p in evidence["pairs"] if p["rank"] in ranks]
    text = uses(cited, evidence["relations"])
    assert context.startswith(text)
    out.mkdir(parents=True)
    (out / "uses.txt").write_text(text)
    original, writer = excerpts(folder), excerpts(out)
    assert all(original[k].strip() == writer[k].strip() for k in refs)
    return {
        "refs": len(refs),
        "ranks": len(ranks),
        "writer_chars": sum(len(s.strip()) for s in set(writer.values())),
        "target_chars": sum(len(s.strip()) for s in {writer[k] for k in refs}),
    }


def audit(case, label, out):
    trial, model, task = case["trial"], case["model"], case["task"]
    language = tomllib.loads((TASKS / task / "task.toml").read_text())["metadata"][
        "language"
    ]
    info = {
        "trial": trial,
        "model": label["model"],
        "language": language,
        **{k: int(label[k]) for k in ("prior", "local", "full", "gain")},
        "structure": label["structure"],
        "full_refs": label["full_refs"],
    }
    versions = {
        "prior": Path(f"{ROOT}_final_r03"),
        "local": Path(f"{STUDY}_local_r02"),
        "full": Path(f"{STUDY}_full_r03"),
    }
    for version, root in versions.items():
        folder = root / model / trial
        request, ev = inputs(case, root)
        user_inputs = design_input(request, ev)
        info[version + "_plan_bytes"] = sum(len(s.encode()) for s in user_inputs)
        info[version + "_pairs"] = len(ev["pairs"])
        info[version + "_changes"] = len(ev["changes"])
        info[version + "_donor"] = sum(
            "<- donor" in t for t in ev["relations"].values()
        )
        info[version + "_directed"] = sum(
            any(l.startswith("Host ") and "<- donor" in l for l in t.splitlines())
            for t in ev["relations"].values()
        )
        info[version + "_feed"] = sum("may feed" in t for t in ev["relations"].values())
        if version != "prior":
            assert read(folder / "grounded.json.gz") == ev, trial
            assert (folder / "uses.txt").read_text() in user_inputs[1], trial
    assert (
        ev["cross"] == "grounded_minimal"
        and not ev["check_blocks"]
        and not ev["changes"]
    )
    refs = set(label["full_refs"].split(",")) if info["full"] else set()
    matches = read(folder / "match_relations.json.gz")
    details, sites = [], {}
    for p in ev["pairs"]:
        k = p["rank"]
        (m,) = matches[p["complete_identity"]]
        rel, text = m["relation"], ev["relations"][str(k)]
        basis = rel.get("usage_basis", "")
        klass = m["origin"]
        if klass == "condition_coverage":
            klass = basis or (
                "operations"
                if rel["common"]
                else "lexical"
                if rel["anchors"]
                else "source"
            )
        line = {
            "trial": trial,
            "rank": k,
            "kind": klass,
            "usage": int(bool(basis)),
            "arrow": int("<- donor" in text),
            "feed": int("may feed" in text),
        }
        for s in "AB":
            i = p[s]["id"]
            ops = {c["api"] for c in rel["operation_sites"][i]["sites"]}
            sites.setdefault(i, set()).update(ops)
            line.update(
                {
                    s + "_cited": int(f"P{k}{s}" in refs),
                    s + "_kind": p[s]["kind"],
                    s + "_site": int(bool(ops)),
                    s + "_line": int(f"P{k}.{s} L" in text),
                }
            )
        details.append(line)
    info["no_site"] = int(
        any(d[s + "_cited"] and not d[s + "_site"] for d in details for s in "AB")
    )
    info["usage_B"] = sum(d["usage"] * d["B_cited"] for d in details)
    info["no_line"] = int(
        any(d[s + "_cited"] and not d[s + "_line"] for d in details for s in "AB")
    )
    if refs:
        info.update(citation_probe(ev, folder, refs, out / "writer" / trial))
        info.update(joins(ev["pairs"], sites, refs))
    return info, details


def historical(run):
    folder = ROOT.with_name(f"20261214_construct_grounded_{run}")
    plans = {
        (p.parent.name, str(x["rank"])): len(x["pair_ranks"])
        for p in (folder / "plan/cases").glob("*/selection.json")
        for x in read_json(p)
        if "invalid" not in x
    }
    direct = [
        plans[r["case"], r["slot_rank"]]
        for r in rows(folder / "score/evidence.tsv")
        if r["judgment"] == "direct"
    ]
    return {
        "valid_plans_by_citation_count": Counter(plans.values()),
        "direct_representatives_by_citation_count": Counter(direct),
    }


def report(out):
    out.mkdir(parents=True)
    labels = index(Path(f"{STUDY}_evaluation_r04/paired.tsv"))
    data, pairs = [], []
    for case in sorted(cases(), key=lambda c: c["trial"]):
        row, details = audit(case, labels[case["trial"]], out)
        data.append(row)
        pairs.extend(details)
    assert len(data) == len(labels) == len({d["trial"] for d in data})
    valid = [d for d in data if d["full"]]
    cross = [d for d in data if d["structure"] == "cross_pair"]
    gains = [d for d in valid if d["gain"]]
    complete = set().union(*(d.keys() for d in data))
    save(
        out / "cases.tsv",
        [{**d, **dict.fromkeys(sorted(complete - d.keys()), "")} for d in data],
    )
    save(out / "pairs.tsv", pairs)

    def totals(items, fields):
        return {k: sum(d[k] for d in items) for k in fields.split()}

    def counts(items):
        return {
            "trials": len(items),
            "ranks": Counter(d["ranks"] for d in items),
            "min_pairs_by_id": Counter(d["min_pairs_by_id"] for d in items),
            **totals(items, "no_site no_line usage_B refs writer_chars target_chars"),
        }

    def links(items):
        return totals(
            items,
            "same_fragment shared_api either cited_only_api same_fragment_edges shared_api_edges either_edges possible_edges chosen_links shared_chosen empty_cited_pair",
        )

    write_json(
        out / "summary.json",
        {
            "planner_input": {
                v: totals(
                    data,
                    " ".join(
                        v + "_" + k
                        for k in (
                            "plan_bytes",
                            "pairs",
                            "changes",
                            "donor",
                            "directed",
                            "feed",
                        )
                    ),
                )
                for v in ("prior", "local", "full")
            },
            "archived_37": {v: historical(v) for v in ("r01", "r02")},
            "languages": {
                lang: {"trials": len(group), **totals(group, "prior local full gain")}
                for lang in sorted({d["language"] for d in data})
                if (group := [d for d in data if d["language"] == lang])
            },
            "kinds": Counter(p["kind"] for p in pairs),
            "all": totals(pairs, "arrow feed A_line B_line"),
            "usage": totals(
                [d for d in pairs if d["usage"]],
                "usage arrow feed A_site B_site A_line B_line A_cited B_cited",
            ),
            "support": counts(valid),
            "gains": counts(gains),
            "cross": counts(cross),
            "joins": links(cross),
            "joins_gains": links([d for d in cross if d["gain"]]),
        },
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    report(cli.parse_args().out)
