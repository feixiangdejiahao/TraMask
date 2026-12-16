"""Replay the frozen Textual proposals. Inputs and reads are copied from the binding."""

import ast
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

KEY = "16ea80e29552b284"
PANEL = ROOT / "20261216_ecgc_contrast_textual_bound_r01" / KEY
SEMANTIC = ROOT / "20261216_ecgc_contrast_textual_04" / KEY

PROBE = """
for label, s in zip(("original", "transferred"), cases):
    event = parse_one(XTermParser(), s)
    row = dict(sequence=s, label=label, values={field: getattr(event, field) for field in fields})
    print("NATIVE " + json.dumps(row, ensure_ascii=True))
"""


def first_proposal():
    # Match the occurrence and its read in the request as submitted. The
    # order of later R lists is irrelevant to this historical evaluation.
    from eviweave.behavior_paths import Uses
    from eviweave.open_paths import _card
    from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs

    panel = ROOT / "20261216_ecgc_contrast_audit_pilot_r01" / KEY
    wave = ROOT / "20261216_ecgc_contrast_audit_textual_r01" / KEY
    q = read_json(panel / "question.json")
    messages = read_json(wave / "request.json")["messages"]
    assert [m["content"] for m in messages] == [q["system"], q["text"]]
    selected = read_json(wave / "parsed.json")["selected"][0]
    args, _, observed = inputs(KEY, True)
    index = Uses(*args[:5], observed)
    anchors = {}
    for k in (selected["target"], selected["source"]):
        label = k.split(".")[0]
        assert k in q["text"]
        anchors[k] = _card(index, label)[1][k]
    at = anchors[selected["target"]].at
    (line,) = [
        s for s in q["text"].splitlines() if s.startswith(selected["route"] + " ")
    ]
    paths = [
        p
        for p in index.routes_by_label[at[0]]
        if p.calls == (at,)
        and line.split(" |")[0]
        == f"{selected['route']} {selected['target']} read {index.text(at[0], p.read)}"
    ]
    (path,) = paths
    # Historical requests predate machine-readable deltas. This audit only
    # projects the recorded source positions, never reranks a live proposal.
    info = {"occurrences": {k:selected[k] for k in ("target","source")}, "route": {"id": selected["route"], "calls": path.calls, "slots": path.slots,
                      "kinds": path.kinds, "read": path.read},
            "citations": {k: anchors[selected[k]].span for k in ("target","source")}}
    return (
        panel,
        selected,
        dict(
            selected,
            **info,
            rank=1,
            host=at[0],
            donor=anchors[selected["source"]].at[0],
        ),
    )


def prepare(folder, guided):
    if guided:
        panel, selected, row = first_proposal()
    else:
        panel = PANEL
        row = read_json(PANEL / "choices.json")[1]
        selected = read_json(SEMANTIC / "parsed.json")["selected"][1]
        assert row["rank"] == 2
    assert all(
        row[key] == selected[key] for key in ("keep", "control", "variant", "read")
    )
    assert row["occurrences"] == {key: selected[key] for key in ("source", "target")}
    uses = {
        u["label"]: u["text"]
        for u in read_json(panel / "uses.json")
        if u["label"] in (row["host"], row["donor"])
    }
    fragments = {
        k: uses[row[role]].encode()[slice(*row["citations"][k])].decode()
        for k, role in (("target", "host"), ("source", "donor"))
    }
    folder.mkdir()
    cases = [
        re.search(r"\\x1b\[[0-9;]+u", row[name])[0].replace("\\x1b", "\x1b")
        for name in ("control", "variant")
    ]
    fields = re.findall(r"event\.(\w+)", row["read"])
    source = uses[row["host"]]
    if guided:
        function = ast.parse(source).body[-1]
        rows = ast.literal_eval(function.decorator_list[0].args[1])
        assert cases[0] in [key for key, _ in rows]
        assert cases[1] not in [key for key, _ in rows]
        assert fragments["target"] == "parse_one(parser, sequence)"
        helper = source[: source.index("@pytest.mark.parametrize")]
    else:
        assert (
            ast.literal_eval(ast.parse(fragments["target"]).body[0].value.args[1])
            == cases[0]
        )
        helper = source[: source.index("def test_")]
    code = (
        "import json\n" + helper + f"cases = {cases!r}\nfields = {fields!r}\n" + PROBE
    )
    (folder / "probe.py").write_text(code)
    write_json(
        folder / "inputs.json",
        {
            "proposal": selected,
            "binding": row,
            "source_calls": fragments,
            "cases": cases,
            "fields": fields,
        },
    )
    return sha256(code.encode()).hexdigest()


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
        f"{folder.resolve()}/probe.py:/tmp/probe.py:ro",
        data["image"],
        "-ec",
        (
            'test "$(git rev-parse HEAD)" = "$1"\n'
            "git apply /tmp/variant.patch\n"
            "PYTHONPATH=/app/src python /tmp/probe.py"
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
        json.loads(line.removeprefix("NATIVE "))
        for line in (out / "execution.log").read_text().splitlines()
        if line.startswith("NATIVE ")
    ]
    pair = [r for r in rows if r["label"] != "existing"]
    if status == 0:
        assert [r["label"] for r in pair] == ["original", "transferred"]
    return {
        "patch_sha256": sha256(patch.read_bytes()).hexdigest(),
        "returncode": status,
        "rows": pair,
        "all_samples": rows,
    }


def main(folder, guided):
    digest = prepare(folder, guided)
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
        print(side, result[side]["returncode"], result[side]["rows"], flush=True)
    write_json(folder / "observations.json", result)


if __name__ == "__main__":
    main(Path(sys.argv[1]), "--guided" in sys.argv)
