"""Check the actual P and U identities shown to every R13 writer."""

import argparse
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.transfer import render_fragments
from experiments.behavioral_masking.construct_intervention_20261213.sources import (
    counts,
    table,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

LINK = re.compile(r"^\[P(\d+) \| A=U(\d+) B=U(\d+)\]$", re.MULTILINE)
STEPS = re.compile(r"^\[step (\d+),", re.MULTILINE)


def sent(text):
    return redact(
        re.sub(
            r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z]{2,}\b",
            "[use a synthetic email address]",
            text,
        )
    )


def prompt(root, sid, slot):
    path = (
        root
        / "gen/cases"
        / sid
        / f"agentic_construct/exec/slot_{slot:02d}/agent/turn_01_request.json"
    )
    return read_json(path)["messages"]


def inspect(root):
    plan = read_json(root / "plan/plan.json")
    original = Path(plan["original"]).parent
    fixed = plan["method"] == "r13_fixed"
    program = (root / "gen/program.txt").read_text()
    for sid in plan["cases"]:
        src = root / "plan/cases" / sid
        old = original / "plan/cases" / sid
        evidence = read_json(src / "evidence.json")
        assert (src / "factors").samefile(old / "factors")
        assert evidence["pairs"] == read_json(old / "evidence.json")["pairs"]
        assert (
            evidence["checks"]
            == read_json(Path(plan["writer_checks"]) / f"{sid}.json")["text"]
        )
        if fixed:
            for name in ("uses", "gates", "design", "selection.json"):
                assert (src / name).samefile(old / name)
        else:
            assert not (src / "uses").is_symlink()
            for stage in ("uses", "gates", "design"):
                req = src / stage / "request.json"
                if not req.exists():
                    assert sid in plan["failures"]
                    break
                system, user = read_json(req)["messages"]
                assert system == read_json(old / stage / "request.json")["messages"][0]
                if stage == "uses":
                    assert redact(evidence["checks"]) in user["content"]
                else:
                    assert not re.search(
                        r'^R\d+\. \{"pair":', user["content"], re.MULTILINE
                    )
        full = read_json(src / "uses/request.json")["messages"][1]["content"]
        links = {int(i): [int(a), int(b)] for i, a, b in LINK.findall(full)}
        pairs = {p["rank"]: p for p in evidence["pairs"]}
        assert links.keys() == pairs.keys()
        steps = set(map(int, STEPS.findall(evidence["checks"])))
        items = read_json(src / "selection.json")
        for q in items:
            if "invalid" in q:
                continue
            slot = q["rank"]
            system, user = prompt(root, sid, slot)
            assert system["content"] == program
            text = user["content"]
            ((p, a, b),) = LINK.findall(text)
            p = int(p)
            assert links[p] == [int(a), int(b)], (sid, slot)
            shown = {
                n: dict(pairs[p][side], uid=n)
                for n, side in zip(links[p], "AB", strict=True)
            }
            assert sent(render_fragments(shown.values(), 1550)) in text, (sid, slot)
            if q["pair_ranks"]:
                assert p in q["pair_ranks"]
            for key in ("contrast", "change", "read"):
                assert sent(q[key]) in text, (sid, slot, key)
            if fixed:
                old_prompt = prompt(original, sid, slot)[1]["content"]
                assert int(LINK.search(old_prompt)[1]) == p
            seen = set(map(int, STEPS.findall(text)))
            missing = set(q["steps"]) - steps
            assert all(
                f"Step {n} unavailable in this history." in text for n in missing
            )
            mentioned = {
                int(i)
                for row in q["basis"]
                for i in re.findall(r"\bU(\d+)\b", row["use"])
            }
            yield {
                "case": sid,
                "slot": slot,
                "shown": f"P{p}",
                "source_a": f"U{a}",
                "source_b": f"U{b}",
                "requested": 1,
                "cited_pair": int(bool(q["pair_ranks"])),
                "multiple_pairs": int(len(q["pair_ranks"]) > 1),
                "step_citations": len(q["steps"]),
                "step_unavailable": len(missing),
                "available_but_not_shown": len(set(q["steps"]) - missing - seen),
                "mentions_unshown": int(bool(mentioned - shown.keys())),
                "setup": int("RELATED SETUP FROM A RUNNER" in text),
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    slots = list(inspect(args.run))
    summary = counts(slots)
    assert summary["requested"] == len(
        list(
            args.run.glob(
                "gen/cases/*/agentic_construct/exec/*/agent/turn_01_request.json"
            )
        )
    )
    args.out.mkdir(parents=True)
    table(args.out / "slots.tsv", slots)
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
