"""Measure an enumeration dependency without ever using assessment labels for generation."""

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

from eviweave import behavior_paths as bp
from eviweave import path_selection as ps
from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_enumeration_20261216.report import signature
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs

ROOT = Path("results/behavioral_masking")
PANEL = ROOT / "20261216_ecgc_contrast_panel_r09"
LABELS = ROOT / "20261216_ecgc_entry_audit_r01/known.tsv"


def replay(args, manifest, observed, mode):
    paths = Counter()
    real_routes, real_observed = bp.consumption_paths, ps._observed

    def routes(index):
        if mode == "no_routes":
            return
        for path in real_routes(index):
            if mode == "terminals" and len(path.calls) > 1:
                continue
            label = path.calls[0][0]
            if label.startswith("U") and index.uses[label]["kind"] in ps.HOSTS:
                paths["host"] += 1
                paths["multi"] += int(len(path.calls) > 1)
                paths["state"] += int("state" in path.kinds)
            yield path

    def observed_facts(*a, **kw):
        for kind, edit, path in real_observed(*a, **kw):
            if mode == "no_transfers" and kind == "changes/_transfers":
                continue
            yield kind, edit, path

    study = {}
    with (
        patch.object(ps, "_observed", observed_facts),
        patch.object(bp, "consumption_paths", routes),
    ):
        ranked = ps.select(
            *args,
            observed=observed,
            issues=[],
            study=study,
            callback_check=CallbackCheck(manifest) if manifest else None,
        )
    counts = Counter(study["origins"])
    assert len(ranked) <= 10 and sum(counts.values()) == study["raw"]
    return (
        ranked,
        study["program"],
        {
            "raw": counts,
            "paths": paths,
            "by_rank": [c["generator"] for c in ranked],
            "pool": Counter(c["generator"] for c in study["program"]),
        },
    )


def run(job):
    key, external, output, panel = job
    result = {}
    for mode in ("baseline", "no_routes", "terminals", "no_transfers"):
        ranked, pool, data = replay(*inputs(key, external), mode)
        if mode == "baseline":
            assert json.loads(json.dumps(pool)) == read_json(
                panel / key / "program.json"
            )
            assert json.loads(json.dumps(ranked)) == read_json(
                panel / key / "choices.json"
            )
            assert (
                sum(data["raw"].values())
                == read_json(panel / key / "stats.json")["candidates"]
            )
            base = ranked
            base_pool = pool
        keys = {signature(c): c["rank"] for c in ranked}
        data["kept"] = [keys.get(signature(c)) for c in base]
        data["exact_pool"] = pool == base_pool
        data["exact_top"] = ranked == base
        data["top"] = len(ranked)
        data["pool_n"] = len(pool)
        data["raw_n"] = sum(data["raw"].values())
        result[mode] = data
    write_json(output / (key + ".json"), result)
    print(key, flush=True)


def report(dest, panel):
    totals, families, cases, known = {}, {}, [], []
    labelled = {}
    for label in read_rows(LABELS):
        labelled.setdefault(label["key"], set()).add(int(label["rank"]))
    for key, stats in read_json(panel / "summary.json").items():
        split = "external" if stats["external"] else "dev"
        base = read_json(PANEL / key / "choices.json")
        signatures = {signature(base[i - 1]) for i in labelled.get(key, ())}
        ref = {
            r["rank"]
            for r in read_json(panel / key / "choices.json")
            if signature(r) in signatures
        }
        data = read_json(dest / (key + ".json"))
        for mode, record in data.items():
            matched = [r for r in ref if record["kept"][r - 1]]
            top = Counter(record["by_rank"])
            row = {
                "key": key,
                "split": split,
                "mode": mode,
                "raw": record["raw_n"],
                "pool": record["pool_n"],
                "top": record["top"],
                "base_kept": sum(bool(x) for x in record["kept"]),
                "pool_identical": int(record["exact_pool"]),
                "top_identical": int(record["exact_top"]),
                "empty": int(not record["pool_n"]),
                "known": len(matched),
                "confirmed": int(bool(matched)),
                "empty_with_multi": int(
                    not record["pool_n"] and bool(record["paths"].get("multi"))
                ),
                "multi": record["paths"].get("multi", 0),
                "routes": record["paths"].get("host", 0),
            }
            cases.append(row)
            totals.setdefault((split, mode), Counter()).update(
                {k: v for k, v in row.items() if isinstance(v, int)}
            )
            for name, n in record["raw"].items():
                stats = families.setdefault((split, mode, name), Counter())
                stats.update(
                    raw=n,
                    pool=record["pool"].get(name, 0),
                    top=top[name],
                    known=sum(
                        record["by_rank"][record["kept"][r - 1] - 1] == name
                        for r in matched
                    ),
                )
        for rank in sorted(ref):
            known.append(
                {
                    "key": key,
                    "split": split,
                    "rank": rank,
                    "generator": data["baseline"]["by_rank"][rank - 1],
                    **{mode: record["kept"][rank - 1] for mode, record in data.items()},
                }
            )
    save(dest / "cases.tsv", cases)
    save(dest / "known.tsv", known)
    save(
        dest / "totals.tsv",
        [{"split": s, "mode": m, **v} for (s, m), v in sorted(totals.items())],
    )
    save(
        dest / "families.tsv",
        [
            {"split": s, "mode": m, "family": g, **v}
            for (s, m, g), v in sorted(families.items())
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=5)
    params = parser.parse_args()
    params.output.mkdir()
    jobs = [
        (k, r["external"], params.output, params.panel)
        for k, r in read_json(params.panel / "summary.json").items()
    ]
    with ProcessPoolExecutor(params.workers) as pool:
        list(pool.map(run, jobs))
    report(params.output, params.panel)
