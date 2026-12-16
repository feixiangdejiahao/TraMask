"""Paired trace experiments on eight pre-specified tasks, varying one input at a time."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from eviweave import contrast_table, linked_trace, llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    SAMPLE,
    sources,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import ROOT


def block(hints):
    lines = [f"P{i} | " + " / ".join(rows) for i, rows in hints.items() if rows]
    return redact("\n\nTENTATIVE STATIC LINKS\n" + "\n".join(lines))


def controls(src):
    evidence = read_json(src / "evidence.json")
    original = read_json(src / "trace/request.json")
    system, user = [m["content"] for m in original["messages"]]
    current = block(evidence["hints"])
    if user.count(current) != 1:
        raise ValueError(f"{src}: unexpected hint block")
    edges = {
        rank: linked_trace.static_hints(doc["code_connections"], support, matches)
        for rank, doc, _, support, matches in sources(src.name, evidence["pairs"])
        if "input_scope" not in doc
    }
    return system, {
        "facts": user.replace(current, block(edges)),
        "none": user.replace(current, ""),
        "definition": user,
    }


def trial(folder, system, user, *, select=False):
    try:
        reply = llm.complete(
            system, user, folder, root=ROOT, timeout=240 if select else 540
        )
    except httpx.HTTPError as exc:
        return type(exc).__name__
    except ValueError as exc:
        if not (folder / "response.json").exists():
            raise
        return str(exc)[:200]
    if select:
        if not isinstance(reply.get("selected"), list) or not reply["selected"]:
            return "missing or empty selected"
        return None
    return contrast_table.malformed(reply)


def measure(root, out):
    plan = read_json(root / "plan/plan.json")
    out.mkdir(parents=True)
    records = []
    with ThreadPoolExecutor(max_workers=18) as workers:
        for start in range(0, len(SAMPLE), 6):
            pending = []
            for sid in SAMPLE[start : start + 6]:
                source = root / "plan/cases" / sid
                system, variants = controls(source)
                pending.append((sid, "actions", source / "trace", None))
                for arm, user in variants.items():
                    folder = out / arm / sid
                    instruction = (
                        contrast_table.GAP_DEFINITION + system
                        if arm == "definition"
                        else system
                    )
                    job = workers.submit(trial, folder, instruction, user)
                    pending.append((sid, arm, folder, job))
            for sid, arm, path, job in pending:
                if arm == "actions":
                    error = plan["rejected_views"].get(sid, {}).get("trace")
                else:
                    error = job.result()
                request = read_json(path / "request.json")
                if request["model"] != llm.MODEL or set(request) & {
                    "thinking",
                    "reasoning_effort",
                }:
                    raise ValueError(f"{path}: wrong model or effort")
                http = path / "http.json"
                records.append(
                    {
                        "case": sid,
                        "arm": arm,
                        "path": str(path),
                        "error": error,
                        "candidates": 0
                        if error
                        else len(read_json(path / "parsed.json")["uses"]),
                        "seconds": read_json(http)["seconds"]
                        if http.exists()
                        else None,
                    }
                )
    table(out / "arms.tsv", records)
    write_json(
        out / "protocol.json",
        {
            "cases": SAMPLE,
            "frozen": str(root),
            "arms": ["actions", "facts", "none", "definition"],
            "scope": "trace only",
        },
    )


def select_again(root, out):
    """Hold the original proposals fixed, introduce the definition only at selection."""
    out.mkdir(parents=True)

    def one(sid):
        src = root / "plan/cases" / sid
        request = read_json(src / "design/request.json")
        system, user = [m["content"] for m in request["messages"]]
        folder = out / sid
        error = trial(folder, contrast_table.GAP_DEFINITION + system, user, select=True)
        request["messages"][0]["content"] = contrast_table.GAP_DEFINITION + system
        if request != read_json(folder / "request.json"):
            raise ValueError(f"{sid}: other input changes")
        before = read_json(src / "selection.json")

        def ids(groups):
            return " ".join(
                str(i) for q in groups if "invalid" not in q for i in q["row_ids"]
            )

        row = {"case": sid, "original": ids(before), "definition": None, "error": error}
        if not error:
            after = contrast_table.experiments(
                read_json(src / "suggestions.json"),
                read_json(src / "evidence.json"),
                read_json(folder / "parsed.json")["selected"],
            )
            write_json(folder / "selection.json", after)
            row["definition"] = ids(after)
        return row

    with ThreadPoolExecutor(6) as pool:
        table(out / "selected.tsv", list(pool.map(one, SAMPLE)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--selection", action="store_true")
    args = parser.parse_args()
    if args.selection:
        select_again(args.run, args.out)
    else:
        measure(args.run, args.out)
