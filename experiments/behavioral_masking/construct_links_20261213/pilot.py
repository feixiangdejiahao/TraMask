"""Paired planning-only pilot on the identical blind requests from the default run."""

import argparse
import gzip
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from eviweave import linked_trace, llm, witness
from eviweave.artifacts import read_json, write_json
from eviweave.paired_transfer import pair_suggestions
from eviweave.transfer import malformed_uses
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import (
    RESULTS_BM,
    ROOT,
    upstream_pair_file,
)

DEFAULT = RESULTS_BM / "20261213_construct_default_r01" / "plan" / "cases"
TOP = RESULTS_BM / "20261119_source_dependency_generalization_n88_r02/cohort/cases"
LATER = RESULTS_BM / "20261128_semantic_evidence_selection_r01/final"
SAMPLE = ["S006", "S019", "S030", "S043", "S045", "S054", "S064", "S085"]


def archive(path):
    with gzip.open(path, "rt") as f:
        return json.load(f)


def sources(sid, pairs, *, align_carriers=False):
    """Recover directed pairs from the actual cohort, never joining ranks across runs."""
    root = TOP / sid
    portfolio = root / "portfolio/cases" / sid
    choices = {r["rank"]: r for r in read_json(portfolio / "choices.json")}
    packages = archive(portfolio / "packages.json.gz")
    related = archive(LATER / sid / "match_relations.json.gz")
    if align_carriers:
        newer = archive(LATER / sid / "packages.json.gz")
        aligned = {(a["id"], b["id"]): k for k, (a, b) in newer.items()}
    supports = [
        row
        for name in ("control", "component_grafts")
        for row in archive(root / "native/cases" / sid / f"{name}_evidence.json.gz")
    ]
    for pair in pairs:
        rank = pair["rank"]
        doc = read_json(upstream_pair_file(sid, rank))
        pick = choices[rank]
        identity = pick["complete_identity"]
        assert all(doc[key] == pair[key] for key in "AB")
        if "pair_identity" in doc:
            assert doc["pair_identity"] == identity
        else:
            for key, src in zip("AB", packages[identity], strict=True):
                assert all(
                    doc[key][field] == src[field]
                    for field in ("name", "path", "kind", "text", "ranges")
                )
        support = [r for r in supports if (r["A"], r["B"]) == (pick["A"], pick["B"])]
        relation_key = identity
        if align_carriers and "input_scope" not in doc and identity not in related:
            other = aligned.get((pick["A"], pick["B"]))
            if other and all(
                {
                    k: v
                    for k, v in a.items()
                    if k not in {"carrier_ids", "agent_carrier_ids"}
                }
                == {
                    k: v
                    for k, v in b.items()
                    if k not in {"carrier_ids", "agent_carrier_ids"}
                }
                for a, b in zip(packages[identity], newer[other], strict=True)
            ):
                relation_key = other
        matches = [
            m
            for m in related.get(relation_key, [])
            if all(m["relation"][key] == pick[key] for key in "AB")
        ]
        yield rank, doc, pick, support, matches


def inputs(sid):
    def message(group):
        return read_json(DEFAULT / sid / group / "request.json")["messages"][1][
            "content"
        ]

    factors = message("factors")
    issue = factors.split("\n\nREQUEST\n", 1)[1]
    start, end = f"REQUEST\n{issue}\n\n", f"\n\nREQUEST\n{issue}"
    trace, patch = message("trace"), message("decisions")
    for text in (trace, patch):
        assert text.startswith(start) and text.endswith(end)
    hints = {
        rank: linked_trace.static_hints(doc["code_connections"], support, matches)
        for rank, doc, pick, support, matches in sources(
            sid, read_json(DEFAULT / sid / "evidence.json")["pairs"]
        )
    }
    return (
        issue,
        (factors, trace[len(start) : -len(end)], patch[len(start) : -len(end)]),
        hints,
    )


def trial(out, sid, arm, item):
    issue, body, hints = item
    dst = out / arm / sid
    evidence = read_json(DEFAULT / sid / "evidence.json")
    prompt = linked_trace.discovery_input(*body, hints if arm == "links" else {})
    for stage in ("discover", "design"):
        system, user = prompt
        folder = dst / stage
        try:
            result = llm.complete(system, redact(user), folder, root=ROOT, timeout=540)
        except httpx.HTTPError as exc:
            write_json(
                dst / "failure.json", {"stage": stage, "error": type(exc).__name__}
            )
            return
        except ValueError as exc:
            if not (folder / "response.json").exists():
                raise
            write_json(dst / "failure.json", {"stage": stage, "error": str(exc)[:180]})
            return
        print(arm, sid, stage, read_json(folder / "http.json")["seconds"], flush=True)
        if stage == "discover":
            error = malformed_uses(result)
            if error:
                write_json(dst / "failure.json", {"stage": stage, "error": error})
                return
            table = pair_suggestions(result, evidence)
            write_json(dst / "suggestions.json", table)
            prompt = witness.choose_input({"issue": issue}, table)
        else:
            selected = witness.experiments(result, evidence, table)
            write_json(dst / "selection.json", selected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    items = {sid: inputs(sid) for sid in SAMPLE}
    out = args.output
    out.mkdir(parents=True)
    for path in (Path(__file__), Path(linked_trace.__file__), Path(witness.__file__)):
        shutil.copyfile(path, out / path.name)
    write_json(
        out / "protocol.json",
        {
            "cases": SAMPLE,
            "model": llm.MODEL,
            "workers": 16,
            "arms": ["plain", "links"],
            "scope": "planning only",
            "source": str(DEFAULT.relative_to(ROOT)),
        },
    )
    with ThreadPoolExecutor(max_workers=16) as pool:
        jobs = []
        for i, (sid, item) in enumerate(items.items()):
            for arm in ("links", "plain") if i % 2 else ("plain", "links"):
                jobs.append(pool.submit(trial, out, sid, arm, item))
        for job in jobs:
            job.result()


if __name__ == "__main__":
    main()
