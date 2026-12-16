"""Replay frozen author assignments, with no LLM calls or execution of generated code."""

import argparse
import importlib.util
import re
from collections import Counter
from itertools import pairwise
from os.path import commonprefix
from pathlib import Path
from time import process_time

from eviweave.artifacts import read_json, write_json
from eviweave.experiment_input import pair_writer_evidence, reuse_inputs
from eviweave.grounded import REUSE_PROGRAM
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import prompt, sent


def load_snapshot(directory, name):
    spec = importlib.util.spec_from_file_location(
        f"eviweave.before_{name}", directory / "eviweave" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prefix_bytes(prompts):
    ordered = sorted(sent(p).encode() for p in prompts)
    return sum(len(commonprefix((a, b))) for a, b in pairwise(ordered))


def parts(text):
    return re.split(
        r"\n\n(?=(?:CITED USES|HISTORICAL EXAMPLE [^\n]+|IMPLEMENTATION EXCERPT|"
        r"RELATED SETUP FROM A RUNNER [^\n]+|BASE CALL SITE|IMPORT PATHS|"
        r"EXAMPLE IN THIS TEST DIRECTORY [^\n]+|SOURCE USES [^\n]+|"
        r"OPERATION AND LIVE SETUP|MATCHED INPUTS|DIRECT OBSERVATION)\n)",
        text,
    )


def fixed(text):
    head = ["IMPORT PATHS", "IMPLEMENTATION EXCERPT"]
    return "\n\n".join(
        sorted(
            parts(text),
            key=lambda s: (
                head.index(s.split("\n")[0]) if s.split("\n")[0] in head else 2
            ),
        )
    )


def replay(before, run, inputs, out):
    old = load_snapshot(before, "experiment_input")
    projection = load_snapshot(before, "usage_projection")
    old.sibling_example = projection.sibling_example
    old.project_imports = projection.project_imports
    totals = Counter()
    cases = {}
    for f in sorted(inputs.glob("S*.json")):
        sid = f.stem
        plan = run / "plan/cases" / sid
        items = read_json(plan / "selection.json")
        evidence = pair_writer_evidence(read_json(plan / "evidence.json"))
        data = read_json(f)
        args = data["slot"], evidence, data["sources"], data["paths"]
        activation = {i["rank"]: [] for i in items}
        started = process_time()
        baseline = [old.experiment_input(item, *args, by_pair=True) for item in items]
        elapsed = process_time() - started
        started = process_time()
        batch = reuse_inputs(items, *args, activation)
        elapsed_new = process_time() - started
        current = [batch[i["rank"]] for i in items]
        for item, a, b in zip(items, baseline, current, strict=True):
            request = prompt(run, sid, item["rank"])[1]["content"]
            assert sent(a) in request, (sid, item["rank"], "archived request")
            assert Counter(parts(a)) == Counter(parts(b)), (
                sid,
                item["rank"],
                "content",
            )
        group = {
            "slots": len(items),
            "cpu_before": elapsed,
            "cpu_after": elapsed_new,
            "before": prefix_bytes(baseline),
            "fixed": prefix_bytes(map(fixed, baseline)),
            "after": prefix_bytes(current),
            "focus_bytes": sum(len(sent(a).encode()) for a in baseline),
        }
        for label in ("IMPORT PATHS", "IMPLEMENTATION EXCERPT"):
            values = [
                next((s for s in parts(a) if s.startswith(label + "\n")), "")
                for a in baseline
            ]
            group[label] = int(len(set(values)) == 1 and bool(values[0]))
        cases[sid] = group
        totals.update(group)
        totals["improved"] += group["after"] > group["before"]
        totals["regressed"] += group["after"] < group["before"]
        print(sid, group, flush=True)
    totals["program_chars_before"] = len((run / "gen/program.txt").read_text())
    totals["program_chars_after"] = len(REUSE_PROGRAM)
    out.mkdir(parents=True)
    write_json(out / "prefix.json", {"totals": totals, "cases": cases})
    print(dict(totals))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for field in ("before", "run", "inputs", "out"):
        cli.add_argument(field, type=Path)
    args = cli.parse_args()
    replay(args.before, args.run, args.inputs, args.out)
