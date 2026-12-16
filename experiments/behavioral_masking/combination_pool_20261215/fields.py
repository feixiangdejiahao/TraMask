"""Offline field-change diagnostic for frozen context pairs, independent of labels."""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from project import POOL, read


def fields(context, values):
    result = defaultdict(set)
    for slot, indices in context:
        if slot.startswith("arg"):
            for i in indices:
                kind, item = values[i][:2]
                if kind == "condition" and item[0] == "field_choice":
                    result[slot, item[1]].add(item[2])
    return result


def sites(sites_by_program, api, slot, name):
    for site in sites_by_program["sites"]:
        if site["api"] != api:
            continue
        for provider in site["providers"]:
            if provider["slot"] == slot:
                for item, start, end in provider["input_relations"]:
                    if item[:2] == ("field_choice", name):
                        yield site, item[2], start, end


def contexts(folder, pool):
    # Union the two views by the directed material pair and the field contrast.
    issue = set(re.findall(r"\w+", pool["issue"]))
    indices = {p["id"]: i for i, p in enumerate(pool["material"])}
    links = defaultdict(list)
    ab = set()
    for file in sorted(folder.glob("view*.pkl.gz")):
        view = read(file)
        local = [indices[k] for k in view["ids"]]
        changing = {}
        for i, receipt in enumerate(view["atom_receipts"]):
            atom = receipt["atom"]
            if atom[0] != "context_pair":
                continue
            left, right = [fields(c, view["values"]) for c in atom[3]]
            for slot, name in sorted(left.keys() & right.keys()):
                key = slot, name
                if left[key] != right[key] and name in issue:
                    values = tuple(
                        sorted((tuple(sorted(left[key])), tuple(sorted(right[key]))))
                    )
                    changing.setdefault(i, []).append((atom[1], slot, name, values))
        for pair, cells in zip(
            view["candidates"], view["candidate_cells"], strict=True
        ):
            if pair["b"] is None:
                continue
            a, b = local[pair["a"]], local[pair["b"]]
            ab.add((a, b))
            for i in cells:
                if i in changing and i not in view["program_cells"][pair["a"]]:
                    for item in changing[i]:
                        links[a, b, *item].append((file.name, i))
        del view
    return len(ab), links


def project(pool, key):
    a, b, api, slot, name, values = key
    if any(len(v) != 1 for v in values):
        return "multiple_values"
    # Sorted contexts do not encode source direction. Resolve both ends.
    sources = [list(sites(pool["sites"][i], api, slot, name)) for i in (a, b)]
    if any(not side for side in sources):
        return "missing_site"
    if any(len(side) > 1 for side in sources):
        return "ambiguous_site"
    (host, before, start, end), (donor, after, d0, d1) = (side[0] for side in sources)
    if {before, after} != {v[0] for v in values}:
        return "different_values"
    if not host["possible_reads"]:
        return "no_read"
    lo, hi = host["range"]
    dlo, dhi = donor["range"]
    if not (lo <= start < end <= hi and dlo <= d0 < d1 <= dhi):
        return "indirect_field"
    src = pool["material"][a]["text"].encode()
    replacement = pool["material"][b]["text"].encode()[d0:d1]
    original = src[lo:hi].decode()
    edited = (src[lo:start] + replacement + src[end:hi]).decode()
    assert original != edited
    return dict(
        original=original,
        edited=edited,
        host_range=(lo, hi),
        field_range=(start, end),
        donor_range=(d0, d1),
        reads=[r["range"] for r in host["possible_reads"]],
    )


def audit(job):
    folder, output = job
    pool = read(folder / "pool.pkl.gz")
    total, links = contexts(folder, pool)
    indices = {p["id"]: i for i, p in enumerate(pool["material"])}
    native = {(indices[x["A"]], indices[x["B"]]) for x in pool["prior"]}
    final = set(pool["selected"])
    raw, accepted, edits, apis = set(), set(), set(), set()
    stats = Counter()
    with (output / f"{folder.name}.jsonl").open("x") as stream:
        for key, support in links.items():
            a, b, api, slot, name, values = key
            raw.add((a, b))
            projected = project(pool, key)
            reason = projected if isinstance(projected, str) else "located"
            stats[reason] += 1
            item = dict(
                a=a,
                b=b,
                api=api,
                slot=slot,
                name=name,
                values=values,
                support=support,
                native=(a, b) in native,
                final=(a, b) in final,
                status=reason,
            )
            if reason == "located":
                item.update(projected)
                accepted.add((a, b))
                apis.add(api)
                edits.add((projected["original"], projected["edited"]))
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    row = dict(
        case=folder.name,
        candidates=total,
        matched_pairs=len(raw),
        field_contrasts=len(links),
        located=stats["located"],
        located_pairs=len(accepted),
        apis=len(apis),
        edits=len(edits),
        native=len(native & accepted),
        final=len(final & accepted),
        counts=json.dumps(stats),
    )
    print(folder.name, row["edits"], flush=True)
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    cases = sorted(p.parent for p in POOL.glob("*/metrics.json"))
    assert len(cases) == 36
    with ProcessPoolExecutor(max_workers=2) as workers:
        summaries = list(workers.map(audit, [(p, args.output) for p in cases]))
    with (args.output / "cases.tsv").open("x") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=summaries[0], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(summaries)
