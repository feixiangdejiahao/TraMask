"""Compare ranked outcomes after ranking. Never import evaluation labels into selection."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_paths_20261216.domain import PREFIX, ROOT


def signature(r):
    return tuple(r[k] for k in ("host", "donor", "keep", "control", "variant", "read"))


def compare(panel, out):
    out.mkdir()
    changes, totals = [], {}
    keys = read(panel / "summary.json")
    for name in ("dev", "external"):
        ext = name == "external"
        base = ROOT / (PREFIX + ("broad_r04" if ext else "domain_r03"))
        labels = read_rows(ROOT / (PREFIX + "domain_review_r02") / (name + ".tsv"))
        tally = Counter()
        report = []
        for label in labels:
            key = label["key" if ext else "case"]
            stats = keys[key]
            assert stats["external"] == ext
            previous = read(base / key / ("expanded.json" if ext else "choices.json"))
            choices = read(panel / key / "choices.json")
            uses = {r["label"]: r for r in read(panel / key / "uses.json")}
            old = {r["label"]: r for r in read(base / key / "uses.json")}
            assert all(
                uses[k]["id"] == r["id"] for k, r in old.items() if k[0] in ("U", "X")
            )
            origin = {signature(r): r["rank"] for r in previous}
            ranks = {signature(r): r["rank"] for r in choices if "invalid" not in r}
            kept = {a: ranks[s] for s, a in origin.items() if s in ranks}
            hits = label["expanded_named" if ext else "expanded_rank"]
            confirmed = [int(i) for i in hits.split(",") if i and int(i)]
            for r in choices:
                if "invalid" in r or signature(r) in origin:
                    continue
                changes.append(
                    {
                        "key": key,
                        "group": name,
                        "rank": r["rank"],
                        "path": uses[r["host"]]["path"],
                        "host": r["host"],
                        "donor": r["donor"],
                        "slot": r["path"]["slot"],
                        "keep": r["keep"],
                        "control": r["control"],
                        "variant": r["variant"],
                        "read": r["read"],
                    }
                )
            added = sorted(set(ranks.values()) - set(kept.values()))
            removed = sorted(set(origin.values()) - set(kept))
            info = {
                "key": key,
                "old": len(previous),
                "new": len(ranks),
                "prior_hits": confirmed,
                "kept_hits": [kept[n] for n in confirmed if n in kept],
                "missing_hits": [n for n in confirmed if n not in kept],
                "removed": removed,
                "added": added,
            }
            report.append(info)
            tally.update(
                cases=1,
                old=info["old"],
                new=info["new"],
                before=bool(previous),
                after=bool(ranks),
                moved=bool(removed or added),
                added=len(added),
                removed=len(removed),
                covered=bool(confirmed),
                unchanged_hits=bool(info["kept_hits"]),
            )
        assert len(report) == sum(s["external"] == ext for s in keys.values())
        save(out / (name + ".tsv"), report)
        totals[name] = dict(tally)
    save(out / "added.tsv", changes)
    write(out / "summary.json", totals)
    print(totals)


if __name__ == "__main__":
    compare(*map(Path, sys.argv[1:]))
