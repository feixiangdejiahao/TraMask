"""Mechanically transcribe an omitted argument and measure the selected capture.

Freeze only the two selected uses, their edit and the delivered test destination.
The two native snapshots are opened for evaluation after the probe is frozen.
"""

import argparse
from hashlib import sha256
from pathlib import Path

from eviweave.anchors import _parser
from eviweave.artifacts import read_json, write_json
from eviweave.path_trace import assess_delivery, instrument_rows, trace_requirements
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.relation_sufficiency_20261213.replay import execute
from research.v6_host_graft_20261206.case_inputs import (
    load_delivered_only_context,
    load_evaluation_context,
    slot_for,
)


def transcribe(uses, path):
    """Copy everything in the host test block up to its awaited member call."""

    def locate(anchor):
        source = uses[anchor["use"]]["text"].encode()
        tree = _parser(".ts").parse(source).root_node
        node = tree.named_descendant_for_byte_range(*anchor["span"])
        assert (
            node.type == "call_expression" and list(node.byte_range) == anchor["span"]
        )
        return source, tree, node

    raw, root, host = locate(path["at"])
    _, _, donor = locate(path["from_use"])
    edit = path["edit"]
    assert path["kind"] == "binding" and edit["after"] is None
    assert path["conditions"] == [["captured_write", edit["observer"]]]
    fn = host.child_by_field_name("function")
    assert fn.text == donor.child_by_field_name("function").text
    assert not donor.child_by_field_name("arguments").named_children
    (arg,) = host.child_by_field_name("arguments").named_children
    assert arg.text.decode() == edit["before"] and list(arg.byte_range) == edit["span"]
    assert host.parent.type == "await_expression"
    statement = host.parent.parent
    assert (
        statement.type == "expression_statement"
        and statement.parent.type == "statement_block"
    )
    init = raw[statement.parent.start_byte + 1 : statement.start_byte].decode()
    owner = fn.child_by_field_name("object").text.decode()
    method = fn.child_by_field_name("property").text.decode()
    imports = "\n".join(
        n.text.decode() for n in root.named_children if n.type == "import_statement"
    )
    # A zero-length spread preserves argument absence, unlike passing undefined.
    body = f"""async function observe(changed, point) {{{init}const args = changed ? [] : [{edit["before"]}];
    point("input", {owner}, args);
    await point.run("operation", {owner}, () => point.invoke({owner}, "{method}", ...args));
    return point.run("read", {owner}, () => {edit["observer"]});
}}"""
    return {"imports": imports, "body": body}


def freeze(case, rank, out):
    out.mkdir()
    row = read_json(case / "choices.json")[rank - 1]
    assert row["rank"] == rank and 1 <= rank <= 10
    uses = {
        p["label"]: {"path": p["path"], "text": p["text"]}
        for p in read_json(case / "uses.json")
        if p["label"] in {row["host"], row["donor"]}
    }
    spec = transcribe(uses, row["path"])
    requirements = trace_requirements(row["path"])
    slot = load_delivered_only_context([case.name])[case.name]["__delivered_slot__"]
    target = slot["files"][0]["destination"]
    assert Path(target).parent == Path(uses[row["host"]]["path"]).parent
    write_json(
        out / "inputs.json",
        {"choice": row, "uses": uses, "requirements": requirements, "author": spec},
    )
    probe = wrap_stage3_atomic_test(
        instrument_rows(spec, target, requirements),
        slot_dest=target,
        slot_cmd=slot["command"],
        check_submission=True,
    )
    assert probe["ok"], probe
    (out / "probe.ts").write_text(probe["code"])


def evaluate(sid, out):
    code = (out / "probe.ts").read_text()
    requirements = read_json(out / "inputs.json")["requirements"]
    history, _ = load_evaluation_context()
    slots = {
        "D": slot_for(sid, "delivered", history),
        "R": slot_for(sid, "reference", history),
    }
    runs = {}
    for label in ("D0", "D", "R0", "R"):
        obs, stats, rows = execute(out, label, slots[label[0]], code)
        log = Path(obs["output"]).read_text() if obs["output"] else ""
        trace = assess_delivery(log, obs["status"], obs["event"], requirements)
        write_json(out / label / "trace.json", trace)
        write_json(out / label / "execution.json", {"observation": obs, "stats": stats})
        runs[label] = {
            "native_ok": obs["native_ok"],
            "reached": trace["reached"],
            "issues": trace["issues"],
            "rows": rows,
        }
        print(label, runs[label], flush=True)
    stable = {
        side: runs[side] == runs[side + "0"]
        and runs[side]["reached"]
        and runs[side]["native_ok"]
        for side in slots
    }
    write_json(
        out / "summary.json",
        {
            "sha256": sha256(code.encode()).hexdigest(),
            "checkpoints": {k: s["checkpoint"] for k, s in slots.items()},
            "runs": runs,
            "stable": stable,
            "observation_only": True,
        },
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("case", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--rank", type=int, default=1)
    args = cli.parse_args()
    freeze(args.case, args.rank, args.out)
    evaluate(args.case.name, args.out)
