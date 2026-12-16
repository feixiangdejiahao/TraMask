"""Use exact submission snapshots and lexical trajectory inputs. No outcome inputs."""

import argparse
import gzip
import pickle
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path
from time import monotonic

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import panel
from eviweave.material_combinations import validation_candidates, validation_domain
from eviweave.operation_contexts import operation_sites
from eviweave.path_selection import select
from eviweave.semantic_selection.evidence import EvidenceSearch, SemanticEvidence
from eviweave.usage_closure import UsageContext
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TASKS,
    TRIALS,
    read,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import (
    ACCEPTANCE,
    _prompt_panel,
    message,
)
from experiments.behavioral_masking.observation_ranking_20261214.static import recover

ROOT = TRIALS.parent
SNAPS = [
    ROOT / "20261214_usage_closure_snapshot_r01",
    ROOT / "20261214_usage_closure_transfer_snapshot_r01/data",
]
GLM = "glm-5-3-flash"
RESTRICTED = "pwntools-tube-multiplexing"


def catalog(case, trial, snapshot, output):
    data = read(trial)
    snap = read(snapshot)
    assert (
        data["case"]["trial"] == case["trial"] and snap["head"] == data["state"]["base"]
    )
    patch = Path(case["patch"]).read_bytes()
    assert Path(data["case"]["patch"]).read_bytes() == patch
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    key = sha256(case["trial"].encode()).hexdigest()[:16]
    out = output / key
    out.mkdir()
    agent, stock, sources, submitted, discovery = recover(data)
    context = UsageContext(snap["files"], data["state"]["initial"], None)
    native = validation_domain(
        agent,
        stock,
        sources,
        submitted,
        [],
        issue,
        patch.decode(),
        out,
        EvidenceSearch(SemanticEvidence()),
    )
    sources.update(native["derived_sources"])
    programs, profiles, links, selected, prior, _, issues = validation_candidates(
        native,
        sources,
        submitted,
        issue,
        patch.decode(),
        data["actions"],
        usage=context,
    )
    sites = [operation_sites(p) for p in profiles]
    ws = panel(programs, sites, links, selected, issue, patch.decode())
    interfaces = {}
    for p in programs:
        if p["kind"] == "interface_projection" and p["path"] not in interfaces:
            raw = sources[p["source"]]["text"].encode()
            assert sha256(raw).hexdigest() == p["sha256"]
            interfaces[p["path"]] = raw
    return (
        key,
        patch,
        discovery,
        issues,
        links,
        selected,
        (ws, programs, sites, prior, issue, list(interfaces.items())),
    )


def process(case, trial, snapshot, output):
    start = monotonic()
    key, patch, discovery, issues, links, selected, full = catalog(
        case, trial, snapshot, output
    )
    ws, programs, sites, prior, issue, interfaces = full
    ws = _prompt_panel(ws, programs, sites, issue)
    out = output / key
    prepare = monotonic()
    errors = []
    stats = {}
    chosen = select(
        ws,
        programs,
        sites,
        prior,
        issue,
        interfaces,
        issues=errors,
        observed={},
        study=stats,
    )
    # An empty U domain cannot bind any legal proposal.
    eligible = bool(ws["indices"]) and len(ws["uses"]) > 1
    system = ACCEPTANCE
    body = redact(message(issue, ws))
    prompt = (system + "\n\n" + body).encode()
    # Only retain analysis objects used by path selection.
    indices = set(ws["indices"] + ws["neighbors"])
    payload = (
        ws,
        {i: programs[i] for i in indices},
        {i: sites[i] for i in indices},
        prior,
        issue,
        interfaces,
    )
    with gzip.open(out / "inputs.pkl.gz", "wb", compresslevel=1) as f:
        pickle.dump(payload, f)
    write_json(out / "workspace.json", ws)
    write_json(out / "pure.json", chosen)
    write_json(
        out / "issues.json",
        {
            "interfaces": issues,
            "discovery": {
                k: discovery[k]
                for k in (
                    "discovery_issues",
                    "agent_unresolved",
                    "repository_unresolved",
                )
            },
            "projection": errors,
        },
    )
    write_json(out / "request.json", {"system": system, "prompt": body})
    row = {
        **{k: case[k] for k in ("trial", "task", "model")},
        "key": key,
        "patch_sha256": sha256(patch).hexdigest(),
        "request_sha256": sha256(prompt).hexdigest(),
        "characters": len(system) + len(body),
        "programs": len(programs),
        "interfaces": len(interfaces),
        "pairs": len(selected),
        "links": len(links),
        "hosts": len(ws["indices"]),
        "neighbors": len(ws["neighbors"]),
        "uses": len(ws["uses"]),
        "raw": stats["raw"],
        "paths": len(stats["program"]),
        "bindings": stats["bindings"],
        "pure": len(chosen),
        "needs_contract": stats["needs_contract"],
        "eligible": eligible,
        "projection_issues": len(errors),
        "prepare_s": round(prepare - start, 3),
        "select_export_s": round(monotonic() - prepare, 3),
    }
    write_json(out / "stats.json", row)
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--glm", type=Path)
    p.add_argument("--inputs", type=Path)
    p.add_argument("--snapshots", type=Path)
    p.add_argument("--workers", type=int, default=24)
    p.add_argument("--only", nargs="+")
    p.add_argument("--omit", nargs="+", default=[])
    a = p.parse_args()
    originals = read_json(TRIALS / "trials.json")
    existing = {c["trial"] for c in originals}
    snapshots = {f.name: f for d in SNAPS for f in d.glob("*.json.gz")}
    if a.glm:
        cases = [r for r in read_json(a.glm) if r["trial"] not in existing]
    else:
        cases = originals
    jobs = []
    for c in cases:
        task = c["task"]
        if task == RESTRICTED or (a.only and task not in a.only) or task in a.omit:
            continue
        name = c["trial"] + ".json.gz"
        t = (a.inputs if a.glm else TRIALS) / c["model"] / name
        snapshot = a.snapshots / name if a.glm else snapshots[name]
        jobs.append((c, t, snapshot, a.out))
    jobs.sort(key=lambda j: j[1].stat().st_size, reverse=True)
    a.out.mkdir()
    write_json(a.out / "trials.json", [c for c, _, _, _ in jobs])
    result = []
    with ProcessPoolExecutor(a.workers) as pool:
        requests = {pool.submit(process, *job): job[0] for job in jobs}
        for f in as_completed(requests):
            r = f.result()
            print(
                len(result) + 1,
                r["trial"],
                r["hosts"],
                r["pure"],
                r["prepare_s"],
                flush=True,
            )
            result.append(r)
    write_json(a.out / "summary.json", sorted(result, key=lambda r: r["trial"]))


if __name__ == "__main__":
    main()
