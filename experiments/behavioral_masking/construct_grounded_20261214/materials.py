"""Rebuild prompts from blind inputs and existing replies only. No model calls."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave import grounded
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_cross_20261213.inputs import inputs
from experiments.behavioral_masking.construct_grounded_20261214.verify import (
    prompt,
    sent,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import (
    RESULTS_BM,
    load_blind_case_inputs,
)


def compare(run, method, out):
    plan = read_json(run / "plan/plan.json")
    tasks, pairs, _, _ = load_blind_case_inputs(plan["cases"])
    cases = []
    for sid in plan["cases"]:
        src = run / "plan/cases" / sid
        task = tasks[sid]
        evidence = inputs(sid, pairs[sid], method, Path(plan["checks"]))
        if evidence != dict(read_json(src / "evidence.json"), cross=method):
            raise ValueError(f"{sid}: different source material")
        design = read_json(src / "design/request.json")["messages"]
        before = [message["content"] for message in design]
        system, body = grounded.design_input(task, evidence)
        case = Counter(
            design_equal=before == [system, redact(body)],
            valid=0,
            writer_binding_changed=0,
        )
        if sid not in plan["failures"]:
            selected = grounded.experiments(
                read_json(src / "design/parsed.json"), evidence
            )
            if method == "grounded_challenge":
                # Compare to the first-pass selections. Never use the old
                # challenge's answers as responses to the new request.
                instruction, payload = grounded.challenge_input(
                    task, selected, evidence
                )
                payload = redact(payload)
                prior = read_json(src / "challenge/request.json")["messages"]
                case.update(
                    old_chars=sum(len(msg["content"]) for msg in prior),
                    new_chars=len(instruction) + len(payload),
                    pair_definitions=len(evidence["relations"]),
                )
                used = set()
                for item in selected[len(evidence["changes"]) :]:
                    if "invalid" in item:
                        continue
                    linked = [
                        rank
                        for rank in item["pair_ranks"]
                        if str(rank) in evidence["relations"]
                    ]
                    used.update(linked)
                    label = ", ".join(f"P{i}" for i in linked) or "no linked call"
                    if f"Slot {item['rank']} ({label})\n" not in payload or any(
                        redact(f"P{i} " + evidence["relations"][str(i)]) not in payload
                        for i in linked
                    ):
                        raise ValueError(f"{sid}: lost slot or link")
                    case.update(
                        valid=1, linked=int(bool(linked)), references=len(linked)
                    )
                case.update(sent_definitions=len(used))
                write_json(
                    out / run.name / sid / "unissued.json",
                    {"instruction": instruction, "payload": payload},
                )
            else:
                if read_json(src / "selection.json") != selected:
                    raise ValueError(f"{sid}: altered selection")
                for item in selected:
                    if "invalid" in item:
                        continue
                    _, original = prompt(run, sid, item["rank"])
                    _, uses, history, setup = grounded.writer_context(item, evidence)
                    case.update(
                        valid=1,
                        writer_binding_changed=int(
                            any(
                                s and sent(s) not in original["content"]
                                for s in (uses, history, setup)
                            )
                        ),
                    )
        cases.append({"case": sid, **case})
    table(out / (run.name + ".tsv"), cases)
    return {k: sum(row.get(k, 0) for row in cases) for k in cases[0] if k != "case"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir()
    info = {}
    for tag, method in [
        ("r01", "grounded_minimal"),
        ("r14", "grounded_transfer"),
        ("r15", "grounded"),
        ("r17", "grounded_challenge"),
    ]:
        root = RESULTS_BM / f"20261214_construct_grounded_{tag}"
        info[tag] = compare(root, method, out)
        print(tag, info[tag])
    write_json(out / "summary.json", info)
