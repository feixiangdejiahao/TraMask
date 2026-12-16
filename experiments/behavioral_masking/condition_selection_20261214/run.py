"""Run the shipped search, reconstruct exactly what Grounded receives and audit the budget."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import read_json
from eviweave.context_material import load_grounded_evidence
from eviweave.material_combinations import (
    search_combinations,
    write_combination_evidence,
)
from eviweave.material_io import pair_identity
from eviweave.slice_behavior import write_behavior_graph
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TASKS,
    TRIALS,
    cases,
    read,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.observation_ranking_20261214.static import recover


def run(case, out, ts, comparison):
    start = perf_counter()
    trial = case["trial"]
    folder = out / case["model"] / trial
    folder.mkdir(parents=True)
    data = read(TRIALS / case["model"] / (trial + ".json.gz"))
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    patch = Path(case["patch"]).read_bytes().decode()
    agent, stock, sources, submitted, _ = recover(data)
    search = perf_counter()
    result = search_combinations(
        agent,
        stock,
        sources,
        submitted,
        [],
        issue,
        patch,
        folder,
        typescript=ts,
        actions=data["actions"],
    )
    end = perf_counter()
    write_combination_evidence(folder, result)
    write_behavior_graph(folder / "unresolved.json.gz", result["unresolved"])
    evidence = load_grounded_evidence(folder, issue)
    write_behavior_graph(folder / "grounded.json.gz", evidence)
    choices = result["choices"]
    assert len(choices) <= 10
    assert (
        len({frozenset((r["A"], r["B"])) for r in choices})
        == len(choices)
        == len({r["B"] for r in choices})
    )
    current = []
    delivered = {}
    for rank, (pick, pair) in enumerate(
        zip(choices, evidence["pairs"], strict=True), 1
    ):
        assert rank == pick["rank"] == pair["rank"]
        docs = result["packages"][pick["complete_identity"]]
        assert (
            pair_identity(*docs)
            == pick["complete_identity"]
            == pair["complete_identity"]
        )
        for k, program in zip("AB", docs, strict=True):
            assert program["id"] == pick[k] and program["text"] == pair[k]["text"]
            delivered[pick[k]] = program
            if program["kind"] in {"validation_invocation", "interface_projection"}:
                src = result["sources"][program["source"]]
                raw = src["text"].encode()
                assert program["text"] == "\n".join(
                    raw[a:b].decode() for a, b in program["ranges"]
                )
                if program["kind"] == "interface_projection":
                    assert submitted[program["path"]] == src["sha256"]
                else:
                    assert any(
                        a["command"] == src["text"]
                        and a["id"] in program["execution_actions"]
                        for a in data["actions"]
                    )
        current.append((pick["A"], pick["B"]))
    same = ""
    if comparison:
        pilot = read_json(comparison / (trial + ".json"))
        same = int(current == [(r["A"], r["B"]) for r in pilot])
    return {
        "model": case["model"],
        "trial": trial,
        "task": case["task"],
        "pairs": len(current),
        "programs": len(delivered),
        "inputs": sum(p["kind"] == "validation_invocation" for p in delivered.values()),
        "interfaces": sum(
            p["kind"] == "interface_projection" for p in delivered.values()
        ),
        "unique_bytes": sum(len(p["text"].encode()) for p in delivered.values()),
        "same": same,
        "search_s": round(end - search, 3),
        "total_s": round(perf_counter() - start, 3),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--typescript", type=Path)
    p.add_argument("--comparison", type=Path)
    p.add_argument("--workers", type=int, default=16)
    a = p.parse_args()
    a.out.mkdir()
    with ProcessPoolExecutor(a.workers) as pool:
        jobs = [pool.submit(run, c, a.out, a.typescript, a.comparison) for c in cases()]
        records = []
        for job in as_completed(jobs):
            row = job.result()
            print(row["trial"], row["pairs"], row["same"], flush=True)
            records.append(row)
    save(a.out / "audit.tsv", sorted(records, key=lambda r: r["trial"]))
