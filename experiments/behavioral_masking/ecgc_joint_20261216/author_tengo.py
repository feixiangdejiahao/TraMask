"""Translate the first frozen Tengo binding literally. No verdicts or test labels."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import ROOT, TASKS, read

KEY = "77b02e06b9349168"
PANEL = ROOT / "20261216_ecgc_joint_query_r03" / KEY
REQUEST = ROOT / "20261216_ecgc_joint_bind_r01" / KEY

PROBE = """package tengo_test

import (
    "encoding/json"
    "fmt"
    "strings"
    "testing"

    "github.com/d5/tengo/v2"
    "github.com/d5/tengo/v2/parser"
)

func TestEWJointMap(t *testing.T) {
    for _, input := range []string{CONTROL, VARIANT} {
        // First pass of expectRun. Save the operand before any parsing or execution.
        operand := strings.Split(strings.Split(input, " := ")[1], ";")[0]
        row := map[string]string{"input":input, "operand":operand}
        opts := Opts()
        opts.symbols[testOut] = &tengo.Int{}
        file := parser.NewFileSet().AddFile("test", -1, len(input))
        program, err := parser.NewParser(file, []byte(input), nil).ParseFile()
        if err != nil {
            row["phase"], row["error"] = "parse", err.Error()
        } else {
            res, _, err := traceCompileRun(program, opts.symbols, opts.modules, opts.maxAllocs)
            if err != nil {
                row["phase"], row["error"] = "compile_or_run", err.Error()
            } else {
                out := res[testOut]
                row["phase"], row["type"], row["value"] = "observed", fmt.Sprintf("%T", out), fmt.Sprint(out)
            }
        }
        line, _ := json.Marshal(row)
        fmt.Printf("NATIVE %s\\n", line)
    }
}
"""


def freeze(folder):
    selection = read_json(REQUEST / "parsed.json")["selected"][0]
    assert (selection["target"], selection["source"]) == ("U7.3", "D11.3")
    sources = {
        u["label"]: u
        for u in read_json(PANEL / "uses.json")
        if u["label"] in ("U7", "D11")
    }
    request = read_json(REQUEST / "request.json")["messages"][1]["content"]
    assert selection["control"] in sources["U7"]["text"]
    assert "U7.3 expectRun" in request and "D11.3 " in request
    write_json(
        folder / "inputs.json",
        {
            "selection": selection,
            "sources": sources,
            "public_request": request.split("POSSIBLE JOINS")[0].strip(),
            "request_path": str(REQUEST / "request.json"),
            "uses_path": str(PANEL / "uses.json"),
        },
    )
    body = PROBE
    for label in ("control", "variant"):
        code = selection[label]
        assert code.startswith("`") and code.endswith("`")
        body = body.replace(label.upper(), code)
    (folder / "probe.go").write_text(body)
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
        f"{folder.resolve()}/probe.go:/tmp/probe.go:ro",
        data["image"],
        "-ec",
        (
            'test "$(git rev-parse HEAD)" = "$1"\n'
            "git apply /tmp/variant.patch\n"
            "cp /tmp/probe.go ew_joint_test.go\n"
            "GOPROXY=off go test -count=1 -run '^TestEWJointMap$' -v ."
        ),
        "joint",
        data["state"]["base"],
    ]
    write_json(out / "command.json", cmd)
    with (out / "execution.log").open("x") as log:
        try:
            status = subprocess.run(
                cmd, stdout=log, stderr=subprocess.STDOUT, timeout=120, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    rows = [
        json.loads(line.removeprefix("NATIVE "))
        for line in (out / "execution.log").read_text().splitlines()
        if line.startswith("NATIVE ")
    ]
    if status == 0:
        assert len(rows) == 2
    return {
        "patch_sha256": sha256(patch.read_bytes()).hexdigest(),
        "returncode": status,
        "rows": rows,
    }


def main(folder):
    folder.mkdir()
    digest = freeze(folder)
    case = deliveries()[KEY]
    data = read(
        ROOT
        / "20261215_ecgc_all_inputs_r01"
        / case["model"]
        / (case["trial"] + ".json.gz")
    )
    patch = Path(case["patch"])
    assert patch.read_bytes() == Path(data["case"]["patch"]).read_bytes()
    results = {
        "key": KEY,
        "base": data["state"]["base"],
        "image": data["image"],
        "probe_sha256": digest,
    }
    for side, source in (
        ("D", patch),
        ("R", TASKS / case["task"] / "solution/solution.patch"),
    ):
        results[side] = execute(folder, data, source, side)
        print(side, results[side], flush=True)
    write_json(folder / "observations.json", results)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
