"""Join manual judgements after selection. Ranking never imports this file."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from math import comb
from pathlib import Path

from field_order import ORDERS
from project import ROOT, compact

from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

DOC = Path("research/combination_pool_20261215")
COVERAGE = ROOT / "20261215_combination_coverage_r01/pairs.tsv"
MIXED = ROOT / "20261215_combination_pool_fieldorder_r02"
METHODS = ("final", "native", "rrf", "interleave", "mixed")


def labels(paths, key):
    result = {}
    for path in paths:
        with path.open() as f:
            for r in csv.DictReader(f, delimiter="\t"):
                k = (r["case"], int(r[key]))
                assert k not in result
                result[k] = r
    return result


def save(path, rows):
    with path.open("x") as stream:
        w = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t")
        w.writeheader()
        w.writerows(rows)


def exact(n, m):
    return min(1, 2 * sum(comb(n + m, i) for i in range(min(n, m) + 1)) / 2 ** (n + m))


def main(dest):
    previous = labels([COVERAGE], "rank")
    prior = labels(DOC.glob("prior_*.tsv"), "native")
    change = labels([DOC / "review.tsv"], "native")
    fields = labels(DOC.glob("field_*.tsv"), "rank")
    data = json.loads((ORDERS / "inventory.json").read_text())
    assert len(data) == 36
    cases, rows, changed = [], [], []
    seen_native, seen_fields = set(), set()
    summaries = {}
    hits = defaultdict(lambda: defaultdict(set))
    for s in data:
        sid = s["sid"]
        case = dict(s)
        native_text = json.loads(
            (ROOT / "20261215_combination_pool_native_r02" / f"{sid}.json").read_text()
        )
        for method in METHODS:
            folder = (MIXED if method == "mixed" else ORDERS) / sid
            picks = json.loads((folder / (method + ".json")).read_text())
            prompt = (folder / (method + ".txt")).read_text()
            assert len(picks) <= 10
            assert len({p["B"] for p in picks}) == len(picks)
            assert len({frozenset((p["A"], p["B"])) for p in picks}) == len(picks)
            scores = []
            for p in picks:
                k = p["rank"]
                field = "edited" in p
                if field:
                    seen_fields.add((sid, k))
                    x = first = fields[sid, k]
                    assert method == "mixed"
                elif p["final"]:
                    x = first = previous[sid, p["final"]]
                    if compact(x["relation"]) != compact(p["relation"]):
                        changed.append(
                            dict(
                                case=sid,
                                method=method,
                                rank=k,
                                final=p["final"],
                                link=x["link"],
                            )
                        )
                else:
                    seen_native.add((sid, p["native"]))
                    first = prior[sid, p["native"]]
                    x = change.get((sid, p["native"]), first)
                    original = redact(native_text[p["native"] - 1]["relation"])
                    if compact(original) != compact(p["relation"]):
                        changed.append(
                            dict(
                                case=sid,
                                method=method,
                                rank=k,
                                native=p["native"],
                                link=x["link"],
                            )
                        )
                link = x["link"]
                assert (link == "U") == (sid == "S044")
                if p["relation"] and p["relation"] not in prompt:
                    raise ValueError((sid, method, k, "missing link in projection"))
                if link in ("R", "H", "E"):
                    hits[method]["any"].add(sid)
                if link in ("R", "E"):
                    hits[method]["direct"].add(sid)
                if first["link"] in ("R", "H", "E"):
                    hits[method]["first"].add(sid)
                scores.append(link)
                rows.append(
                    dict(
                        case=sid,
                        order=method,
                        rank=k,
                        a=p["a"],
                        b=p["b"],
                        final="" if field else p["final"],
                        native="" if field else p["native"],
                        initial="" if field else p["initial"],
                        field=int(field),
                        link=link,
                        first=first["link"],
                        note=x["note"],
                        relation=p["relation"],
                    )
                )
            case[method + "_labels"] = "".join(scores)
            case[method + "_relevant"] = (
                " ".join(
                    f"P{k}{link}"
                    for k, link in enumerate(scores, 1)
                    if link in ("E", "R", "H")
                )
                or "-"
            )
            if sum(x in ("E", "R", "H") for x in scores) >= 2:
                hits[method]["two"].add(sid)
        cases.append(case)
    assert seen_native == prior.keys() and seen_fields == fields.keys()
    for m in METHODS:
        subset = [r for r in rows if r["order"] == m and r["case"] != "S044"]
        positive = hits[m]["any"]
        gained = sorted(positive - hits["final"]["any"])
        lost = sorted(hits["final"]["any"] - positive)
        summaries[m] = dict(
            cases=len(positive),
            two=len(hits[m]["two"]),
            first=len(hits[m]["first"]),
            direct=sorted(hits[m]["direct"]),
            pairs=len(subset),
            counts=dict(Counter(r["link"] for r in subset)),
            gained=gained,
            lost=lost,
            p=exact(len(gained), len(lost)),
        )
    native = [x for x in rows if x["order"] == "native"]

    def tally(records):
        return dict(Counter(x["link"] for x in records))

    losses = {k: tally(r for r in native if bool(r[k])) for k in ("initial", "final")}
    losses["excluded_by_choose"] = tally(r for r in native if not r["initial"])
    losses["lost_at_complete"] = tally(
        r for r in native if r["initial"] and not r["final"]
    )
    losses["extra"] = tally(
        r for r in rows if r["order"] == "final" and not r["native"]
    )
    losses["field"] = tally(r for r in rows if r["field"])
    summary = dict(
        orders=summaries,
        combined=sorted(hits["final"]["any"] | hits["native"]["any"]),
        stages=losses,
        inventory={k: sum(x[k] for x in data) for k in data[0] if k != "sid"},
        render_changes=changed,
    )
    dest.mkdir()
    save(dest / "cases.tsv", cases)
    save(dest / "pairs.tsv", rows)
    (dest / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    main(parser.parse_args().out)
