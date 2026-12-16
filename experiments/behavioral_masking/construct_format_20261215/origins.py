"""Locate the exact directed pair without inferring semantic equivalence from IDs."""

import argparse
from pathlib import Path

from report import DOC, ROOT, read_rows, save

from eviweave.artifacts import read_json
from experiments.behavioral_masking.combination_pool_20261215.legacy import (
    competition,
    view_record,
)
from experiments.behavioral_masking.combination_pool_20261215.project import POOL, read


def locate(seq, key):
    return seq.index(key) + 1 if key in seq else 0


def measure():
    historical = {
        x["case"]: (x["A"], x["B"])
        for x in read_rows(ROOT / "20261215_combination_legacy_r01/legacy.tsv")
    }
    for sid, (a, b, *_) in read_json(DOC / "cards.json").items():
        pool = read(POOL / sid / "pool.pkl.gz")
        host, donor = (pool["material"][i] for i in (a, b))
        key = host["id"], donor["id"]
        (cand,) = [p for p in pool["qualified"] if (p["a"], p["b"]) == (a, b)]
        ranks = competition(pool, key)
        native = [(p["A"], p["B"]) for p in pool["prior"]]
        final = pool["selected"]
        mixed = [
            (p["a"], p["b"])
            for p in read_json(
                ROOT / "20261215_combination_pool_fieldorder_r02" / sid / "mixed.json"
            )
        ]
        views = [view_record(p, key) for p in (POOL / sid).glob("view*.pkl.gz")]
        row = {
            "case": sid,
            "a": a,
            "b": b,
            "host": host["name"],
            "donor": donor["name"],
            "host_path": host["path"],
            "donor_path": donor["path"],
            "common": " ".join(cand["common"]),
            "historical": int(historical.get(sid) == key),
            "candidates": len(pool["qualified"]),
            "positive": int(any(v["candidate_indices"] for v in views)),
            "context_cells": sum(len(v["context_pairs"]) for v in views),
            "native": locate(native, key),
            "first": ranks[0],
            "best": min(r for r in ranks if r is not None),
            "initial": locate(pool["initial"], (a, b)),
            "final": locate(final, (a, b)),
            "host_in_final": int(any(a in p for p in final)),
            "donor_in_final": int(any(b in p for p in final)),
            "field_order": locate(mixed, (a, b)),
        }
        print(sid, row["best"], row["final"], row["field_order"], flush=True)
        yield row


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    args = p.parse_args()
    args.out.mkdir()
    save(args.out / "origins.tsv", list(measure()))
