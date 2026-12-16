"""Check material identity and coverage before looking at any verifier outcomes."""

import argparse
import ast
import csv
import gzip
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

from eviweave.artifacts import write_json


def read_archive(path):
    with gzip.open(path) as stream:
        return json.load(stream)


def read_then_write(text):
    """Flag a repeated Python path expression, not a semantic judgement."""
    try:
        root = ast.parse(text)
    except SyntaxError:
        return "parse_error"
    reads, writes = {}, {}
    for node in ast.walk(root):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        if name not in {
            "read",
            "write",
            "read_text",
            "write_text",
            "read_bytes",
            "write_bytes",
        }:
            continue
        target = node.func.value
        if name in {"read", "write"}:
            if (
                not isinstance(target, ast.Call)
                or not target.args
                or ast.unparse(target.func) not in {"open", "io.open"}
            ):
                continue
            target = target.args[0]
        key = ast.dump(target)
        at = (node.lineno, node.col_offset)
        if name.startswith("read"):
            reads[key] = min(at, reads.get(key, at))
        else:
            writes[key] = max(at, writes.get(key, at))
    return (
        "read_then_write"
        if any(reads[k] < writes[k] for k in reads.keys() & writes.keys())
        else None
    )


def audit(path, previous):
    doc = read_archive(path)
    agents = [p for p in doc["material"] if p["agent_eligible"]]
    programs = {p["id"]: p for p in doc["material"]}
    assert len(programs) == len(doc["material"]) == len(doc["analyses"])
    assert all(
        not p.get("execution_refs") and not p.get("execution_actions")
        for p in programs.values()
    )
    assert not doc["attachments"]
    sources = doc["evidence"]["sources"]
    assert all(sources[p["source"]]["sha256"] == p["sha256"] for p in agents)
    origins = Counter(sources[p["source"]]["origin"]["kind"] for p in agents)
    pairs = [(c["A"], c["B"]) for c in doc["candidates"] if c["B"] is not None]
    assert len(set(pairs)) == len(pairs) <= 10
    assert all(a != b and programs[a]["agent_eligible"] for a, b in pairs)
    texts = {(p["path"], p["text"]) for p in agents}
    row = {k: doc["case"][k] for k in ("model", "task", "trial")}
    risks = {}
    for p in agents:
        if (
            p["kind"] == "direct_script"
            and p["path"].endswith(".py")
            and (why := read_then_write(p["text"]))
        ):
            risks[p["id"]] = {"source": p["source"], "flag": why}
    editors = {k for k, r in risks.items() if r["flag"] == "read_then_write"}
    row.update(
        editor_flags=len(editors),
        flagged_pairs=sum(a in editors or b in editors for a, b in pairs),
        selected_parse_errors=sum(
            k not in editors and any(k in pair for pair in pairs) for k in risks
        ),
        author_programs=len(agents),
        submitted=origins["submitted"],
        inline=origins["inline_script"],
        literal=origins["shell_literal"],
        repo_peer=sum(p["kind"] == "repository_test" for p in programs.values()),
        qualified=len(doc["qualified"]),
        pairs=len(pairs),
        empty=doc.get("empty_reason", ""),
        repeated_agent_text=len(agents) - len(texts),
        same_pair_text=sum(
            programs[a]["text"] == programs[b]["text"] for a, b in pairs
        ),
        scripts_selected=sum(
            sources[programs[a]["source"]]["origin"]["kind"] != "submitted"
            for a, b in pairs
        ),
        repo_selected=sum(programs[b]["kind"] == "repository_test" for a, b in pairs),
    )
    if previous:
        old = read_archive(previous / path.parent.name / path.name)
        assert (
            old["case"] == doc["case"]
            and old["base"] == doc["base"]
            and old["patch_sha256"] == doc["patch_sha256"]
        )
        old_pairs = [(c["A"], c["B"]) for c in old["candidates"] if c["B"] is not None]
        row.update(
            new_entries=len(doc["evidence"].get("additional_entries", {})),
            old_agents=sum(p["agent_eligible"] for p in old["material"]),
            old_pairs=len(old_pairs),
            old_empty=old.get("empty_reason", ""),
            rank_changed=int(old_pairs != pairs),
        )
    flags = [
        {
            **{k: row[k] for k in ("model", "task", "trial")},
            "program": key,
            **r,
            "original_ranks": ",".join(
                str(c["rank"])
                for c in doc["candidates"]
                if c["B"] is not None and key in (c["A"], c["B"])
            ),
        }
        for key, r in risks.items()
    ]
    return row, flags


def summary(rows):
    return {
        "trials": len(rows),
        "tasks": len({r["task"] for r in rows}),
        "empty": dict(Counter(r["empty"] for r in rows if r["empty"])),
        "totals": {
            k: sum(r[k] for r in rows) for k, v in rows[0].items() if isinstance(v, int)
        },
        "trials_with": {
            k: sum(bool(r[k]) for r in rows)
            for k, v in rows[0].items()
            if isinstance(v, int)
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        results = list(
            workers.map(
                partial(audit, previous=args.previous),
                sorted(args.domain.glob("*/*.json.gz")),
            )
        )
    rows = [row for row, _ in results]
    flags = [f for _, group in results for f in group]
    for name, records in [("domain", rows), ("flags", flags)]:
        with (args.out / f"{name}.tsv").open("x") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=list(records[0])
                if records
                else [
                    "model",
                    "task",
                    "trial",
                    "program",
                    "source",
                    "flag",
                    "original_ranks",
                ],
                delimiter="\t",
            )
            writer.writeheader()
            writer.writerows(records)
    grouped = {
        m: summary([r for r in rows if r["model"] == m])
        for m in sorted({r["model"] for r in rows})
    }
    write_json(args.out / "summary.json", grouped)
    print(grouped)
