"""Post-hoc slot adaptation of the positively rated sketches only. No regeneration."""

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_attention_20261212.controls import V, run

RESEARCH = Path("research/construct_attention_20261212")
RUNS = [
    (
        "P",
        Path("results/behavioral_masking/20261212_construct_attention_n10_r02"),
        "ratings.tsv",
    ),
    (
        "E",
        Path("results/behavioral_masking/20261212_construct_local_edit_n10_r01"),
        "edit_ratings.tsv",
    ),
]


def adapt(sid, name, code):
    # Convert printing to returning the logged arguments. Do not change inputs,
    # observation timing, exception handling or add an operation.
    if sid == "S045":
        if "print(" in code:
            code = (
                "logs = []\n"
                + code.replace("print(", "record(")
                + "\nreturn {'logs': logs}"
            )
            code = "def record(*args): logs.append(args)\n" + code
        return "", code
    if sid == "S030":
        if name == "E12":
            code += (
                "\nreturn test_multipart_streaming_bad_initial_boundary_observations()"
            )
        return "", code
    if sid == "S019":
        imports = """import { item } from '~/schema/item/index.js'
import { string } from '~/schema/string/index.js'
import { ZodSchemer } from '~/schema/actions/zodSchemer/index.js'"""
        code = code.split("\n", 2)[2].replace("console.log(", "record(")
        return (
            imports,
            "const logs = []; const record = (...args) => {logs.push(args)};\n"
            + code
            + "\nreturn {logs}",
        )
    if sid == "S006":
        return (
            "import { createContainer } from '../container'\nimport { asFunction } from '../resolvers'",
            code,
        )
    if sid in ("S005", "S015", "S037"):
        if name == "P06":
            imports = "import syntax from '/app/lib/syntax/index.js';"
            code = code.replace(
                "const syntax = require('/app/lib/syntax/index.js'), s", "const s"
            )
        else:
            if sid == "S037":
                code = code.replace("from './src'", "from '../../src'")
            imports, code = (
                code.split(";", 1)
                if name in {"P14", "P16", "P36"}
                else code.split("\n", 1)
            )
            assert imports.startswith("import ")
        code = code.strip()
        if code.startswith("test(") and sid == "S037":
            code = code.split("=> {", 1)[1].rstrip(";").rstrip()
            assert code.endswith("})")
            code = code[:-2]
        if "console.log(" in code:
            code = (
                "const logs = []; const record = (...args) => {logs.push(args)};\n"
                + code.replace("console.log(", "record(")
            )
            if name != "P14":
                code += "\nreturn {logs}"
        return imports, code
    raise ValueError(name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    jobs = []
    if not args.preview:
        args.out.mkdir(parents=True)
    for prefix, source, ratings in RUNS:
        with (RESEARCH / ratings).open() as f:
            for row in csv.DictReader(f, delimiter="\t"):
                if row["reached"] != "1":
                    continue
                sid = row["case"]
                name = prefix + row["id"]
                code = read_json(source / row["id"] / "proposal.json")["test"]
                imports, body = adapt(sid, name, code)
                orig = V / "cases" / sid / "agentic_construct"
                cid = read_json(orig / "discovered_context.json")["admitted_ids"][0]
                plans = {
                    "D": next(
                        (orig / "exec").glob(f"*_{cid}/native_delivered/plan.json")
                    ),
                    "R": V
                    / "post_freeze_reference"
                    / sid
                    / cid
                    / "native_reference/plan.json",
                }
                plan = read_json(plans["D"])
                wrapped = wrap_stage3_atomic_test(
                    {"imports": imports, "body": body},
                    slot_dest=plan["files"][0]["destination"],
                    slot_cmd=plan["command"],
                )
                assert wrapped["ok"], wrapped
                if args.preview:
                    print(name, sid, imports[:24], body[:29], body[-36:])
                    continue
                test = args.out / sid / name / "probe_run.txt"
                test.parent.mkdir(parents=True)
                test.write_text(wrapped["code"])
                jobs.extend((sid, name, s, path, test) for s, path in plans.items())
    if not args.preview:
        with ThreadPoolExecutor(max_workers=4) as pool:
            write_json(args.out / "observations.json", list(pool.map(run, jobs)))


if __name__ == "__main__":
    main()
