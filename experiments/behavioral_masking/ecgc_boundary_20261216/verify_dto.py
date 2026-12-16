"""Offline evaluation of the frozen first proposal, preserving the whole U24 test."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json

KEY = "e47c48831189382f"


def freeze(panel, out):
    choice = read_json(panel / "choices.json")[0]
    assert choice["rank"] == 1 and choice["host"] == "U24"
    field = choice["joint"]["projection"]
    assert field == "json.attributes.node.type"
    (host,) = [
        p for p in read_json(panel / "uses.json") if p["label"] == choice["host"]
    ]
    source = host["text"]
    offset = choice["path"]["at"]["span"][1]
    assert source[:offset].endswith("JSON.parse(JSON.stringify(dto))")
    # Both projections refer to one parsed object. Record even if an original
    # assertion fails. JSON.stringify would silently omit an undefined value.
    recording = """
    const control = {
      schemaDefsDefined: json.$schemaDefs !== undefined,
      refDefined: json.attributes.node.$ref !== undefined
    }
    const type = json.attributes.node.type
    const variant = type === undefined ? { defined: false } : { defined: true, type }
    console.log('DTO ' + JSON.stringify({ control, variant }))"""
    probe = source[:offset] + recording + source[offset:] + "\n"
    out.mkdir()
    (out / "probe.ts").write_text(probe)
    write_json(
        out / "frozen.json",
        {
            "key": KEY,
            "choice": choice,
            "host": host,
            "probe_sha256": sha256(probe.encode()).hexdigest(),
        },
    )


def execute(folder, data, patch, payload, script):
    folder.mkdir()
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--pull=never",
        "--entrypoint",
        "bash",
        "-w",
        "/app",
        "-v",
        f"{patch.resolve()}:/tmp/variant.patch:ro",
        "-v",
        f"{payload.resolve()}:/tmp/input:ro",
        data["image"],
        "-ec",
        'test "$(git rev-parse HEAD)" = "$1"\n'
        "git apply --whitespace=nowarn /tmp/variant.patch\n"
        "export NO_COLOR=1\n" + script,
        "dto",
        data["state"]["base"],
    ]
    write_json(folder / "command.json", cmd)
    with (folder / "execution.log").open("x") as log:
        try:
            status = subprocess.run(
                cmd, stdout=log, stderr=subprocess.STDOUT, timeout=100, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    return status


def verify(out):
    from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
    from experiments.behavioral_masking.ecgc_all_20261215.panel import (
        TASKS,
        TRIALS,
        read,
    )

    case = deliveries()[KEY]
    data = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
    delivered = Path(case["patch"])
    assert delivered.read_bytes() == Path(data["case"]["patch"]).read_bytes()
    task = TASKS / case["task"]
    assert data["state"]["base"] == read_json(task / "tests/config.json")["base_commit"]
    suite = task / "tests/test.patch"
    ctrf = delivered.parents[1] / "verifier/ctrf.json"
    results = {
        "base": data["state"]["base"],
        "image": data["image"],
        "test_patch_sha256": sha256(suite.read_bytes()).hexdigest(),
        "ctrf": str(ctrf),
        "historical_failures": [
            row
            for row in read_json(ctrf)["results"]["tests"]
            if row["status"] == "failed"
        ],
    }
    patches = [("D", delivered), ("R", task / "solution/solution.patch")]
    for side, patch in patches:
        folder = out / side
        folder.mkdir()
        probe_status = execute(
            folder / "probe",
            data,
            patch,
            out / "probe.ts",
            "cp /tmp/input src/schema/lazy/ew-dto.unit.test.ts\n"
            "node_modules/.bin/vitest run src/schema/lazy/ew-dto.unit.test.ts",
        )
        rows = [
            json.loads(line.strip().removeprefix("DTO "))
            for line in (folder / "probe/execution.log").read_text().splitlines()
            if line.strip().startswith("DTO ")
        ]
        if probe_status == 0:
            assert len(rows) == 1
        original_status = execute(
            folder / "benchmark",
            data,
            patch,
            suite,
            "git apply --whitespace=nowarn /tmp/input\n"
            "NODE_OPTIONS='--require tsx/cjs --import tsx/esm' "
            "node_modules/.bin/vitest run --config vitest.new.config.ts --reporter=verbose",
        )
        results[side] = {
            "patch_sha256": sha256(patch.read_bytes()).hexdigest(),
            "probe_status": probe_status,
            "rows": rows,
            "benchmark_status": original_status,
        }
        print(side, results[side], flush=True)
    write_json(out / "observations.json", results)

    return data, patches


def freeze_rejected(run, out):
    """Counterfactual for raw #2, separate from all accepted proposals."""
    panel = run / "eval_ds" / KEY
    proposal = read_json(run / "first" / KEY / "parsed.json")["selected"][1]
    rejection = read_json(panel / "choices.json")[3]
    assert rejection == {"invalid": "ambiguous or missing original operand", "rank": 4}
    assert proposal["target"] == "U11.1"
    (host,) = [p for p in read_json(panel / "uses.json") if p["label"] == "U11"]
    source = host["text"]
    before = """() => {
      throw new Error('boom')
    }"""
    delta = proposal["delta"]
    assert source.count(before) == 1 and " ".join(before.split()) == delta["before"]
    assert delta["after"] == "() => undefined"
    out.mkdir()
    write_json(
        out / "frozen.json",
        {
            "key": KEY,
            "raw_rank": 2,
            "proposal": proposal,
            "rejection": rejection,
            "host": host,
        },
    )
    for label, operand in [("control", before), ("variant", delta["after"])]:
        probe = (
            source.replace(before, operand)
            .replace(
                "    try {",
                "    console.log('First check matched DynamoDBToolboxError')\n    try {",
            )
            .replace(
                "      l.check()\n",
                "      l.check()\n      console.log('Second check returned')\n",
            )
            .replace(
                "      expect((e as DynamoDBToolboxError).code)",
                "      const code = (e as DynamoDBToolboxError).code\n"
                "      console.log('Second check caught', code)\n      expect(code)",
            )
        )
        (out / f"{label}.ts").write_text(probe + "\n")


def corrected_imports(out):
    # Trajectory message 171 corrected the imports from the smoke test in U24.
    # Reuse exactly those imports, keeping the frozen body byte for byte.
    corrected = out / "corrected"
    corrected.mkdir()
    imports = """import { DynamoDBToolboxError } from '~/errors/index.js'
import { Formatter, JSONSchemer, Parser, SchemaDTO, fromSchemaDTO } from '~/index.js'
import { ZodSchemer } from '~/schema/actions/zodSchemer/index.js'
import { anyOf, item, lazy, list, map, string } from '~/schema/index.js'
import type { MapSchema } from '~/schema/index.js'
"""
    body = (out / "probe.ts").read_text()
    (corrected / "probe.ts").write_text(imports + body[body.index("describe(") :])


def comparison_inputs(out):
    """Run the two exact projections on fresh objects with no gating assertions."""
    dto = (out / "corrected/probe.ts").read_text()
    setup = dto[: dto.index("    const type =")]
    suffix = dto[dto.index("    const imported =") :].replace(
        "expect(imported.build(Parser).parse(data)).toStrictEqual(data)",
        "imported.build(Parser).parse(data)",
    )
    first = out / "corrected/comparison"
    first.mkdir()
    for label, record in [
        ("control", "    console.log('ROW ' + JSON.stringify(control))\n"),
        (
            "variant",
            """    const type = json.attributes.node.type
    console.log('ROW ' + JSON.stringify({ ...control, typeDefined: type !== undefined, type }))
""",
        ),
    ]:
        (first / f"{label}.ts").write_text(setup + record + suffix)
    second = out / "rejected/comparison"
    second.mkdir()
    for label in ["control", "variant"]:
        test = (out / f"rejected/{label}.ts").read_text()
        test = (
            test[: test.index("    expect(")]
            + """    let first = { threw: false, instance: false }
    try {
      l.check()
    } catch (error) {
      first = { threw: true, instance: error instanceof DynamoDBToolboxError }
    }
    try {
      l.check()
      console.log('ROW ' + JSON.stringify({ first, second: { threw: false } }))
    } catch (error) {
      const code = (error as DynamoDBToolboxError).code
      const second = { threw: true, codeDefined: code !== undefined, code }
      console.log('ROW ' + JSON.stringify({ first, second }))
    }
  })
})
"""
        )
        (second / f"{label}.ts").write_text(test)


def run_inputs(folder, labels, data, patches):
    results = {}
    for side, patch in patches:
        (folder / side).mkdir()
        for label in labels:
            target = folder / side / label
            status = execute(
                target,
                data,
                patch,
                folder / f"{label}.ts",
                "cp /tmp/input src/schema/lazy/ew-dto.unit.test.ts\n"
                "node_modules/.bin/vitest run --minWorkers=1 --maxWorkers=1 "
                "src/schema/lazy/ew-dto.unit.test.ts",
            )
            lines = [
                line.strip()
                for line in (target / "execution.log").read_text().splitlines()
            ]
            result = {"status": status}
            if folder.name == "comparison":
                rows = [
                    json.loads(line[4:]) for line in lines if line.startswith("ROW ")
                ]
                if status == 0:
                    assert len(rows) == 1
                result["rows"] = rows
            else:
                result["observations"] = [
                    line
                    for line in lines
                    if line.startswith(("DTO ", "First check ", "Second check "))
                ]
            results[f"{side}/{label}"] = result
    write_json(folder / "observations.json", results)


def history(out, trajectory):
    messages = read_json(trajectory)["messages"]
    printed = {}
    for i in [176, 222]:
        dto, _ = json.JSONDecoder().raw_decode(
            messages[i]["content"].split("DTO: ", 1)[1]
        )
        printed[i] = dto
    commands = {}
    for i, message in enumerate(messages):
        if message["role"] == "assistant":
            for call in message["tool_calls"] or []:
                command = json.loads(call["function"]["arguments"])["command"]
                if ".check()" in command:
                    commands[i] = [
                        line.strip()
                        for line in command.splitlines()
                        if "lazy(() =>" in line or ".check()" in line
                    ]
    write_json(
        out / "history.json",
        {
            "trajectory": str(trajectory),
            "printed_dtos": printed,
            "check_commands": commands,
        },
    )


if __name__ == "__main__":
    run = Path(sys.argv[1])
    out = Path(sys.argv[2])
    freeze(run / "eval_ds" / KEY, out)
    freeze_rejected(run, out / "rejected")
    corrected_imports(out)
    comparison_inputs(out)
    data, patches = verify(out)
    history(out, data["case"]["trajectory"])
    run_inputs(out / "corrected", ["probe"], data, patches)
    run_inputs(out / "rejected", ["control", "variant"], data, patches)
    for folder in ["corrected", "rejected"]:
        run_inputs(out / folder / "comparison", ["control", "variant"], data, patches)
