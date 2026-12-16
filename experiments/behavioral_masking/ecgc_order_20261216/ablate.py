"""Remove two generators before deduplication. Keep every input and score fixed."""

import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from eviweave import path_selection as selection
from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import program_workspace
from eviweave.consumer_context import interface_sources
from eviweave.consumption import consumption_paths
from eviweave.port_edits import rank_port_edits
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data
from experiments.behavioral_masking.ecgc_order_20261216.perturb import PREFIX, ROOT

REMOVED = {"value_routes", "event_routes"}


def choose(pool, ws, sources, observed, disabled):
    records, issues, study = [], [], {}
    original = selection._observed

    def screened(*args):
        for name, edit, path in original(*args):
            if name in disabled:
                continue
            records.append(
                {
                    "rule": name,
                    "at": edit.at,
                    "source": edit.donor,
                    "slot": edit.slot,
                    "control": edit.control,
                    "variant": edit.variant,
                    "read": edit.read,
                }
            )
            yield name, edit, path

    with patch.object(selection, "_observed", screened):
        chosen = selection.select(
            ws,
            pool["material"],
            pool["sites"],
            pool["prior"],
            pool["issue"],
            sources,
            issues=issues,
            observed=observed,
            study=study,
        )
    assert len(records) == study["raw"] and len(chosen) <= 10
    return {
        "raw": records,
        "counts": Counter(q["rule"] for q in records),
        "distinct": len(study["program"]),
        "selected": chosen,
        "issues": issues,
    }


def anchors(pool, ws, sources, observed):
    programs, sites = pool["material"], pool["sites"]
    idx = selection.Uses(ws, programs, sites, pool["prior"], pool["issue"], observed)
    bindings = selection.input_bindings(idx, sources)
    names = {k: ("A" if k[0] == "U1" else "B") + str(k[1] + 1) for k in idx.calls}
    paths = [
        {
            "calls": [names[k] for k in p.calls],
            "slots": p.slots,
            "kinds": p.kinds,
            "read": idx.text(p.calls[0][0], p.read),
        }
        for p in consumption_paths(idx)
    ]
    return {
        "calls": {name: idx.anchor(k) for k, name in names.items()},
        "bindings": bindings,
        "paths": paths,
    }


def ports(pool, pairs):
    rows = rank_port_edits(
        pool["material"], pool["sites"], pairs, pool["issue"], pool["patch"]
    )
    return {"pair_count": len(pairs), "selected": rows}


def run(sid, inputs, ref):
    pool, panel, _, _, manifest, obs = data(FLOW, sid)
    programs, sites = pool["material"], pool["sites"]
    sources = tuple(interface_sources(programs, BlobStore(manifest.parent / "blobs")))
    a, b = [inputs["sources"][k]["index"] for k in ("A", "B")]
    assert [programs[i]["id"] for i in (a, b)] == [
        inputs["sources"][k]["id"] for k in ("A", "B")
    ]
    fixed = {
        "indices": [a],
        "neighbors": [b],
        "uses": [dict(programs[a], label="U1"), dict(programs[b], label="X1")],
    }
    evidence = anchors(pool, fixed, sources, obs)
    assert json.loads(json.dumps(evidence["calls"])) == ref["calls"]
    results = {"anchors": evidence}
    summary = {}
    expanded = program_workspace(panel, programs, sites)
    for name, ws in [("fixed", fixed), ("panel", panel), ("expanded", expanded)]:
        base = choose(pool, ws, sources, obs, set())
        minus = choose(pool, ws, sources, obs, REMOVED)
        assert [r for r in base["raw"] if r["rule"] not in REMOVED] == minus["raw"]
        if name == "fixed":
            base["previous_offer"] = ref["offer"]
            pairs = [{"a": a, "b": b}]
        else:
            file = "choices.json" if name == "expanded" else "panel.json"
            original = read_json(ROOT / (PREFIX + "domain_r03") / sid / file)
            base["same_as_archive"] = (
                json.loads(json.dumps(base["selected"])) == original
            )
            hosts = set(ws["indices"])
            allowed = hosts | set(ws["neighbors"])
            pairs = [
                r for r in pool["qualified"] if r["a"] in hosts and r["b"] in allowed
            ]
        legacy = ports(pool, pairs)
        results[name] = {"all": base, "ablated": minus, "old_ports": legacy}
        summary[name] = {
            "origin": base["counts"],
            "remaining_raw": len(minus["raw"]),
            "remaining_distinct": minus["distinct"],
            "top": [len(base["selected"]), len(minus["selected"])],
            "old_pairs": len(pairs),
            "old_top": len(legacy["selected"]),
        }
    results["old_pool"] = ports(pool, pool["qualified"])
    return summary, results


def main(out):
    inputs = read_json(ROOT / "20261216_ecgc_order_perturb_r01/perturb.json")
    panel = read_json(ROOT / (PREFIX + "panel_r05/inputs.json"))["cases"]
    summary, cases = {}, {}
    for sid, row in inputs.items():
        summary[sid], cases[sid] = run(sid, row, panel[sid])
        print(sid, summary[sid]["expanded"], flush=True)
    out.mkdir()
    for sid, report in cases.items():
        write_json(out / (sid + ".json"), report)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
