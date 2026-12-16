"""Inspect source edges and proposed frames independently of context-pair cells."""

import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.material_combinations import VALIDATION_USE
from eviweave.relation_probe import relation_record
from experiments.behavioral_masking.combination_pool_20261215.project import POOL, read


def inspect_case(folder):
    meta = json.loads((folder / "metrics.json").read_text())
    assert meta["same_choices"] and meta["before"] == meta["after"]
    pool = read(folder / "pool.pkl.gz")
    programs = pool["material"]
    prior = {(r["A"], r["B"]): r for r in pool["prior"]}
    pairs, frames = {}, []
    for view_number in range(len(meta["views"])):
        view = read(folder / f"view{view_number}.pkl.gz")
        assert view["ids"] == [p["id"] for p in programs[: len(view["ids"])]]
        chosen = {c["pair_index"] for c in view["choices"]}
        for field in ("pair_relations", "pair_frames"):
            for index, rows in sorted(view[field].items()):
                if not rows:
                    continue
                pair = view["pairs"][index]
                key = pair["a"], pair["b"]
                a, b = (programs[x] for x in key)
                native = prior.get((a["id"], b["id"]))
                if field == "pair_relations":
                    (kind,) = {x["atom"][0] for x in rows}
                    relation = {"source_relations": rows, "source_frames": []}
                else:
                    offers = [x["receipt"] for x in rows]
                    (kind,) = {x["kind"] for x in offers}
                    relation = {"source_relations": [], "source_frames": offers}
                projected = relation_record(VALIDATION_USE, relation, a, b, [])
                group = key, kind
                if group in pairs:
                    # Count a directed pair once when both views offer the same edge.
                    record = pairs[group]
                    assert record["pair_index"] == index and field == "pair_relations"
                else:
                    rank = native["rank"] if native else 0
                    final = (
                        pool["selected"].index(key) + 1
                        if key in pool["selected"]
                        else 0
                    )
                    carried = (
                        native
                        and native[
                            "source_relations"
                            if field == "pair_relations"
                            else "source_frames"
                        ]
                    )
                    record = {
                        "sid": folder.name,
                        "pair_index": index,
                        "a": key[0],
                        "b": key[1],
                        "kind": kind,
                        "counts": {},
                        "nominated": [],
                        "prior": rank,
                        "final": final,
                        "retained": int(
                            bool(carried and final and key not in pool["new_links"])
                        ),
                        "A": a["name"],
                        "B": b["name"],
                        "payload": {},
                    }
                    pairs[group] = record
                    if field == "pair_frames":
                        edits = projected["input_context_graft"]
                        raw = a["text"].encode()
                        for n, edit in enumerate(edits["edits"]):
                            frames.append(
                                {
                                    "sid": folder.name,
                                    "pair_index": index,
                                    "edit": n,
                                    "a": key[0],
                                    "b": key[1],
                                    "operation": edit["operation"],
                                    **{
                                        x: edits["nodes"][edit[x]]
                                        for x in ("replacement", "parent", "hole")
                                    },
                                    "reads": [
                                        raw[slice(*r)].decode()
                                        for r in edit["preserved_observer_ranges"]
                                    ],
                                }
                            )
                record["counts"][view_number] = len(rows)
                record["payload"][view_number] = projected
                if index in chosen:
                    record["nominated"].append(view_number)
        del view
    return list(pairs.values()), frames, len(meta["views"])


def write_rows(path, rows):
    with path.open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    k: json.dumps(v, ensure_ascii=False)
                    if isinstance(v, (list, dict))
                    else v
                    for k, v in row.items()
                }
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    folders = sorted(p for p in POOL.glob("S*") if p.is_dir())
    assert len(folders) == 36
    all_pairs, edits, cases = [], [], []
    with ProcessPoolExecutor(max_workers=3) as workers:
        for folder, (pairs, changes, n_views) in zip(
            folders, workers.map(inspect_case, folders), strict=True
        ):
            all_pairs.extend(pairs)
            edits.extend(changes)
            cases.append(
                {
                    "sid": folder.name,
                    "kinds": sorted({p["kind"] for p in pairs}),
                    "pairs": len(pairs),
                    "rows_by_view": [
                        sum(p["counts"].get(i, 0) for p in pairs)
                        for i in range(n_views)
                    ],
                    "nominated": sum(bool(p["nominated"]) for p in pairs),
                    "prior": sum(bool(p["prior"]) for p in pairs),
                    "final": sum(bool(p["final"]) for p in pairs),
                    "retained": sum(p["retained"] for p in pairs),
                }
            )
    assert len({(p["sid"], p["a"], p["b"]) for p in all_pairs}) == len(all_pairs)
    args.out.mkdir()
    write_rows(args.out / "cases.tsv", cases)
    write_rows(args.out / "pairs.tsv", all_pairs)
    write_rows(args.out / "edits.tsv", edits)
    print(Counter(p["kind"] for p in all_pairs))
