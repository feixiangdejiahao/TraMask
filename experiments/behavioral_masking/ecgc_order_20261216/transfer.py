"""Read-only diagnostics of the frozen program domain, not a new selection arm."""

import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json
from eviweave.behavior_paths import Uses, direct_paths
from eviweave.observation_gaps import HOSTS
from eviweave.port_edits import _ports
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)

ROOT = Path("results/behavioral_masking")
BASE = ROOT / "20261215_ecgc_completion_domain_review_r02"
DEV = ROOT / "20261215_ecgc_completion_domain_r03"
EXT = ROOT / "20261215_ecgc_completion_broad_r04"
CATALOG = ROOT / "20261215_ecgc_completion_catalog_r01"
HISTORY = ROOT / "20261215_ecgc_all_report_r01" / "deliveries.tsv"
FLOW = ROOT / "20261215_ecgc_flow_input_r01"


def inspect(job):
    """Recreate Uses for exactly the labels and program identities in the comparison."""
    key, folder, observed = job
    if observed is None:
        _, programs, sites, prior, issue, _ = read(folder / "catalog.pkl.gz")
        positions = {p["id"]: i for i, p in enumerate(programs)}
        assert len(positions) == len(programs)
        uses = read_json(EXT / key / "uses.json")
        labeled = [
            (u["label"], positions[u["id"]])
            for u in uses
            if u["label"].startswith(("U", "X"))
        ]
        receipts = {}
    else:
        pool = read(folder / "pool.pkl.gz")
        programs, sites = pool["material"], pool["sites"]
        prior, issue = pool["prior"], pool["issue"]
        saved = read_json(DEV / key / "uses.json")
        labeled = [(u["label"], u["index"]) for u in saved]
        assert all(programs[u["index"]]["id"] == u["id"] for u in saved)
        uses = [dict(programs[i], label=l) for l, i in labeled]
        assert all(
            programs[int(i)]["id"] == pid
            for i, pid in read_json(observed / "ids.json").items()
        )
        receipts = {int(i): x for i, x in read_json(observed / "observed.json").items()}

    ws = {
        "indices": [i for l, i in labeled if l.startswith("U")],
        "neighbors": [i for l, i in labeled if l.startswith("X")],
        "uses": uses,
    }
    index = Uses(ws, programs, sites, prior, issue, receipts)
    assert list(index.ids.items()) == labeled
    hosts = {
        l for l, i in labeled if l.startswith("U") and programs[i]["kind"] in HOSTS
    }
    shared = {api for api, ats in index.by_api.items() if len({a[0] for a in ats}) > 1}

    # A different value at the same port in another fragment is weak support.
    # Even library and framework operations count. No executability is implied.
    values = defaultdict(lambda: defaultdict(set))
    ports = {}
    for at, site in index.calls.items():
        ports[at] = list(_ports(index.raw[at[0]], site))
        for p in ports[at]:
            values[p.key][at[0]].add(p.value)

    def alternative(at):
        return any(
            other != at[0] and any(v != p.value for v in seen)
            for p in ports[at]
            for other, seen in values[p.key].items()
        )

    counter = Counter()
    syntax = Counter()
    for at, site in index.calls.items():
        label = at[0]
        if label not in hosts:
            continue
        node = index.roots[label].named_descendant_for_byte_range(*site["range"])
        parent = node.parent
        suffix = Path(index.uses[label]["path"]).suffix
        possible = bool(site["possible_reads"])
        direct = bool(direct_paths(index, at))
        varied = alternative(at)
        syntax[
            suffix,
            parent.type if parent else "",
            parent.parent.type if parent and parent.parent else "",
            int(possible),
            int(direct),
        ] += 1
        counter["calls"] += 1
        counter["shared"] += site["api"] in shared
        counter["possible"] += possible
        counter["direct"] += direct
        counter["alternative"] += varied
        counter["joint"] += direct and varied
    scripts = [
        [action for action in record["runs"] if action["scope"] == "script"]
        for name, record in index.observed.items()
        if name in hosts
    ]
    counts = dict(
        programs=len(programs),
        prior=len(prior),
        hosts=len(hosts),
        eligible=sum(programs[index.ids[l]]["agent_eligible"] for l in hosts),
        observed=len(scripts),
        script=sum(bool(x) for x in scripts),
        successful=sum(any(a["exit"] == 0 for a in x) for x in scripts),
        **{
            k: counter[k]
            for k in ("calls", "shared", "possible", "direct", "alternative", "joint")
        },
    )
    return counts, [
        {
            "key": key,
            "suffix": s,
            "parent": p,
            "grandparent": g,
            "possible": a,
            "direct": b,
            "calls": n,
        }
        for (s, p, g, a, b), n in sorted(syntax.items())
    ]


def endpoints(item, result):
    """Align the old counted witness, without assuming equal ordinals imply equal code."""
    original = read_json(Path(item["panel"]) / "workspace.json")
    previous = {x["label"]: x for x in original["uses"]}
    current = read_json(EXT / result["key"] / "uses.json")
    evidence = Path(item["ranking"]) / "choices.json"
    row = read_json(evidence)[int(item["rank"]) - 1]
    for role in ("host", "donor"):
        old = previous[row[role]]
        matches = [
            x["label"]
            for x in current
            if x["kind"] == old["kind"]
            and x["path"] == old["path"]
            and x["text"] == old["text"]
            and (row[role].startswith("D") or x["id"] == old["id"])
        ]
        yield {
            "key": result["key"],
            "task": item["task"],
            "origin": row["path"]["origin"],
            "basis": item["basis"],
            "rank": item["rank"],
            "role": role,
            "original": row[role],
            "matches": ",".join(matches),
            "path": old["path"],
            "sha256": sha256(old["text"].encode()).hexdigest(),
            "choices": result["choices"],
            "confirmed": result["confirmed"],
            "change": row["variant"],
            "read": row["read"],
            "evidence": evidence,
        }


def totals(name, deliveries):
    return dict(
        group=name,
        deliveries=len(deliveries),
        tasks=len({r["task"] for r in deliveries}),
        repos=len({r["repository"] for r in deliveries}),
        nonempty=sum(r["choices"] > 0 for r in deliveries),
        full=sum(r["choices"] == 10 for r in deliveries),
        choices=sum(r["choices"] for r in deliveries),
        confirmed=sum(r["confirmed"] for r in deliveries),
        **{
            f"with_{k}": sum(r[k] > 0 for r in deliveries)
            for k in (
                "eligible",
                "shared",
                "possible",
                "direct",
                "alternative",
                "joint",
                "observed",
                "script",
                "successful",
            )
        },
        calls=sum(r["calls"] for r in deliveries),
        possible=sum(r["possible"] for r in deliveries),
        direct=sum(r["direct"] for r in deliveries),
        joint=sum(r["joint"] for r in deliveries),
    )


def main(out):
    out.mkdir()
    history = {x["key"]: x for x in read_rows(HISTORY)}
    metadata = {x["task"]: x for x in history.values()}
    cases = read_json(
        ROOT / "20261109_combination_alternatives_n88_r01" / "case_index.json"
    )
    task = {x["case"]: x["task"] for x in cases}
    dev = {x["case"]: x for x in read_rows(BASE / "dev.tsv")}
    ext = {x["key"]: x for x in read_rows(BASE / "external.tsv")}
    dev_tasks = {task[k] for k in dev}
    dev_repos = {metadata[t]["repository"] for t in dev_tasks}
    inputs = read_json(FLOW / "inputs.json")
    sources = read_json(Path(inputs["panel"]) / "sources.json")
    jobs = [(k, Path(sources[k]), Path(inputs["observed"]) / k) for k in dev]
    jobs.extend((k, CATALOG / k, None) for k in ext)
    cases, syntax, aligned = [], [], []
    with ProcessPoolExecutor(4) as pool:
        for (k, _, _), (counts, structures) in zip(
            jobs, pool.map(inspect, jobs), strict=True
        ):
            record = dev[k] if k in dev else ext[k]
            info = metadata[task[k]] if k in dev else history[k]
            if k in dev:
                group = "dev"
            elif info["task"] in dev_tasks:
                group = "same_task"
            elif info["repository"] in dev_repos:
                group = "same_repo_new_task"
            else:
                group = "new_repo"
            case = dict(
                key=k,
                group=group,
                model="dev" if k in dev else info["model"],
                task=info["task"],
                repository=info["repository"],
                language=info["language"],
                choices=int(record["expanded_n"]),
                confirmed=int(record["confirmed_after"]),
                **counts,
            )
            cases.append(case)
            syntax.extend(structures)
            if k in ext and info["grade"] == "E":
                aligned.extend(endpoints(info, case))
    save(out / "cases.tsv", cases)
    save(out / "syntax.tsv", syntax)
    save(out / "historical.tsv", aligned)
    subsets = defaultdict(list)
    for row in cases:
        split = "dev" if row["group"] == "dev" else "external"
        subsets[split].append(row)
        subsets[split + "/" + row["language"]].append(row)
        subsets[split + ("/output" if row["choices"] else "/empty")].append(row)
        if split == "external":
            subsets["overlap/" + row["group"]].append(row)
            if row["language"] in {"go", "rust"}:
                subsets["external/go_rust"].append(row)
            if row["group"] == "new_repo" and row["language"] not in {"go", "rust"}:
                subsets["overlap/new_repo_py_js_ts"].append(row)
    save(out / "groups.tsv", [totals(k, v) for k, v in subsets.items()])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
