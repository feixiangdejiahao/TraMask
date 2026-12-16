"""Compare order and joint-interval evidence over fixed perturbations and catalogs."""

import json
from argparse import ArgumentParser
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from functools import partial
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch

from eviweave import path_selection
from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import program_workspace
from eviweave.consumer_context import interface_sources
from eviweave.event_routes import event_routes
from eviweave.role_alignment import syntax_key
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data
from experiments.behavioral_masking.ecgc_order_20261216 import perturb as fixtures
from experiments.behavioral_masking.ecgc_order_20261216.perturb import (
    EDITS,
    PREFIX,
    ROOT,
    index_pair,
    perturb,
)
from experiments.behavioral_masking.ecgc_order_20261216.transfer import (
    CATALOG,
    DEV,
    EXT,
)

ARMS = {"original": None, "order": "order", "interval": "interval"}


def fixed_pair(sid):
    case = read_json(ROOT / (PREFIX + "panel_r05/inputs.json"))["cases"][sid]
    pool, ws, *_ = data(FLOW, sid)
    programs = pool["material"]
    expanded = program_workspace(ws, programs, pool["sites"])
    report, initial = perturb(sid, case, programs, expanded)
    pair = {}
    for side, source in report["sources"].items():
        p = programs[source["index"]]
        pair[side] = p["path"], p["text"], p["kind"]
    issue = case["text"].split("\n\nA [U1] ")[0].removeprefix("PUBLIC REQUEST\n")
    return report, initial, issue, pair


def fixed():
    """Start each edit from exactly the pair used in the previous sensitivity check."""
    sid = "S042"
    report, initial, issue, pair = fixed_pair(sid)
    cases = {"baseline": initial}
    edits = [
        *EDITS[sid],
        ("rename_receiver", "B", "world", "db"),
        ("rename_closure", "B", "Likes", "Links"),
        (
            "other_target",
            "B",
            "player.remove(Likes(apple))",
            "player.remove(Likes(banana))",
        ),
        ("other_factory", "B", "createRemoved()", "createAdded()"),
        ("other_relation", "B", "relation()", "relation({ exclusive: true })"),
        ("other_pool", "B", "createWorld()", "createWorld(1)"),
        ("different_input", "B", "Removed(Likes(apple))", "Removed(Likes(apple), 1)"),
        ("all_reads_changed", "B", "query(Removed(", "query(1, Removed("),
        (
            "host_spacing_one",
            "A",
            "Removed(Likes(apple)))).toHaveLength",
            "Removed( Likes(apple) ))).toHaveLength",
        ),
    ]
    for name, side, old, new in edits:
        path, text, kind = pair[side]
        assert old in text
        altered = pair | {side: (path, text.replace(old, new), kind)}
        cases[name] = index_pair(issue, altered)
    results = {
        name: {
            arm: [asdict(r) for r in event_routes(index, align=setting)]
            for arm, setting in ARMS.items()
        }
        for name, index in cases.items()
    }
    return {"sources": report["sources"], "edits": edits, "results": results}


def host_edits():
    report, _, issue, pair = fixed_pair("S042")
    path, text, kind = pair["A"]
    edits = [
        ("baseline", "", ""),
        ("outer", "world.query(Removed", "world.query( Removed"),
        ("inner", "Removed(Likes(apple))", "Removed( Likes(apple) )"),
        ("other_target", "Removed(Likes(apple))", "Removed(Likes(banana))"),
        ("extra_operand", "Removed(Likes(apple))", "Removed(Likes(apple), 1)"),
    ]
    results = {}
    for name, old, new in edits:
        altered = pair | {"A": (path, text.replace(old, new, 1), kind)}
        results[name] = {}
        for flow in (False, True):
            with patch.object(
                fixtures, "Uses", partial(Uses, syntax_key=syntax_key if flow else None)
            ):
                index = index_pair(issue, altered)
            last = [at for at in index.by_api["query"] if at[0] == "U1"][-1]
            for route in (False, True):
                # Isolate the two equality checks. Production uses the same key.
                with patch.object(index, "syntax_key", syntax_key if route else None):
                    offers = [asdict(r) for r in event_routes(index, align="interval")]
                results[name][f"flow{int(flow)}_route{int(route)}"] = {
                    "event": index.anchor(last),
                    "routes": offers,
                }
    return {"sources": report["sources"], "edits": edits, "results": results}


def host_catalog(panel, sid, args):
    stats = {"panel": panel, "key": sid}
    indexes = []
    for arm, key in (("bytes", None), ("syntax", syntax_key)):
        start = perf_counter_ns()
        indexes.append(Uses(*args, syntax_key=key))
        stats[arm + "_us"] = (perf_counter_ns() - start) // 1000
    old, new = indexes
    stats["calls"] = len(old.calls)
    changed = [
        {"at": at, "text": old.call(at), "old": event, "new": new.events[at]}
        for at, event in old.events.items()
        if event != new.events[at]
    ]
    stats["changed"] = len(changed)
    for mode in ("order", "interval"):
        before, after = [list(event_routes(i, align=mode)) for i in indexes]
        stats[mode + "_before"] = len(before)
        stats[mode + "_after"] = len(after)
        stats[mode + "_changed"] = int(before != after)
    return stats, changed


def compare(job, *, host=False):
    panel, sid = job
    if panel == "dev":
        pool, ws, _, _, manifest, observed = data(FLOW, sid)
        programs, sites = pool["material"], pool["sites"]
        prior, issue = pool["prior"], pool["issue"]
        reference = DEV / sid / "choices.json"
    else:
        ws, programs, sites, prior, issue, sources = read(
            CATALOG / sid / "catalog.pkl.gz"
        )
        observed = {}
        reference = EXT / sid / "expanded.json"
    workspace = program_workspace(ws, programs, sites)
    if host:
        return host_catalog(
            panel, sid, (workspace, programs, sites, prior, issue, observed)
        )
    index = Uses(workspace, programs, sites, prior, issue, observed)
    stats = {"panel": panel, "key": sid, "calls": len(index.calls)}
    routes = {}
    for arm, setting in ARMS.items():
        start = perf_counter_ns()
        routes[arm] = list(event_routes(index, align=setting))
        stats[arm + "_us"] = (perf_counter_ns() - start) // 1000
        stats[arm] = len(routes[arm])
    baseline = read_json(reference)
    # The generator is the only intervention. Re-run the selector wherever an
    # arm has a route. Empty in every arm leaves the frozen ranking unchanged.
    choices = {}
    if any(routes.values()):
        if panel == "dev":
            sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
        for arm, setting in ARMS.items():
            # Bind the actual generator's optional argument in this process only.
            with patch.object(
                path_selection, "event_routes", partial(event_routes, align=setting)
            ):
                selection = path_selection.select(
                    workspace,
                    programs,
                    sites,
                    prior,
                    issue,
                    sources,
                    issues=[],
                    observed=observed,
                )
            choices[arm] = json.loads(json.dumps(selection))
        assert choices["original"] == baseline
    else:
        assert all(row["path"]["slot"] != "creation order" for row in baseline)
    for arm in ARMS:
        stats[arm + "_top10"] = sum(
            row["path"]["slot"] == "creation order"
            for row in (choices[arm] if choices else baseline)
        )
        stats[arm + "_changed"] = int(bool(choices) and choices[arm] != baseline)
    if not choices:
        return stats, {}
    return stats, {
        "routes": {arm: [asdict(r) for r in rows] for arm, rows in routes.items()},
        "choices": choices,
    }


def main(out, host):
    cases = host_edits() if host else fixed()
    jobs = [
        (panel, sid)
        for panel, folder in (("dev", DEV), ("external", EXT))
        for sid in read_json(folder / "summary.json")
    ]
    with ProcessPoolExecutor(4) as workers:
        rows = list(workers.map(partial(compare, host=host), jobs))
    out.mkdir()
    write_json(out / "perturb.json", cases)
    save(out / "catalog.tsv", [stats for stats, _ in rows])
    for stats, detail in rows:
        if detail:
            write_json(out / (stats["key"] + ".json"), detail)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--host", action="store_true")
    args = parser.parse_args()
    main(args.output, args.host)
