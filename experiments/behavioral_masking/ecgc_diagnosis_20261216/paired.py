"""Rebuild development deliveries through the external lexical intake, without inference."""

import gzip
import json
import pickle
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from eviweave.anchors import SUFFIXES
from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from eviweave.combination_guidance import program_workspace
from eviweave.path_selection import select
from eviweave.usage_closure import TEXT_EXTENSIONS, usage_test_path
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    ROOT,
    SNAPS,
    TRIALS,
    catalog,
    read,
)
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW
from experiments.behavioral_masking.observation_ranking_20261214.trials import collect
from experiments.behavioral_masking.usage_closure_20261214.snapshot import SCRIPT

CASES = ROOT / "20261109_combination_alternatives_n88_r01/cases"


def rebuild(sid, out, *, promote=False):
    started = monotonic()
    case = read_json(CASES / sid / "case.json")
    case = dict(
        model="dev", **{k: case[k] for k in ("task", "trial", "patch", "trajectory")}
    )
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        collect(case, folder)
        trial = folder / "dev" / (case["trial"] + ".json.gz")
        d = read(trial)
        s = d["state"]
        request = {
            "base": s["base"],
            "changed": s["changed"],
            "patch": Path(case["patch"]).read_bytes().decode(),
            "extensions": sorted(TEXT_EXTENSIONS),
        }
        run = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network",
                "none",
                "-i",
                "--entrypoint",
                "python3",
                "-w",
                "/app",
                d["image"],
                "-I",
                "-c",
                SCRIPT,
            ],
            input=json.dumps(request).encode(),
            stdout=subprocess.PIPE,
            check=True,
            timeout=240,
        )
        snap = folder / "snap.json.gz"
        with gzip.open(snap, "xb", compresslevel=1) as stream:
            stream.write(run.stdout)
        if promote:
            return expand_files(sid, out, case, d, snap, started)
        _, _, _, _, _, _, full = catalog(case, trial, snap, folder)
    return analyze(sid, out, started, full, {})


def analyze(sid, out, started, full, extra):
    ws, programs, sites, prior, issue, sources = full
    ws = program_workspace(ws, programs, sites)
    proposals = []

    def prepare(system, text):
        proposals.append({"system": system, "text": text})

    study = {}
    selected = select(
        ws,
        programs,
        sites,
        prior,
        issue,
        sources,
        observed={},
        issues=[],
        study=study,
        prepare=prepare,
        callback_check=CallbackCheck(),
    )
    dest = out / sid
    for key, rows in [
        ("choices", selected),
        ("uses", ws["uses"]),
        ("program", study["program"]),
        ("questions", proposals),
    ]:
        write_json(dest / (key + ".json"), rows)
    stats = dict(
        **extra,
        key=sid,
        n=len(selected),
        kind=Counter(p["kind"] for p in programs),
        workspace=len(ws["uses"]),
        candidates=study["raw"],
        program=len(study["program"]),
        questions=len(proposals),
        seconds=round(monotonic() - started, 2),
    )
    write_json(dest / "stats.json", stats)
    return stats


def trial_paths(case):
    name = case["trial"] + ".json.gz"
    if any(c["trial"] == case["trial"] for c in read_json(TRIALS / "trials.json")):
        (snap,) = [path / name for path in SNAPS if (path / name).is_file()]
        return TRIALS / case["model"] / name, snap
    return TRIALS.parent / "20261215_ecgc_all_inputs_r01" / case[
        "model"
    ] / name, TRIALS.parent / "20261215_ecgc_all_snapshot_r01" / name


def expanded(sid, out):
    started = monotonic()
    case = deliveries()[sid]
    trial, snap = trial_paths(case)
    data = read(trial)
    return expand_files(sid, out, case, data, snap, started)


def expand_files(sid, out, case, data, snap, started):
    full_state = read(snap)["files"]
    state = data["state"]
    missing = {
        p: s
        for p, s in full_state.items()
        if usage_test_path(p) and Path(p).suffix in SUFFIXES and p not in state["files"]
    }
    changed = {"/app/" + p for p in state["changed"]}
    assert not set(missing) & changed
    extra = {"old_files": len(state["files"]), "extra_tests": len(missing)}
    state["files"].update(missing)
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        synthetic = folder / "expanded.json.gz"
        with gzip.open(synthetic, "wt", compresslevel=1) as f:
            json.dump(data, f)
        key, _, _, _, _, _, full = catalog(case, synthetic, snap, folder)
        assert sid.startswith("S") or key == sid
    return analyze(sid, out, started, full, extra)


def main(out, keys, promote=False):
    out.mkdir()
    with ProcessPoolExecutor(6) as pool:
        futures = [
            pool.submit(rebuild, s, out, promote=promote)
            if s.startswith("S")
            else pool.submit(expanded, s, out)
            for s in keys
        ]
        for f in as_completed(futures):
            row = f.result()
            print(row["key"], row["seconds"], row["n"], flush=True)


def subset():
    return {
        r["key"]: r
        for r in read_rows(ROOT / "20261216_ecgc_order_transfer_r01/cases.tsv")
    }


# Held out during program recovery. Each tuple records a named failure number
# supported by the dev instruction, plus the reviewed lexical rank in that case.
REVIEW = {
    "S005": ([1], 4),
    "S007": ([1], 2),
    "S013": ([1], 6),
    "S014": ([7, 8], 1),
    "S018": ([1, 2], 1),
    "S020": ([4], 0),
    "S030": ([1, 2, 3, 4, 5], 1),
    "S034": ([3], 5),
    "S038": ([1], 0),
    "S040": ([1], 1),
    "S042": ([2, 5], 1),
    "S043": ([1], 1),
    "S047": ([2], 1),
    "S066": ([1], 1),
    "S072": ([1], 10),
    "S083": ([4, 5], 1),
}


def compare(out, recovery, *panels):
    out.mkdir()
    meta = subset()
    scores = {
        i["key"]: i
        for i in read_rows(ROOT / "20261216_ecgc_paths_coverage_r02/coverage.tsv")
    }
    targets = {
        i["key"]: i
        for i in read_rows(ROOT / "20261215_ecgc_all_outcomes_r03/targets.tsv")
    }
    base = ROOT / "20261216_ecgc_paths_domain_r06"
    dev = {
        k: read_json(CASES / k / "case.json")
        for k, i in meta.items()
        if i["group"] == "dev"
    }
    assert set(REVIEW) == {k for k in dev if json.loads(scores[k]["confirmed"])}
    drows = []
    for k in dev:
        original = read_json(base / k / "stats.json")
        before = read_json(base / k / "choices.json")
        after = read_json(recovery / k / "choices.json")
        stats = read_json(recovery / k / "stats.json")
        available = {r["text"] for r in read_json(recovery / k / "uses.json")}
        uses = {r["label"]: r for r in read_json(base / k / "uses.json")}
        h = json.loads(scores[k]["confirmed"])
        witness = before[h[0] - 1] if h else None
        hit = REVIEW[k][1] if h else 0
        if hit:
            assert after[hit - 1]["rank"] == hit
        drows.append(
            {
                "key": k,
                "task": meta[k]["task"],
                "programs": meta[k]["programs"],
                "lexical_programs": sum(stats["kind"].values()),
                "raw": original["candidates"],
                "lexical_raw": stats["candidates"],
                "unique": original["unique"],
                "lexical_unique": stats["program"],
                "before": len(before) - int(original["question"]),
                "after": len(after),
                "reviewed_before": h[0] if h else 0,
                "reviewed_after": hit,
                "host_unchanged": uses[witness["host"]]["text"] in available
                if h
                else "",
                "donor_unchanged": uses[witness["donor"]]["text"] in available
                if h
                else "",
                "question": stats["questions"],
            }
        )
    save(out / "dev.tsv", drows)
    tr = deliveries()
    peers = []
    comparisons = []
    additions = []
    for k, info in meta.items():
        if info["group"] == "dev":
            continue
        t = targets[k]
        patch = sha256(Path(tr[k]["patch"]).read_bytes()).hexdigest()
        assert t["patch_sha256"] == patch
        failures = {
            v["name"]: v
            for v in read_json(t["ctrf"])["results"]["tests"]
            if v["status"] == "failed"
        }
        examples = [s for s, z in dev.items() if z["task"] == info["task"]]
        matches = []
        known = []
        identical = []
        for sid in examples:
            case = dev[sid]
            existing = read_json(CASES / sid / "evaluation_failures.json")[
                "failed_tests"
            ]
            if sha256(Path(case["patch"]).read_bytes()).hexdigest() == patch:
                identical.append(sid)
            for ix, old in enumerate(existing, 1):
                if old["name"] not in failures:
                    continue
                pair = f"{sid}#{ix}"
                matches.append(pair)
                if sid in REVIEW and ix in REVIEW[sid][0]:
                    known.append(pair)
                    comparisons.append(
                        {
                            "key": k,
                            "pair": pair,
                            "test": old["name"],
                            "dev_error": old["message"][:180],
                            "external_error": failures[old["name"]]["message"][:180],
                            "ctrf": t["ctrf"],
                        }
                    )
        peers.append(
            {
                "key": k,
                "group": info["group"],
                "model": info["model"],
                "task": info["task"],
                "dev": ",".join(examples),
                "same_patch": ",".join(identical),
                "dev_hit": any(x in REVIEW for x in examples),
                "shared_name_count": len(matches),
                "matched_witness": ",".join(known),
                "valid": scores[k]["valid"],
                "confirmed": scores[k]["confirmed"],
            }
        )
        if examples and panels:
            (d,) = [p / k for p in panels if (p / k / "stats.json").exists()]
            with gzip.open(
                ROOT / "20261215_ecgc_completion_catalog_r01" / k / "catalog.pkl.gz",
                "rb",
            ) as f:
                _, programs, *_ = pickle.load(f)
            s = read_json(d / "stats.json")
            orig = read_json(base / k / "stats.json")
            additions.append(
                {
                    "key": k,
                    "model": info["model"],
                    "task": info["task"],
                    "named_or_changed": s["old_files"],
                    "extra_test_files": s["extra_tests"],
                    "repository_tests": sum(
                        p["kind"] == "repository_test" for p in programs
                    ),
                    "expanded_tests": s["kind"].get("repository_test", 0),
                    "programs": len(programs),
                    "expanded_programs": sum(s["kind"].values()),
                    "raw": orig["candidates"],
                    "expanded_raw": s["candidates"],
                    "before": orig["n"] - int(orig["question"]),
                    "after": s["n"],
                    "questions": s["questions"],
                    "folder": str(d),
                }
            )
    save(out / "paired.tsv", peers)
    save(out / "common.tsv", comparisons)
    if panels:
        save(out / "expanded.tsv", additions)
    print("dev", len(drows), "extern", len(peers), "expanded", len(additions))


if __name__ == "__main__":
    if sys.argv[1] == "compare":
        compare(*map(Path, sys.argv[2:]))
    else:
        promote = "--expand-dev" in sys.argv
        main(
            Path(sys.argv[1]),
            sys.argv[3 if promote else 2 :] or read_json(FLOW / "inputs.json")["cases"],
            promote,
        )
