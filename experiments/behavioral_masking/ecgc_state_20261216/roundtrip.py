"""Offline witness for a manually chosen two-operation round-trip contrast.

The selection is rerun without assessment inputs. Host and donor labels are
post-selection review coordinates. The TS harness below is hand-authored,
including how to log the call operands and observe the result, not produced
by the search algorithm or a model.
"""

import argparse
import json
from pathlib import Path

from eviweave.anchors import _parser
from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from eviweave.combination_guidance import writer_input
from eviweave.path_selection import select
from eviweave.path_trace import assess_delivery, instrument_rows, trace_requirements
from eviweave.probe import detect_slot_runner, wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_format_20261215.execute import run
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def transcribe(choice, materials):
    """Bind the clicked host's existing declarations and one inserted action."""
    path = choice["path"]
    maker, write, op, tail = path["window"]
    host = materials[choice["host"]]["text"].encode()
    donor = materials[choice["donor"]]["text"].encode()
    parsed = _parser(".ts").parse(host).root_node
    start = parsed.named_descendant_for_byte_range(*maker["span"])
    write_text = host[slice(*write["span"])].decode()
    added = path["edit"]["after"]
    target, arg = host[slice(*op["span"])].decode().split("(")
    owner, method = target.split(".")
    assert arg.endswith(")")
    retained = write_text.removeprefix(f"{owner}.{write['api']}(").removesuffix(")")
    source = path["from_use"]
    key = donor[slice(*source["span"])].decode().split("(")[1].removesuffix(")")
    assert added == f"{owner}.{write['api']}({key})"
    prefix = host[start.parent.parent.start_byte : write["span"][0]].decode()
    tail_node = parsed.named_descendant_for_byte_range(*tail["span"])
    after_write = host[write["span"][1] : tail_node.parent.parent.start_byte].decode()
    post = (
        host[tail["span"][0] : op["span"][0]].decode()
        + "wire"
        + host[op["span"][1] : tail["span"][1]].decode()
    )
    assert post.strip().split("(")[0] == f"{owner}.{tail['api']}"
    assert post[post.index("(") + 1 : post.rindex(")")].strip() == "wire"
    post = f'point.consume({owner}, "{tail["api"]}", wire)'
    body = f"""async function observe(changed, point) {{
      {prefix}
      const sent: string[] = []
      function applyKey(k: string) {{
          {owner}.{write["api"]}(k)
          sent.push(k)
      }}
      applyKey({retained})
      {after_write}
      if (changed) applyKey({key})
      point("input", {owner}, sent)
      const wire = point.run("operation", {owner}, () => point.invoke({owner}, "{method}", {arg[:-1]}))
      return point.run("read", {owner}, () => {{
        {post}
        return {{initial: wire,fields: point.fields()}}
      }})
    }}"""
    imports = [
        n.text.decode()
        for n in parsed.named_children
        if n.type == "import_statement"
        and n.child_by_field_name("source").text.startswith((b"'.", b'".'))
    ]
    return {"body": body, "imports": "\n".join(imports)}


def evaluate(sid, host, donor, out):
    args, manifest, obs = inputs(sid, False)
    issues = []
    rows = select(
        *args, issues=issues, observed=obs, callback_check=CallbackCheck(manifest)
    )
    out.mkdir()
    write_json(out / "choices.json", rows)
    write_json(out / "issues.json", issues)
    (choice,) = [
        r
        for r in rows
        if r["host"] == host and r["donor"] == donor and r["path"]["kind"] == "state"
    ]
    slot = load_delivered_only_context([sid])[sid]["__delivered_slot__"]
    dest, command = slot["files"][0]["destination"], slot["command"]
    uses = args[0]["uses"]
    system, text = writer_input(
        uses, choice, dest, detect_slot_runner(dest, command), witness=True
    )
    write_json(out / "writer.json", {"system": system, "text": text})
    requirements = trace_requirements(choice["path"])
    write_json(out / "requirements.json", requirements)
    spec = transcribe(choice, {u["label"]: u for u in uses})
    write_json(out / "author.json", spec)
    wrapped = wrap_stage3_atomic_test(
        instrument_rows(spec, dest, requirements),
        slot_dest=dest,
        slot_cmd=command,
        check_submission=True,
    )
    assert wrapped["ok"], wrapped
    rank = choice["rank"]
    write_json(
        out / "frozen.json",
        [
            {
                "case": sid,
                "rank": rank,
                "repeat": 1,
                "arm": "manual",
                "code": wrapped["code"],
            }
        ],
    )
    run(out, out / "native", 2)
    folder = out / "native" / sid / f"P{rank}" / "1/manual"
    results = read_json(folder / "observation.json")
    overview = {}
    for side, r in results.items():
        trace = assess_delivery(
            Path(r["output"]).read_text(),
            r["status"],
            r["event"],
            requirements,
        )
        write_json(folder / side / "trace.json", trace)
        overview[side] = {
            "ok": r["native_ok"],
            "reached": trace["reached"],
            "issues": trace["issues"],
            "event": r["event"],
        }
    # The primary observation is the literal wire format before rehydration.
    payloads = {
        side: {
            row["input"]: row["value"]["initial"]
            for row in run["event"]["value"]["rows"]
        }
        for side, run in overview.items()
    }
    fields = {
        side: {label: list(json.loads(wire)["json"]) for label, wire in values.items()}
        for side, values in payloads.items()
    }
    write_json(
        out / "summary.json",
        {
            "case": sid,
            "host": host,
            "donor": donor,
            "rank": rank,
            "repeated_delivery_equal": overview["D0"]["event"]
            == overview["D"]["event"],
            "wire_equal": {
                label: wire == payloads["R"][label]
                for label, wire in payloads["D"].items()
            },
            "wire_fields": fields,
            "runs": overview,
        },
    )
    print([(s, r["ok"], r["reached"], r["issues"]) for s, r in overview.items()])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sid")
    parser.add_argument("host")
    parser.add_argument("donor")
    parser.add_argument("out", type=Path)
    a = parser.parse_args()
    evaluate(a.sid, a.host, a.donor, a.out)
