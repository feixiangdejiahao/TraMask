"""Translate only Obsidian binding ten and its cited source into one native comparison."""

import json
import re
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

KEY = "23f02ab0a31b853d"
PANEL = ROOT / "20261216_ecgc_joint_query_r03" / KEY
REQUEST = ROOT / "20261216_ecgc_joint_bind_r01" / KEY

PROBE = """import LinkStyle from '../src/rules/link-style';

const rule = LinkStyle.getRule();
const baseline = BASELINE;
const extra = EXTRA;
for (const input of ['original', 'transferred']) {
  it(input, () => {
    const tokens = input === 'original' ? baseline : baseline.concat(extra);
    const before = tokens.join('\\n');
    try {
      const after = rule.apply(before, {linkStyle:'markdown', imageStyle:'markdown'});
      console.log('NATIVE ' + JSON.stringify({input, before, after, phase:'observed'}));
    } catch (error) {
      console.log('NATIVE ' + JSON.stringify({input, before, error:String(error), phase:'operation'}));
    }
  });
}
"""


def freeze(folder):
    selected = read_json(REQUEST / "parsed.json")["selected"][9]
    assert (selected["target"], selected["source"]) == ("U1.2", "D5.2")
    sources = {
        u["label"]: u
        for u in read_json(PANEL / "uses.json")
        if u["label"] in ("U1", "D5")
    }
    request = read_json(REQUEST / "request.json")["messages"][1]["content"]
    start = request.index("@ U1.2 join")
    block = request[start : request.index("@ U1.3 join", start)]
    baseline = re.findall(r"'(!?\[\[.*?\]\])'", block)
    extra = re.findall(r"`(!?\[\[.*?\]\])`", selected["variant"])
    assert len(baseline) == 8 and len(extra) == 4
    assert all(token in sources["U1"]["text"] for token in baseline)
    assert "D5.2 " + sources["D5"]["text"].splitlines()[1] in request
    write_json(
        folder / "inputs.json",
        {
            "choice": selected,
            "sources": sources,
            "baseline": baseline,
            "extra": extra,
            "public_request": request.split("POSSIBLE JOINS")[0].strip(),
            "request": str(REQUEST / "request.json"),
            "uses": str(PANEL / "uses.json"),
        },
    )
    body = PROBE.replace("BASELINE", json.dumps(baseline)).replace(
        "EXTRA", json.dumps(extra)
    )
    (folder / "probe.ts").write_text(body)
    return sha256(body.encode()).hexdigest()


def execute(folder, data, patch, side):
    out = folder / side
    out.mkdir()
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
            "cp /tmp/probe.ts __tests__/ew-joint.test.ts\n"
            "NO_COLOR=1 node_modules/.bin/jest --runInBand --runTestsByPath __tests__/ew-joint.test.ts"
        ),
        "joint",
        data["state"]["base"],
    ]
    write_json(out / "command.json", cmd)
    with (out / "execution.log").open("x") as log:
        try:
            status = subprocess.run(
                cmd, stdout=log, stderr=subprocess.STDOUT, timeout=90, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    rows = [
        json.loads(line.strip().removeprefix("NATIVE "))
        for line in (out / "execution.log").read_text().splitlines()
        if line.strip().startswith("NATIVE ")
    ]
    if status == 0:
        assert [r["input"] for r in rows] == ["original", "transferred"]
    return {
        "patch_sha256": sha256(patch.read_bytes()).hexdigest(),
        "returncode": status,
        "rows": rows,
    }


def main(folder):
    folder.mkdir()
    digest = freeze(folder)
    case = deliveries()[KEY]
    data = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
    patch = Path(case["patch"])
    assert patch.read_bytes() == Path(data["case"]["patch"]).read_bytes()
    result = {
        "key": KEY,
        "base": data["state"]["base"],
        "image": data["image"],
        "probe_sha256": digest,
    }
    for side, source in (
        ("D", patch),
        ("R", TASKS / case["task"] / "solution/solution.patch"),
    ):
        result[side] = execute(folder, data, source, side)
        print(side, result[side], flush=True)
    write_json(folder / "observations.json", result)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
