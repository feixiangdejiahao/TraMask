"""Replay the production selector from submission snapshots. No assessment inputs."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import read_json
from eviweave.context_material import load_grounded_evidence
from eviweave.grounded_uses import uses
from eviweave.material_combinations import (
    search_combinations,
    write_combination_evidence,
)
from eviweave.material_io import pair_identity
from eviweave.slice_behavior import write_behavior_graph
from eviweave.usage_closure import UsageContext
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TASKS,
    TRIALS,
    cases,
    read,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.observation_ranking_20261214.static import recover
from experiments.behavioral_masking.usage_closure_20261214.pilot import STUDY


def run(c, args):
    started = perf_counter()
    t = c["trial"]
    out = args.out / c["model"] / t
    out.mkdir(parents=True)
    data = read(TRIALS / c["model"] / (t + ".json.gz"))
    issue = (TASKS / c["task"] / "instruction.md").read_text()
    patch = Path(c["patch"]).read_bytes().decode()
    agent, stock, sources, submitted, _ = recover(data)
    snapshot = read(args.snapshots / (t + ".json.gz"))
    assert snapshot["head"] == data["state"]["base"]
    papers = read_json(args.citations) if args.citations else None
    context = UsageContext(
        {} if args.original_pool else snapshot["files"],
        data["state"]["initial"],
        papers,
    )
    before = perf_counter()
    result = search_combinations(
        agent,
        stock,
        sources,
        submitted,
        [],
        issue,
        patch,
        out,
        actions=data["actions"],
        usage=context,
        typescript=args.typescript,
    )
    after = perf_counter()
    write_combination_evidence(out, result)
    write_behavior_graph(out / "unresolved.json.gz", result["unresolved"])
    evidence = load_grounded_evidence(out, issue)
    write_behavior_graph(out / "grounded.json.gz", evidence)
    choices = result["choices"]
    assert len(choices) <= 10
    assert (
        len({frozenset((r["A"], r["B"])) for r in choices})
        == len(choices)
        == len({r["B"] for r in choices})
    )
    body = uses(evidence["pairs"], evidence["relations"])
    (out / "uses.txt").write_text(body)
    pairs = []
    linked = []
    unique = {}
    for rank, (row, pair) in enumerate(zip(choices, evidence["pairs"], strict=True), 1):
        key = row["complete_identity"]
        docs = result["packages"][key]
        assert (
            rank == row["rank"] == pair["rank"]
            and pair_identity(*docs) == key == pair["complete_identity"]
        )
        assert row["A"] != row["B"]
        for k, p in zip("AB", docs, strict=True):
            assert p["id"] == row[k] == pair[k]["id"] and p["text"] == pair[k]["text"]
            unique[p["id"]] = p
            if p["kind"] in {
                "usage_example",
                "cited_example",
                "interface_projection",
                "validation_invocation",
            }:
                src = result["sources"][p["source"]]
                if p["kind"] == "validation_invocation":
                    assert any(
                        x["id"] in p["execution_actions"]
                        and x["command"] == src["text"]
                        for x in data["actions"]
                    )
                elif p["kind"] == "interface_projection":
                    assert src["text"] == data["state"]["files"][p["path"]]
                elif p["kind"] == "cited_example":
                    assert src["text"] == papers[p["path"]]
                else:
                    assert src["text"] == snapshot["files"][p["path"]]
                raw = src["text"].encode()
                assert p["sha256"] == sha256(raw).hexdigest()
                assert p["text"] == "\n".join(raw[a:b].decode() for a, b in p["ranges"])
                if p["kind"] != "validation_invocation":
                    assert p["text"] in body and len(p["text"].encode()) <= 8192
        rel = result["match_relations"][key][0]["relation"]
        if "usage_basis" in rel:
            linked.append(f"P{rank} {rel['usage_basis']}")
        pairs.append((row["A"], row["B"]))
    if args.comparison:
        prior = read_json(args.comparison / (t + ".json"))
        assert pairs == [(p["A"], p["B"]) for p in prior], t
    return {
        "trial": t,
        "model": c["model"],
        "task": c["task"],
        "pairs": len(pairs),
        "programs": len(unique),
        "links": " | ".join(linked),
        "original_bytes": sum(len(p["text"].encode()) for p in unique.values()),
        "uses_bytes": len(body.encode()),
        "search_s": round(after - before, 3),
        "total_s": round(perf_counter() - started, 3),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    cli.add_argument("--snapshots", type=Path, default=Path(f"{STUDY}_snapshot_r01"))
    cli.add_argument("--original-pool", action="store_true")
    cli.add_argument("--citations", type=Path)
    cli.add_argument("--comparison", type=Path)
    cli.add_argument("--typescript", type=Path)
    cli.add_argument("--workers", type=int, default=16)
    args = cli.parse_args()
    args.out.mkdir()
    rows = []
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [pool.submit(run, c, args) for c in cases()]
        for job in as_completed(jobs):
            row = job.result()
            rows.append(row)
            print(row["trial"], row["pairs"], row["links"], flush=True)
    save(args.out / "audit.tsv", sorted(rows, key=lambda r: r["trial"]))
