"""Freeze the first bound Tengo proposal, then run its unmodified dbg client."""

import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import ROOT, TASKS, read
from experiments.behavioral_masking.ecgc_joint_20261216.author_tengo import KEY

PANEL = ROOT / "20261216_ecgc_contrast_pilot_r01" / KEY
BOUND = ROOT / "20261216_ecgc_contrast_bound_tengo_r01" / KEY
REPLY = ROOT / "20261216_ecgc_contrast_pilot_semantic_r01" / KEY


def freeze(out):
    out.mkdir()
    item = read_json(BOUND / "choices.json")[0]
    proposal = read_json(REPLY / "parsed.json")["selected"][0]
    assert item["rank"] == 1 and item["path"]["slot"] == "arg0"
    assert all(item[k] == proposal[k] for k in ("keep", "control", "variant", "read"))
    assert item["occurrences"] == {k: proposal[k] for k in item["citations"]}
    uses = {u["label"]: u for u in read_json(PANEL / "uses.json")}
    citations = {
        role: uses[proposal[role].split(".")[0]]["text"].encode()[slice(*span)].decode()
        for role, span in item["citations"].items()
    }
    host = uses[item["host"]]["text"]
    start, end = item["citations"]["target"]
    left, right = item["path"]["edit"]["span"]
    assert start < left < right < end
    raw = host.encode()
    programs = {}
    for row in ("control", "variant"):
        _, programs[row], _ = proposal[row].split("`")
    assert raw[left:right].decode() == "`" + programs["control"] + "`"
    # Keep dbg and its error exits byte for byte. Each call makes its own VM.
    variant = (
        raw[start:left].decode()
        + "`"
        + programs["variant"]
        + "`"
        + raw[right:end].decode()
    )
    probe = raw[:end].decode() + "\n\t" + variant + "\n}\n"
    (out / "probe.go").write_text(probe)
    write_json(
        out / "inputs.json",
        {
            "choice": item,
            "citations": citations,
            "host": host,
            "programs": programs,
            "probe_sha256": sha256(probe.encode()).hexdigest(),
        },
    )


def run(out, data, patch, side):
    folder = out / side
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
        f"{out.resolve()}/probe.go:/tmp/probe.go:ro",
        data["image"],
        "-ec",
        (
            'test "$(git rev-parse HEAD)" = "$1"\n'
            "git apply /tmp/variant.patch\n"
            "GOPROXY=off go run /tmp/probe.go"
        ),
        "contrast",
        data["state"]["base"],
    ]
    write_json(folder / "command.json", cmd)
    log = folder / "execution.log"
    with log.open("x") as stream:
        try:
            status = subprocess.run(
                cmd, stdout=stream, stderr=subprocess.STDOUT, timeout=120, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    print(side, status, log.read_text(), flush=True)
    return {
        "patch_sha256": sha256(patch.read_bytes()).hexdigest(),
        "returncode": status,
        "output": log.read_text(),
    }


def evaluate(out):
    case = deliveries()[KEY]
    data = read(
        ROOT
        / "20261215_ecgc_all_inputs_r01"
        / case["model"]
        / (case["trial"] + ".json.gz")
    )
    sides = {
        "D": Path(case["patch"]),
        "R": TASKS / case["task"] / "solution/solution.patch",
    }
    runs = {s: run(out, data, sides[s[0]], s) for s in ("D0", "D", "R0", "R")}
    write_json(
        out / "observations.json",
        {
            "key": KEY,
            "base": data["state"]["base"],
            "image": data["image"],
            "runs": runs,
            "repeat_equal": {s: runs[s] == runs[s + "0"] for s in sides},
            "observation_only": True,
        },
    )


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    freeze(folder)
    evaluate(folder)
