"""Native evaluation adapter for the two cattrs deliveries, after freezing precursor.py output."""

import ast
import json
import sys
from pathlib import Path
from collections import defaultdict
from hashlib import sha256

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import TASKS, TRIALS, read
from experiments.behavioral_masking.ecgc_boundary_20261216.verify_dto import execute


def adapter(rows, hosts):
    lines = [
        "from attrs import define",
        "from cattrs import BaseConverter, Converter",
        "import json",
    ]
    for n, v in enumerate(rows, 1):
        source = hosts[v["host"]]
        assert v["producer"] in source and v["consumer"] in source
        (node,) = [
            z
            for z in ast.walk(ast.parse(source))
            if isinstance(z, ast.ClassDef)
            and v["producer"].endswith(", " + z.name + ")")
        ]
        lines.append(ast.unparse(node))
        receiver = v["consumer"].split(".")[0]
        factory = v["producer"].split(".")[0]
        classes = (
            "(Converter,)"
            if "c = Converter()" in source
            else "(BaseConverter,Converter)"
        )
        lines.extend(
            [
                f"for C in {classes}:",
                f'    for arm,data in [("control",{v["before"]}),("variant",{v["after"]})]:',
                f"        {factory} = C()",
                f"        {receiver} = {v['producer'].replace(v['before'], 'data', 1)}",
                f"        out = {v['consumer']}",
                f'        print(json.dumps([{{"case":{n},"converter":C.__name__,"arm":arm,"complete":{receiver}.is_complete,"before":repr({receiver}.value),"value":repr(out.value),"after_complete":out.is_complete}}]))',
            ]
        )
    return "\n".join(lines) + "\n"


def run(panel, source, out):
    out.mkdir()
    groups = defaultdict(list)
    for row in read_rows(source / "joint.tsv"):
        groups[row["key"]].append(row)
    trials = deliveries()
    report = []
    for key, rows in groups.items():
        target = out / key
        target.mkdir()
        hosts = {v["label"]: v["text"] for v in read_json(panel / key / "uses.json")}
        script = target / "probe.py"
        script.write_text(adapter(rows, hosts))
        case = trials[key]
        trial = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
        task = TASKS / case["task"]
        assert (
            trial["state"]["base"]
            == read_json(task / "tests/config.json")["base_commit"]
        )
        delivered = Path(case["patch"])
        assert delivered.read_bytes() == Path(trial["case"]["patch"]).read_bytes()
        write_json(
            target / "input.json",
            dict(
                rows=rows,
                digest=sha256(script.read_bytes()).hexdigest(),
                base=trial["state"]["base"],
            ),
        )
        for side, patch in [("D", delivered), ("R", task / "solution/solution.patch")]:
            directory = target / side
            status = execute(directory, trial, patch, script, "python /tmp/input")
            write_json(directory / "status.json", dict(status=status))
            if status != 0:
                print(directory, status)
                continue
            for line in (directory / "execution.log").read_text().splitlines():
                if line.startswith("[{"):
                    (x,) = json.loads(line)
                    report.append(dict(key=key, side=side, **x))
    if report:
        save(out / "outcomes.tsv", report)


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
