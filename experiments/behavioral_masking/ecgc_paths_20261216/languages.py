"""Re-run field and first-argument receipts on the frozen validation hosts."""

import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses, direct_paths, native_whole_result
from eviweave.observation_gaps import HOSTS
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_order_20261216.transfer import (
    CATALOG,
    DEV,
    EXT,
    FLOW,
    ROOT,
)

OLD = ROOT / "20261216_ecgc_order_transfer_r01"


def inspect(job):
    sid, source = job
    if source:
        pool = read(Path(source) / "pool.pkl.gz")
        programs, sites = pool["material"], pool["sites"]
        uses = read_json(DEV / sid / "uses.json")
    else:
        _, programs, sites, *_ = read(CATALOG / sid / "catalog.pkl.gz")
        uses = read_json(EXT / sid / "uses.json")
    ids = {p["id"]: i for i, p in enumerate(programs)}
    hosts = [p for p in uses if p["label"].startswith("U") and p["kind"] in HOSTS]
    indices = [p["index"] if source else ids[p["id"]] for p in hosts]
    assert all(
        programs[i]["id"] == p["id"] for i, p in zip(indices, hosts, strict=True)
    )
    index = Uses(
        {"indices": indices, "neighbors": [], "uses": hosts},
        programs,
        sites,
        (),
        "",
        {},
    )
    counts = defaultdict(Counter)
    examples = []
    for at, call in index.calls.items():
        label, j = at
        path = programs[index.ids[label]]["path"]
        suffix = Path(path).suffix
        row = counts[suffix]
        paths = direct_paths(index, at)
        row["calls"] += 1
        row["direct"] += bool(paths)
        if suffix not in {".go", ".rs"}:
            continue
        event = index.events[at]
        whole = native_whole_result(index, at)
        macro = (
            whole
            and index.roots[label].named_descendant_for_byte_range(*event["read"]).type
            == "macro_invocation"
        )
        row["whole"] += whole
        row["macro"] += macro
        row["component_inputs"] += len(event.get("components", {}))
        row["either"] += bool(paths or whole)
        if paths or "components" in event or macro:
            examples.append(
                {
                    "key": sid,
                    "label": label,
                    "path": path,
                    "call": j,
                    "api": call["api"],
                    "span": call["range"],
                    "fields": paths,
                    "components": event.get("components", {}),
                    "macro": macro,
                    "read": event["read"],
                }
            )
    return counts, examples


def main(out):
    labels = read_rows(OLD / "cases.tsv")
    inputs = read_json(FLOW / "inputs.json")
    sources = read_json(Path(inputs["panel"]) / "sources.json")
    jobs = [
        (r["key"], sources[r["key"]] if r["group"] == "dev" else None) for r in labels
    ]
    before = defaultdict(Counter)
    for r in read_rows(OLD / "syntax.tsv"):
        stats = before[r["key"], r["suffix"]]
        stats["calls"] += int(r["calls"])
        stats["direct"] += int(r["calls"]) * int(r["direct"])
    cases, details = [], []
    aggregate = defaultdict(Counter)
    with ProcessPoolExecutor(4) as workers:
        for meta, (counts, examples) in zip(
            labels, workers.map(inspect, jobs), strict=True
        ):
            key = meta["key"]
            split = "dev" if meta["group"] == "dev" else "external"
            assert sum(c["calls"] for c in counts.values()) == int(meta["calls"])
            details.extend(examples)
            for suffix, c in sorted(counts.items()):
                old = before[key, suffix]
                assert old["calls"] == c["calls"]
                row = {
                    "calls": c["calls"],
                    "before": old["direct"],
                    "after": c["direct"],
                    "with_before": int(bool(old["direct"])),
                    "with_after": int(bool(c["direct"])),
                    "native_whole": c["whole"],
                    "native_macro": c["macro"],
                    "native_component_inputs": c["component_inputs"],
                    "native_either": c["either"],
                }
                cases.append(
                    dict(key=key, task=meta["task"], split=split, suffix=suffix, **row)
                )
                aggregate[split, suffix].update(row, deliveries=1)
    out.mkdir()
    save(out / "cases.tsv", cases)
    save(
        out / "suffix.tsv",
        [dict(split=s, suffix=e, **c) for (s, e), c in sorted(aggregate.items())],
    )
    write_json(out / "receipts.json", details)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
