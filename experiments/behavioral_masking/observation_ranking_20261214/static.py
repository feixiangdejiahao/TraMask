"""Recover a static validation domain. Lexical mentions never imply execution."""

import argparse
import gzip
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from eviweave.anchors import SUFFIXES
from eviweave.program_ranking import public_guidance
from eviweave.program_search import search_program_pairs
from eviweave.rust_footprints import source_footprints
from eviweave.source_parameter_relations import source_parameter_model
from eviweave.validation_materials import validation_candidates
from eviweave.validation_programs import (
    recover_validation_programs,
    repository_test_programs,
)
from experiments.behavioral_masking.observation_ranking_20261214.capture import (
    collect_inputs,
)
from experiments.behavioral_masking.observation_ranking_20261214.entrypoints import (
    supplement,
)
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS


def catalog(data):
    state = data["state"]
    actions = [a["id"] for a in data["actions"]]
    changed = {"/app/" + path for path in state["changed"]}
    sources = []

    def add(path, text, kind, authored, initial, creator=None, mentions=()):
        if not text or Path(path).suffix not in SUFFIXES:
            return
        sid = f"{data['case']['trial']}:{len(sources)}"
        sources.append(
            {
                "id": sid,
                "path": path,
                "raw": text.encode(),
                "initial": initial.encode() if initial is not None else None,
                "authored": authored,
                "kind": kind,
                "creator": creator,
                "consumed_actions": mentions,
                "runner_actions": [],
                "writes_code": False,
            }
        )

    for path, text in state["files"].items():
        add(path, text, "submitted", path in changed, state["initial"].get(path))
    for row in data["scripts"]:
        add(
            row["path"],
            row["text"],
            "inline_script",
            True,
            None,
            row["action_id"],
            [row["action_id"]],
        )
    for row in data["writes"]:
        path, text = row["path"], row["content"]
        start = actions.index(row["action_id"])
        stop = next(
            (
                actions.index(m["action_id"])
                for m in data["mutations"]
                if m["path"] == path and actions.index(m["action_id"]) > start
            ),
            len(actions),
        )
        before = (
            state["initial"].get(path) if path in changed else state["files"].get(path)
        )
        add(
            path,
            text,
            "shell_literal",
            True,
            before,
            row["action_id"],
            actions[start:stop],
        )
    return sources


def recover(data):
    versions = catalog(data)
    identified = validation_candidates(versions, data["actions"], {})
    additions = supplement(versions, data["actions"], identified)
    identified["candidates"].extend(additions)
    mentions = {}
    for index, row in enumerate(identified["candidates"]):
        row["id"] = f"c{index}"
        mentions[row["id"]] = row["execution_actions"]
        row["execution_actions"] = []
    owners = {c["source"] for c in identified["candidates"]}
    submitted = {s["id"] for s in versions if s["kind"] == "submitted"}
    files = {s["id"]: s for s in versions if s["id"] in submitted | owners}
    sources = {
        sid: {
            "path": s["path"],
            "text": s["raw"].decode(),
            "sha256": sha256(s["raw"]).hexdigest(),
            "origin": {"source": sid, "kind": s["kind"], "creator": s["creator"]},
            "execution_refs": [],
        }
        for sid, s in files.items()
    }
    hashes = {s["path"]: s["sha256"] for sid, s in sources.items() if sid in submitted}
    agent = recover_validation_programs(identified["candidates"], files)
    stock = repository_test_programs(files, discovery_sources=submitted)
    for p in agent["programs"] + stock["programs"]:
        p["execution_refs"] = []
    evidence = {
        "sources": {
            sid: {k: s[k] for k in ("origin", "path", "sha256")}
            for sid, s in sources.items()
        },
        "lexical_mentions": mentions,
        "additional_entries": {c["id"]: c["basis"] for c in additions},
        "discovery_issues": identified["issues"],
        "agent_unresolved": agent["unresolved"],
        "repository_unresolved": stock["unresolved"],
        "excluded": agent["excluded"],
    }
    return agent["programs"], stock["programs"], sources, hashes, evidence


def capture_trial(file, out):
    start = perf_counter()
    with gzip.open(file) as stream:
        data = json.load(stream)
    case = data["case"]
    patch = Path(case["patch"]).read_bytes().decode()
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    if "patch_error" in data["state"]:
        raise ValueError(
            f"{case['trial']} unmatched patch: {data['state']['patch_error']}"
        )
    agent, stock, sources, hashes, evidence = recover(data)
    result = {
        "case": case,
        "trial_input": str(file),
        "base": data["state"]["base"],
        "patch_sha256": sha256(patch.encode()).hexdigest(),
        "issue_sha256": sha256(issue.encode()).hexdigest(),
        "original_agent_count": len(agent),
        "original_repo_count": len(stock),
        "scope": "static_submitted_named_files_and_shell_literals",
        "evidence": evidence,
    }
    with collect_inputs(result):
        search_program_pairs(
            agent,
            stock,
            selection="validation_usage",
            budget=10,
            guidance=public_guidance(issue, patch),
            source_effects=source_footprints(sources, patch),
            parameter_relations=source_parameter_model(issue, patch, sources),
            sources=sources,
            submitted_sha=hashes,
            source_entry_patch=patch,
        )
    if not agent:
        result["empty_reason"] = "no_authored_validation_recovered"
    elif not result["qualified"]:
        result["empty_reason"] = "no_qualified_pairs"
    elif not any(c["B"] is not None for c in result["candidates"]):
        result["empty_reason"] = "no_pair_nominated"
    result["seconds"] = perf_counter() - start
    with gzip.open(out / file.parent.name / file.name, "xt", compresslevel=1) as stream:
        json.dump(result, stream, ensure_ascii=False, separators=(",", ":"))
    return (
        case["model"],
        case["trial"],
        len(agent),
        len(stock),
        len(result["qualified"]),
        len(result["candidates"]),
        round(result["seconds"], 2),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trials", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--tasks", nargs="+")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    inputs = list(args.trials.glob("*/*.json.gz"))
    if args.tasks:
        inputs = [p for p in inputs if any(p.name.startswith(t) for t in args.tasks)]
    for model in {p.parent.name for p in inputs}:
        (args.out / model).mkdir()
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        jobs = [
            workers.submit(capture_trial, p, args.out)
            for p in sorted(inputs, key=lambda p: -p.stat().st_size)
        ]
        for job in as_completed(jobs):
            print(*job.result(), flush=True)
