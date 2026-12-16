"""Audit the interface between initial evidence-pair ranks and the full path search."""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from eviweave.callback_types import CallbackCheck
from eviweave.path_selection import select
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_diagnosis_20261216.funnel import BASE, STUDY
from experiments.behavioral_masking.ecgc_paths_20261216.domain import inputs


def measure(job):
    r, out = job
    key = r["key"]
    ext = r["split"] == "external"
    args, manifest, obs = inputs(key, ext)
    ws, _programs, _sites, prior, _issue, _sources = args
    selected = read(STUDY / key / "choices.json")
    candidates = read(STUDY / key / "program.json")
    labels = {
        u["id"]: u["label"] for u in ws["uses"] if u["label"].startswith(("U", "X"))
    }
    pairs = {(labels.get(p["A"]), labels.get(p["B"])) for p in prior}
    exact = {(a, b) for a, b in pairs if a and b}
    both = exact | {(b, a) for a, b in exact}

    def report(rows):
        return {
            "total": len(rows),
            "exact": sum((c["host"], c["donor"]) in exact for c in rows),
            "unordered": sum((c["host"], c["donor"]) in both for c in rows),
            "linked": sum(bool(c["path"]["links"]) for c in rows),
            "implementation": sum(c["donor"].startswith("D") for c in rows),
        }

    selected = [c for c in selected if c["path"]["origin"] == "program"]
    data = {
        "key": key,
        "split": r["split"],
        "pairs": len(prior),
        "in_scope": len(exact),
        "context_pairs": sum(bool(p["context_differences"]) for p in prior),
        "witness_pairs": sum(bool(p["context_witnesses"]) for p in prior),
        "relation_pairs": sum(bool(p["source_relations"]) for p in prior),
        "frame_pairs": sum(bool(p["source_frames"]) for p in prior),
        "implementation_units": sum(u["label"].startswith("D") for u in ws["uses"]),
    }
    for k, rows in (("unique", candidates), ("selected", selected)):
        data.update({k + "_" + name: n for name, n in report(rows).items()})
    if key in ("S020", "S030"):
        for arm, o, m in (
            ("process_only", obs, None),
            ("types_only", {}, manifest),
            ("neither", {}, None),
        ):
            study = {}
            rows = select(
                *args,
                observed=o,
                issues=[],
                study=study,
                callback_check=CallbackCheck(m),
            )
            write(out / key / arm / "choices.json", rows)
            write(out / key / arm / "program.json", study["program"])
    return data


def main(out):
    out.mkdir()
    with ProcessPoolExecutor(5) as pool:
        rows = list(pool.map(measure, [(r, out) for r in read_rows(BASE)]))
    save(out / "relations.tsv", rows)
    summary = {}
    for split in ("dev", "external"):
        chosen = [x for x in rows if x["split"] == split]
        summary[split] = {
            k: {
                "sum": sum(r[k] for r in chosen),
                "cases": sum(r[k] > 0 for r in chosen),
            }
            for k in chosen[0]
            if k not in ("key", "split")
        }
    write(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
