"""Join independent manual adjudication to frozen guidance. Offline only."""

import argparse
import csv
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from math import comb
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.combination_pool_20261215.project import read


def audit(job):
    sid, folder, source, pool, judgment = job
    row = dict(judgment)
    path = folder / sid / "choices.json"
    if not path.exists():
        assert row["grade"] in ("U", "F") and row["rank"] == "0", sid
        return row
    choices = read_json(path)
    ranks = [r["rank"] for r in choices]
    assert ranks == list(range(1, len(ranks) + 1)) and len(ranks) <= 10, sid
    row.update(count=len(ranks), valid=sum("invalid" not in r for r in choices))
    if not int(row["rank"]):
        assert row["grade"] != "E", sid
        return row
    selected = choices[int(row["rank"]) - 1]
    uses = read_json(source / sid / "uses.json")
    entry = {p["label"]: p for p in uses}
    a = entry[selected["host"]]
    b = entry[selected["donor"]]
    assert a["label"] != b["label"]
    data = read(pool / "pool.pkl.gz")
    i, j = selected["a"], selected["b"]
    assert data["material"][i]["id"] == a["id"]
    row.update(
        host=a["label"],
        donor=b["label"],
        kind=b["label"][0],
        host_agent=a["agent_eligible"],
        host_path=a["path"],
        donor_path=b["path"],
        **{k: selected[k] for k in ("keep", "control", "variant", "read")},
    )
    if isinstance(j, int):
        assert data["material"][j]["id"] == b["id"]
        members = {k for pair in data["selected"] for k in pair}
        row.update(
            qualified=any(z["a"] == i and z["b"] == j for z in data["qualified"]),
            original_top10=(i, j) in data["selected"],
            reverse_top10=(j, i) in data["selected"],
            endpoints_in_top10=int(i in members) + int(j in members),
            donor_agent=b["agent_eligible"],
        )
    return row


def table(path, rows):
    with path.open("x") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=list(dict.fromkeys(k for r in rows for k in r)),
            delimiter="\t",
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


def report(folder, source, review, out):
    pools = read_json(source / "sources.json")
    with review.open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    assert {r["sid"] for r in rows} == set(pools) | {"S062"} and len(rows) == 37
    work = [
        (r["sid"], folder, source, Path(pools[r["sid"]]), r)
        for r in rows
        if r["sid"] in pools
    ]
    out.mkdir()
    with ProcessPoolExecutor(3) as executor:
        result = list(executor.map(audit, work))
    result.extend(r for r in rows if r["sid"] not in pools)
    result.sort(key=lambda r: r["sid"])
    table(out / "review.tsv", result)
    hits = [r for r in result if r["grade"] == "E"]
    summary = {
        "folder": str(folder),
        "source": str(source),
        "review": str(review),
        "grades": dict(Counter(r["grade"] for r in result)),
        "slots": sum(r["count"] for r in result if "count" in r),
        "valid": sum(r["valid"] for r in result if "valid" in r),
        "hits": [r["sid"] for r in hits],
        "witnesses_by_rank": dict(Counter(r["rank"] for r in hits)),
        "witnesses_by_donor": dict(Counter(r["kind"] for r in hits)),
        "witnesses_original_qualified": sum(
            r["qualified"] for r in hits if "qualified" in r
        ),
        "witnesses_original_top10": sum(
            r["original_top10"] for r in hits if "original_top10" in r
        ),
        "witnesses_reverse_top10": sum(
            r["reverse_top10"] for r in hits if "reverse_top10" in r
        ),
        "witnesses_by_endpoints_in_top10": dict(
            Counter(r["endpoints_in_top10"] for r in hits if "endpoints_in_top10" in r)
        ),
        "witnesses_authored_host": sum(r["host_agent"] for r in hits),
    }
    print(summary)
    write_json(out / "summary.json", summary)


def compare(first, second):
    a, b = [set(read_json(d / "summary.json")["hits"]) for d in (first, second)]
    n = len(a ^ b)
    p = min(
        1, 2 * sum(comb(n, k) for k in range(min(len(a - b), len(b - a)) + 1)) / 2**n
    )
    return {
        "both": len(a & b),
        "gains": sorted(b - a),
        "losses": sorted(a - b),
        "descriptive_exact_p": p,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for field in ("folder", "source", "review", "out"):
        p.add_argument(field, type=Path)
    report(**vars(p.parse_args()))
