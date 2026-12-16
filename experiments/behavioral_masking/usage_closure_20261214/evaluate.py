"""Join hand-reviewed witnesses with each closed selection by source and byte ranges."""

import argparse
import re
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    read,
    rows,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.usage_closure_20261214.pilot import STUDY

REVIEWS = Path("research/usage_closure_20261214")
PILOT = Path(f"{STUDY}_pilot_r10")


def index(path):
    data = rows(path)
    return {r["trial"]: r for r in data}


def delivered(folder):
    choices = read_json(folder / "choices.json")
    packages = read(folder / "packages.json.gz")
    return {
        f"P{c['rank']}{side}": p
        for c in choices
        for side, p in zip("AB", packages[c["complete_identity"]], strict=True)
    }


def pilot(t, refs):
    selected = read_json(PILOT / (t + ".json"))
    stock = read(Path(f"{ROOT}_domain_r02") / (t + ".json.gz"))["material"]
    stock += read_json(Path(f"{ROOT}_inputs_r07") / (t + ".json"))
    supplements = read_json(PILOT / (t + ".contexts.json"))["extra"]
    for ref in refs:
        side = ref[-1]
        c = selected[int(ref[1:-1]) - 1]
        idx = c[side.lower()]
        p = stock[idx] if idx < len(stock) else supplements[str(idx)]
        assert p["id"] == c[side]
        yield ref, p


def locate(t, reviewed, slots):
    """A member may move, but the same name or same path alone does not suffice."""
    result = {}
    for ref, p in reviewed.items():
        locations = [k for k, q in slots.items() if q["id"] == p["id"]]
        if not locations:
            continue
        loc = ref if ref in locations else locations[0]
        for key in ("sha256", "path", "ranges", "text", "kind"):
            assert slots[loc][key] == p[key], (t, ref, loc, key)
        result[ref] = loc
    return result


def excerpts(folder):
    # Manual render reviews identify the actual prompt characters, not just a package.
    body = (folder / "uses.txt").read_text()
    headers = list(
        re.finditer(r"^--- (P\d+\.[AB](?: = P\d+\.[AB])*) [^\n]*\n", body, re.MULTILINE)
    )
    end = len(body)
    visible = {}
    for marker in reversed(headers):
        for tag in marker.group(1).split(" = "):
            visible[tag.replace(".", "")] = body[marker.end() : end]
        end = marker.start() - 1
    return visible


def structure(refs):
    if len(refs) == 1:
        return "one_fragment"
    if len({r[:-1] for r in refs}) == 1:
        return "both_sides"
    return "cross_pair"


def tally(records):
    return {
        "n": len(records),
        "tasks": len({r["task"] for r in records}),
        **{
            k: sum(r[k] for r in records)
            for k in ("prior", "pool", "local", "full", "changed", "gain", "loss")
        },
        "structure": dict(Counter(r["structure"] for r in records)),
        "gained_by_structure": dict(
            Counter(r["structure"] for r in records if r["gain"])
        ),
    }


def evaluate(arms, out):
    render_review = index(REVIEWS / "render_refs.tsv")
    baseline = index(Path(f"{ROOT}_evaluation_r01/paired.tsv"))
    prior_cost = index(Path(f"{ROOT}_ablation_r01/arms.tsv"))
    manual = {r["trial"]: r for f in REVIEWS.glob("*/review.tsv") for r in rows(f)}
    audits = {key: index(path / "audit.tsv") for key, path in arms.items()}
    assert len(baseline) == 93 and all(
        a.keys() == baseline.keys() for a in audits.values()
    )
    assert manual.keys() == {
        t for t, r in baseline.items() if not int(r["conservative"])
    }
    records = []
    proof = []
    for t, r in baseline.items():
        model = audits["full"][t]["model"]
        assert all(
            a[t]["model"] == model and a[t]["task"] == r["task"]
            for a in audits.values()
        )
        folder = Path(model) / t
        old = delivered(Path(f"{ROOT}_final_r03") / folder)
        selections = {
            "prior": old,
            **{k: delivered(path / folder) for k, path in arms.items()},
        }
        reviewed_folder = Path(f"{STUDY}_full_r01") / folder
        if t in render_review:
            note = render_review[t]
            audited_programs = delivered(reviewed_folder)
            reviewed = {k: audited_programs[k] for k in note["refs"].split(",")}
            scope, basis, log = "render", note["basis"], ""
        elif t in manual:
            note = manual[t]
            assert Path(note["experiment"]).is_file()
            reviewed = dict(pilot(t, note["refs"].split(",")))
            scope, basis, log = note["scope"], note["basis"], note["experiment"]
        else:
            reviewed = {k: old[k] for k in r["new_refs"].split(",")}
            scope, basis, log = "previous", r["reviewed_basis"], ""
        assert reviewed and scope in {
            "previous",
            "render",
            "local",
            "citation",
            "missing",
        }
        positions = {k: locate(t, reviewed, slots) for k, slots in selections.items()}
        hits = {
            k: int(scope != "missing" and refs.keys() == reviewed.keys())
            for k, refs in positions.items()
        }
        assert hits["prior"] == int(r["conservative"]), (t, hits)
        audited = locate(t, reviewed, delivered(reviewed_folder))
        witness = excerpts(reviewed_folder)
        render = {name: excerpts(path / folder) for name, path in arms.items()}
        for ref, p in reviewed.items():
            evidence = witness[audited[ref]]
            assert evidence
            for name in arms:
                if ref in positions[name]:
                    text = render[name][positions[name][ref]]
                    assert text == p["text"] or text == evidence, (t, ref, name)
            proof.append(
                {
                    "trial": t,
                    "reviewed": ref,
                    "origin": scope,
                    **{k: loc.get(ref, "") for k, loc in positions.items()},
                    "id": p["id"],
                    "kind": p["kind"],
                    "path": p["path"],
                    "sha256": p["sha256"],
                    "ranges": str(p["ranges"]),
                    "audited_render": audited[ref],
                    "verbatim_in_full": int(
                        ref in positions["full"]
                        and p["text"] == render["full"][positions["full"][ref]]
                    ),
                }
            )
        changed = {k: p["id"] for k, p in old.items()} != {
            k: p["id"] for k, p in selections["full"].items()
        }
        records.append(
            {
                "trial": t,
                "model": r["model"],
                "task": r["task"],
                "group": r["group"],
                **hits,
                "gain": int(hits["full"] > hits["prior"]),
                "loss": int(hits["full"] < hits["prior"]),
                "changed": int(changed),
                "scope": scope,
                "structure": structure(positions["full"].values())
                if hits["full"]
                else "missing",
                "reviewed_refs": ",".join(reviewed),
                "full_refs": ",".join(positions["full"].values()),
                "links": audits["full"][t]["links"],
                "uses_prior": int(prior_cost[t]["new_uses_bytes"]),
                "uses_full": int(audits["full"][t]["uses_bytes"]),
                "basis_at_review": basis,
                "experiment": log,
            }
        )
    summary = {"overall": tally(records)}
    for field in ("group", "model"):
        summary[field] = {
            k: tally([r for r in records if r[field] == k])
            for k in sorted({r[field] for r in records})
        }
    summary["arms"] = {k: str(path) for k, path in arms.items()}
    summary["uses_prior_median"] = median(r["uses_prior"] for r in records)
    summary["cost"] = {
        k: {
            field: median(float(row[field]) for row in a.values())
            for field in (
                "pairs",
                "programs",
                "original_bytes",
                "uses_bytes",
                "search_s",
                "total_s",
            )
        }
        for k, a in audits.items()
    }
    summary["links"] = dict(
        Counter(
            x.split(" ", 1)[1] for r in records for x in r["links"].split(" | ") if x
        )
    )
    out.mkdir()
    save(out / "paired.tsv", records)
    save(out / "witnesses.tsv", proof)
    write_json(out / "summary.json", summary)
    print(summary["overall"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for name in ("pool", "local", "full", "out"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    evaluate({"pool": args.pool, "local": args.local, "full": args.full}, args.out)
