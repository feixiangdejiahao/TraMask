"""Post-selection checks. Evaluation labels are never read by the selector."""

from collections import Counter
from pathlib import Path
from time import perf_counter
from statistics import median
import sys
import gzip
import pickle

from eviweave.artifacts import read_json as read, write_json as save
from eviweave.behavior_paths import Uses
from eviweave.consumption import consumption_paths
from eviweave.observation_frontier import _spread
from eviweave.observation_gaps import HOSTS

BASE = Path("results/behavioral_masking")
PREFIX = "20261215_ecgc_inspect_"
ext = BASE / (PREFIX + "external_r01")
replay = BASE / (PREFIX + "replay_r01")
mix = BASE / (PREFIX + "ablate_r01")
measure = BASE / (PREFIX + "measure_r03")


def inspect(key, operation):
    folder = Path(read(ext / "inputs.json")["cases"][key])
    with gzip.open(folder / "inputs.pkl.gz", "rb") as f:
        ws, programs, sites, prior, issue, _ = pickle.load(f)
    index = Uses(ws, programs, sites, prior, issue, {})
    rows = []
    for p in consumption_paths(index):
        label = p.calls[0][0]
        if not label.startswith("U") or index.uses[label]["kind"] not in HOSTS:
            continue
        if not any(operation in index.calls[a]["api"] for a in p.calls):
            continue
        edges = []
        for a, b, k, slot in zip(
            p.calls[:-1], p.calls[1:], p.kinds, p.slots, strict=True
        ):
            x = index.events[a]["read"]
            lo, hi = index.calls[b]["range"]
            edges.append(
                dict(
                    source=index.call(a),
                    consumer=index.call(b),
                    kind=k,
                    slot=slot,
                    first_inside=bool(x and lo <= x[0] < x[1] <= hi),
                    first=index.text(label, x) if x else None,
                )
            )
        rows.append(dict(use=label, edges=edges, read=index.text(label, p.read)))
    return rows


def performance():
    rows = read(replay / "summary.json")
    data = read(measure / "delivery.json")
    assert all(
        r["prompt_sha256"] == data[s]["stats"]["prompt_sha256"] for s, r in rows.items()
    )
    times = {}
    for k in (
        "elapsed",
        "recover_materials",
        "validation_domain",
        "validation_candidates",
        "panel",
        "observed_uses",
    ):
        v = [r[k] for r in rows.values()]
        times[k] = dict(total=sum(v), median=median(v), maximum=max(v))
    scale = {}
    for n in (500, 1000, 2000):
        cost = []
        for _ in range(3):
            entries = {i: ("x" * 159, {("feature", i)}) for i in range(n)}
            start = perf_counter()
            kept = _spread(entries, 10000)
            cost.append(perf_counter() - start)
        scale[n] = dict(median=median(cost), selected=len(kept))
    return dict(times=times, synthetic=scale)


def main(out):
    out.mkdir()
    for k, op in [
        ("48c906cdff5be2ee", "refine"),
        ("8c73985a0bf15ad0", "refine"),
        ("feb8b482405831fb", "iter_"),
        ("500764713c69af86", "iter_"),
    ]:
        rows = inspect(k, op)
        save(out / f"{k}.json", rows)
        print(
            k,
            len(rows),
            Counter(
                (e["first_inside"], e["kind"])
                for r in rows
                for e in r["edges"]
                if op in e["consumer"] and "partial_structure" in e["source"]
            ),
        )
    save(out / "performance.json", performance())
    key = "e58e5ec70d9803f0"
    prev = read(BASE / "20261215_ecgc_all_local_r01" / key / "pure.json")[1]
    now = read(ext / key / "choices.json")[1]
    assert all(
        prev[k] == now[k]
        for k in ("host", "donor", "control", "variant", "read", "keep")
    )
    summary = read(mix / "summary.json")
    print(
        "semantic resampling:",
        sum(len(d.get("matching", [])) for d in summary.values()),
        sum(len(d.get("delivered_old", [])) for d in summary.values()),
    )
    print(
        "program shifts:",
        sum(
            (
                Counter({k: v for k, v in r.items() if isinstance(v, int)})
                for r in summary.values()
            ),
            Counter(),
        ),
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
