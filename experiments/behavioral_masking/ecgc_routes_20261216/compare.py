"""Compare frozen program choices. Labels are for evaluation only, never search."""

import argparse
import ast
import csv
import json
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json

ROOT = Path("results/behavioral_masking")
OLD = ROOT / "20261216_ecgc_joint_final_r01"
STUDY = ROOT / "20261216_ecgc_audit_report_r03"
FIELDS = ("host", "donor", "support", "keep", "control", "variant", "read")


def table(path, key):
    with path.open() as f:
        return {row[key]: row for row in csv.DictReader(f, delimiter="\t")}


def save(path, rows):
    with path.open("x") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def identity(row):
    return tuple(row.get(k) for k in FIELDS)


def card_counts(panel, key, audit):
    f = panel / key / "question.json"
    text = read_json(f)["text"] if f.exists() else ""
    parts = text.partition("CLIENT SLICES AND SOURCE LINES\n")
    keys = set()
    if parts[1]:
        lines = set(parts[2].splitlines())
        for u in read_json(panel / key / "uses.json"):
            if (u["label"] + " " + u["path"] + " " + u["name"]) in lines:
                keys.add(u["label"])
    labels = ast.literal_eval(audit["labels"]) if audit else []
    return {
        "chars": len(text),
        "shown": len(keys),
        "baseline_general": bool(audit and audit["protocol"] == "general"),
        "old_all": bool(audit and int(audit["all_46000"])),
        "label_count": len(labels),
        "visible": sorted(keys.intersection(labels)),
        "labels_retained": bool(labels and set(labels) <= keys),
    }


def compare(panel, other, out):
    old, new = (read_json(d / "summary.json") for d in (OLD, panel))
    recorded = read_json(other / "summary.json")
    assert old.keys() == new.keys() == recorded.keys()
    ext = table(ROOT / "20261216_ecgc_joint_external_r03/cases.tsv", "key")
    dev = table(ROOT / "20261216_ecgc_joint_dev_r01/cases.tsv", "case")
    labels = table(STUDY / "cases.tsv", "key")
    assert set(old) == set(ext) | set(dev) and labels.keys() == ext.keys()
    out.mkdir()
    rows, changes = [], []
    for k, stats in new.items():
        assert not stats["bound"] and not stats["invalid"]
        for name in ["uses", "choices", "program", "issues", "checks", "question"]:
            f, g = (d / k / (name + ".json") for d in (panel, other))
            assert f.exists() == g.exists() and (
                not f.exists() or f.read_bytes() == g.read_bytes()
            ), (k, name)
        external = k in ext
        assert external == stats["external"]
        oldrows, newrows = [read_json(d / k / "choices.json") for d in (OLD, panel)]
        assert [r["rank"] for r in newrows] == list(range(1, len(newrows) + 1)) and len(
            newrows
        ) <= 10
        positive = json.loads(ext[k]["verified"] if external else dev[k]["confirmed"])
        for directions, a, b in (
            ("removed", oldrows, newrows),
            ("added", newrows, oldrows),
        ):
            for row in a:
                if identity(row) not in set(map(identity, b)):
                    changes.append(
                        dict(
                            key=k,
                            direction=directions,
                            rank=row["rank"],
                            need=labels[k]["need"] if external else dev[k]["note"],
                            **{f: row.get(f) for f in FIELDS},
                        )
                    )
        exact = []
        same = []
        for i in positive:
            prev = oldrows[i - 1]
            for curr in newrows:
                if identity(curr) == identity(prev):
                    exact.append(curr["rank"])
                if (
                    identity(curr)[:3] == identity(prev)[:3]
                    and curr["path"]["edit"] == prev["path"]["edit"]
                ):
                    same.append(curr["rank"])
        pool = read_json(panel / k / "program.json")
        rows.append(
            dict(
                key=k,
                external=external,
                model=ext[k]["model"] if external else "",
                prior_verified=positive,
                exact_retained=exact,
                same_edit_retained=same,
                potential_missed_host=bool(
                    external and labels[k]["shown_clients"] == "0" and old[k]["n"] < 10
                ),
                was_full=old[k]["n"] == 10,
                old_query=old[k]["question"],
                new_query=stats["question"],
                old_pool=old[k]["candidates"],
                new_pool=stats["candidates"],
                old_unique=old[k]["unique"],
                new_unique=stats["unique"],
                old_k=len(oldrows),
                new_k=len(newrows),
                unresolved=stats["unresolved"],
                requirements=sum(bool(c["path"]["requirements"]) for c in newrows),
                alternative_keys=sum(bool(c["alternatives"]) for c in pool),
                alternatives=sum(len(c["alternatives"]) for c in pool),
                **card_counts(panel, k, labels.get(k)),
            )
        )
    save(out / "cases.tsv", rows)
    save(out / "changed.tsv", changes)
    report = {}
    for cohort in [
        "dev",
        "external",
        *sorted({r["model"] for r in rows if r["external"]}),
    ]:
        cases = [
            r
            for r in rows
            if cohort == ("external" if r["external"] else "dev")
            or cohort == r["model"]
        ]
        regular = [r for r in cases if r["baseline_general"]]
        totals = {
            k: sum(r[k] for r in cases)
            for k in (
                "old_pool",
                "new_pool",
                "old_unique",
                "new_unique",
                "old_k",
                "new_k",
                "old_query",
                "new_query",
                "unresolved",
                "requirements",
                "alternative_keys",
                "alternatives",
            )
        }
        refs = [r for r in cases if r["prior_verified"]]
        report[cohort] = dict(
            n=len(cases),
            **totals,
            old_nonempty=sum(bool(r["old_k"]) for r in cases),
            new_nonempty=sum(bool(r["new_k"]) for r in cases),
            old_full=sum(r["was_full"] for r in cases),
            full_opened=sum(r["was_full"] and r["new_query"] for r in cases),
            host_loss=sum(r["potential_missed_host"] for r in cases),
            restored=sum(r["new_query"] and r["potential_missed_host"] for r in cases),
            prior_verified=len(refs),
            exact_retained=sum(bool(r["exact_retained"]) for r in refs),
            same_edit_retained=sum(bool(r["same_edit_retained"]) for r in refs),
            manual_check=[r["key"] for r in refs if not r["exact_retained"]],
            old_general=len(regular),
            prior_all=sum(r["old_all"] for r in regular),
            new_all_labels=sum(r["labels_retained"] for r in regular),
            median_chars=median(r["chars"] for r in cases if r["new_query"]),
            max_chars=max(r["chars"] for r in cases),
        )
    write_json(out / "summary.json", report)
    for k in ("external", "dev"):
        print(k, report[k])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("panel", "other", "out"):
        p.add_argument(name, type=Path)
    compare(**vars(p.parse_args()))
