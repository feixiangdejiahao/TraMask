"""Project the 13 earlier pairs by source IDs only. No authored instructions enter."""

import re
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.pair_guidance import COMPLETE, pair_material
from eviweave.probe import detect_slot_runner
from eviweave.relation_probe import OBSERVE, instruction, prompt
from eviweave.script_observations import script_observations
from experiments.behavioral_masking.construct_format_20261215.generate import (
    DOC,
    RUNNER,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data
from experiments.behavioral_masking.ecgc_intervention_20261215.handoff import (
    FLOW,
    OLD,
    read,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def render(item, row):
    body = item["author"]
    if row:
        text = re.sub(
            r"\b(?:U1|X1)\b",
            lambda m: {"U1": "A", "X1": "B"}[m.group()],
            instruction(row),
        )
        body += "\n\nSTATIC MATCH\n" + text
    elif item["context"]:
        body += "\n\nEXECUTION CONTEXT\n" + item["context"]
    return redact(body)


def project(job):
    sid, pair, slot = job
    pool, _, _, _, manifest, obs = data(FLOW, sid)
    old = read(OLD / sid / "pool.pkl.gz")
    p = pool["material"]
    pos = {x["id"]: i for i, x in enumerate(p)}
    a, b = [pos[old["material"][i]["id"]] for i in pair]
    ws = {
        "indices": [a],
        "neighbors": [b],
        "uses": [dict(p[a], label="U1"), dict(p[b], label="X1")],
    }
    sources = interface_sources(p, BlobStore(manifest.parent / "blobs"))
    packet = {}

    def freeze(index, bindings, offers):
        runs = script_observations(manifest, obs, p, indices=[a, b])
        packet.update(pair_material(pool["issue"], index, runs, offers))
        return {"selected": [{"choose": "G1"}] if offers else []}

    issues = []
    choices = select(
        ws,
        p,
        pool["sites"],
        pool["prior"],
        pool["issue"],
        sources,
        None,
        issues=issues,
        observed=obs,
        review=freeze,
    )
    assert not issues and (
        choices[0]["candidate"] == "G1" if choices else packet["offer"] is None
    )
    dest = slot["files"][0]["destination"]
    base = (
        "PUBLIC REQUEST\n"
        + old["issue"]
        + "\n\n"
        + prompt(
            [p[a], p[b]], {}, dest, detect_slot_runner(dest, slot["command"]), None
        )
    )
    if sid in RUNNER:
        base += "\n\nRUNNER NOTE\n" + RUNNER[sid]
    packet["text"] = redact(packet["text"])
    packet["author"] = redact(base)
    packet["pure"] = render(packet, packet["offer"])
    return sid, packet


def main(out):
    materials = {sid: v[:2] for sid, v in read_json(DOC / "cards.json").items()}
    ctx = load_delivered_only_context(list(materials))
    out.mkdir()
    jobs = [(s, m, ctx[s]["__delivered_slot__"]) for s, m in materials.items()]
    with ProcessPoolExecutor(5) as workers:
        cases = dict(workers.map(project, jobs))
    for sid, r in cases.items():
        print(
            sid,
            len(r["calls"]),
            len(r["text"]),
            r["offer"]["path"]["slot"] if r["offer"] else "-",
        )
    write_json(
        out / "inputs.json", {"writer": OBSERVE, "system": COMPLETE, "cases": cases}
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
