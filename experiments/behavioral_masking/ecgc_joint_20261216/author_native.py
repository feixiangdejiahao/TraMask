"""Two hand-authored #1 diagnostics. Evaluation only, never input to the algorithm."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    ROOT,
    TASKS,
    TRIALS,
    read,
)

PANEL = ROOT / "20261216_ecgc_joint_query_r02"

WORLD = """import { it } from 'vitest';
import { createAdded, createAspect, createWorld, trait } from '../src';
const Position = trait({ x: 0 });
const Velocity = trait({ vx: 0 });
const world = createWorld();

for (const input of ['original', 'transferred']) {
  it(input, () => {
    const steps: string[] = [];
    let phase = 'setup';
    try {
      world.reset();
      const aspect = createAspect(Position, Velocity);
      phase = 'operation';
      const install = () => {
        const e = world.spawn(Position, Velocity);
        steps.push('spawn');
        return e;
      };
      const subscribe = () => {
        const Added = createAdded();
        steps.push('createAdded');
        return Added;
      };
      const [e, Added] = input === 'original'
        ? [install(), subscribe()] as const
        : ((added) => [install(), added] as const)(subscribe());
      phase = 'read';
      const res = world.query(Added(aspect));
      const value = { entity: e, identities: Array.from(res), included: res.includes(e) };
      console.log('NATIVE ' + JSON.stringify({input, steps, phase:'observed', value}));
    } catch (error) {
      console.log('NATIVE ' + JSON.stringify({input, steps, phase, error:String(error)}));
    }
  });
}
"""

PARSE = """import { test } from 'vitest';
import * as v from './index.ts';
for (const input of ['original', 'transferred']) {
  test(input, () => {
    let phase = 'setup';
    const data = input === 'original' ? { value: 1, children: [] }
      : { value: 1, children: [{ value: 2, children: [] }, { value: 3, children: [{ value: 4, children: [] }] }] };
    const operand = JSON.parse(JSON.stringify(data));
    try {
      const P = v.recursive(v.pipe(
        v.object({ value: v.number(), children: v.array(v.Recur) }),
        v.transform((o) => ({ ...o, count: o.children.length }))
      ));
      phase = 'operation';
      const value = v.parse(P, data);
      console.log('NATIVE ' + JSON.stringify({input, operand, phase:'observed', value}));
    } catch (error) {
      console.log('NATIVE ' + JSON.stringify({input, operand, phase, error:String(error)}));
    }
  });
}
"""


def execute(folder, data, patch, workdir, testdir, side):
    target = folder / side
    target.mkdir()
    dest = f"{testdir}/ew-joint.test.ts"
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
        f"{folder.resolve()}/probe.ts:/tmp/probe.ts:ro",
        data["image"],
        "-ec",
        (
            'test "$(git rev-parse HEAD)" = "$1"\n'
            "git apply /tmp/variant.patch\n"
            'cd "$2"\n'
            'cp /tmp/probe.ts "$3"\n'
            'NO_COLOR=1 node_modules/.bin/vitest run "$3"'
        ),
        "joint",
        data["state"]["base"],
        workdir,
        dest,
    ]
    write_json(target / "command.json", cmd)
    with (target / "execution.log").open("x") as log:
        try:
            status = subprocess.run(
                cmd, stdout=log, stderr=subprocess.STDOUT, timeout=100, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    rows = [
        json.loads(line.strip().removeprefix("NATIVE "))
        for line in (target / "execution.log").read_text().splitlines()
        if line.strip().startswith("NATIVE ")
    ]
    if status == 0:
        assert [row["input"] for row in rows] == ["original", "transferred"]
    return {
        "patch_sha256": sha256(patch.read_bytes()).hexdigest(),
        "returncode": status,
        "rows": rows,
    }


def main(out):
    out.mkdir()
    cases = deliveries()
    results = {}
    for key, body, workdir, testdir in [
        ("673160b608f73618", WORLD, "packages/core", "tests"),
        ("7d23475a7d29609c", PARSE, "library", "src"),
    ]:
        folder = out / key
        folder.mkdir()
        chosen = read_json(PANEL / key / "choices.json")[0]
        assert chosen["rank"] == 1
        labels = [chosen["host"], chosen["donor"]]
        uses = [p for p in read_json(PANEL / key / "uses.json") if p["label"] in labels]
        assert len(uses) == 2
        write_json(folder / "inputs.json", {"choice": chosen, "sources": uses})
        (folder / "probe.ts").write_text(body)
        case = cases[key]
        data = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
        delivered = Path(case["patch"])
        assert delivered.read_bytes() == Path(data["case"]["patch"]).read_bytes()
        results[key] = {
            "base": data["state"]["base"],
            "image": data["image"],
            "probe_sha256": sha256(body.encode()).hexdigest(),
        }
        for side, patch in (
            ("D", delivered),
            ("R", TASKS / case["task"] / "solution/solution.patch"),
        ):
            info = execute(folder, data, patch, workdir, testdir, side)
            print(key, side, info, flush=True)
            results[key][side] = info
    write_json(out / "observations.json", results)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
