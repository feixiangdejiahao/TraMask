"""A hand-authored Kea case study. Never used to generate or rank guidance."""

import argparse
import json
import subprocess
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import write_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    ROOT,
    TASKS,
    TRIALS,
    read,
)
from experiments.behavioral_masking.ecgc_paths_20261216.domain import inputs

FIXTURE = """import { kea, resetContext } from '../../src'
for (const start of [false,true]) {
  for (const move of [false,true]) {
    test('initial '+start+' change after creation '+move, () => {
      resetContext({atomicSelectors:start})
      if (!move) resetContext({atomicSelectors:!start})
      HOST
      if (move) resetContext({atomicSelectors:!start})
      logic.mount()
      const type = typeof logic.selectorHealth
      console.log('ORDER ' + JSON.stringify({start,move,final:!start,type}))
      logic.unmount()
    })
  }
}
"""


def run(key, folder, out):
    d = deliveries()[key]
    data = read(folder / d["model"] / (d["trial"] + ".json.gz"))
    patch = Path(d["patch"]).resolve()
    assert patch.read_bytes() == Path(data["case"]["patch"]).read_bytes()
    return execute(out / key, patch, data, d["trial"])


def execute(target, patch, data, label):
    target.mkdir()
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
        f"{patch}:/tmp/submission.patch:ro",
        "-v",
        f"{target.parent.resolve()}/order.js:/tmp/order.js:ro",
        data["image"],
        "-ec",
        (
            'test "$(git rev-parse HEAD)" = "$1" && git apply /tmp/submission.patch || exit 1\n'
            "cp /tmp/order.js test/jest/diagnose-order.js\n"
            "BABEL_ENV=test node_modules/.bin/jest --runInBand --runTestsByPath test/jest/diagnose-order.js"
        ),
        "order",
        data["state"]["base"],
    ]
    with (target / "execution.log").open("w") as log:
        result = subprocess.run(
            cmd, stdout=log, stderr=subprocess.STDOUT, timeout=120, check=False
        )
    rows = [
        json.loads(s.strip().removeprefix("ORDER "))
        for s in (target / "execution.log").read_text().splitlines()
        if s.strip().startswith("ORDER ")
    ]
    if result.returncode == 0:
        assert {(r["start"], r["move"]) for r in rows} == {
            (a, b) for a in (False, True) for b in (False, True)
        }
    return {
        "trial": label,
        "base": data["state"]["base"],
        "image": data["image"],
        "sha256": sha256(patch.read_bytes()).hexdigest(),
        "returncode": result.returncode,
        "rows": rows,
    }


def main(out, secondary):
    out.mkdir()
    key = "915de77db735970e"
    ws = inputs(key, True)[0][0]
    host = next(u["text"] for u in ws["uses"] if u["label"] == "U1")
    body = host[host.index("const logic = kea(") : host.index("logic.mount()")]
    fixture = FIXTURE.replace("HOST", body)
    if secondary:
        fixture = fixture.replace(
            "final:!start,type",
            "final:!start,type,built:typeof logic.build().selectorHealth",
        )
    (out / "order.js").write_text(fixture)
    results = {
        key: run(key, TRIALS, out),
        "f764026f684ae158": run(
            "f764026f684ae158", ROOT / "20261215_ecgc_all_inputs_r01", out
        ),
    }
    case = deliveries()[key]
    data = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
    results["reference"] = execute(
        out / "reference",
        (TASKS / case["task"] / "solution/solution.patch").resolve(),
        data,
        "reference",
    )
    write_json(out / "observations.json", results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--secondary", action="store_true")
    args = parser.parse_args()
    main(args.out, args.secondary)
