"""Run structural recurrence inference on observed literal argument pairs."""

import gzip
import pickle
import posixpath
import sys
from collections import defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.callable_result_edits import _args
from eviweave.directed_index import _grammar
from eviweave.js_public_identity import SUFFIXES
from eviweave.observation_gaps import HOSTS
from eviweave.recursive_schema_witness import Nonliteral, literal
from eviweave.structural_recurrence import infer, transplant
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.ecgc_order_20261216.perturb import (
    FLOW,
    PREFIX,
    ROOT,
    index_pair,
)


def argument(index, at):
    label = at[0]
    call = index.roots[label].named_descendant_for_byte_range(*index.calls[at]["range"])
    if call.type != "call_expression" or call.has_error:
        raise Nonliteral
    args = _args(call)
    if len(args) != 1:
        raise Nonliteral
    return literal(args[0], index.raw[label], _grammar(index.uses[label]["path"]))


def collect(index):
    facts = []
    donors = defaultdict(dict)
    stats = {"closed_inputs": 0, "nonliteral_inputs": 0}
    for label, calls in index.by_label.items():
        path = index.uses[label]["path"]
        groups = defaultdict(list)
        for at in calls:
            e = index.events[at]
            if e["read"] and e["receiver"] is not None:
                groups[(label, e["receiver"]), index.calls[at]["api"]].append(at)
        for (at, method), consumers in groups.items():
            if "#/" not in index.call(at):
                continue
            try:
                doc = argument(index, at)
            except Nonliteral:
                stats["nonliteral_inputs"] += 1
                continue
            if not isinstance(doc, dict):
                continue
            stats["closed_inputs"] += 1
            reads = []
            for c in consumers:
                try:
                    value = argument(index, c)
                except Nonliteral:
                    stats["nonliteral_inputs"] += 1
                    continue
                reads.append({"at": c, "value": value})
            role = infer(doc, [r["value"] for r in reads])
            if not role:
                continue
            api = index.calls[at]["api"]
            if api.startswith("."):
                api = posixpath.normpath(posixpath.join(posixpath.dirname(path), api))
            key = api, method, role["field"]
            if role["choice"]:
                donors[key].setdefault(label, len(facts))
            facts.append(
                {
                    "at": at,
                    "signature": key,
                    "document": doc,
                    "role": role,
                    "reads": reads,
                }
            )

    proposals = []
    for i, host in enumerate(facts):
        label = host["at"][0]
        if (
            host["role"]["choice"]
            or not label.startswith("U")
            or index.uses[label]["kind"] not in HOSTS
        ):
            continue
        for other, j in donors[host["signature"]].items():
            if other == label:
                continue
            donor = facts[j]
            change = transplant(host["document"], host["role"], donor["role"])
            proposals.append(
                {
                    "host": host["at"],
                    "donor": donor["at"],
                    "facts": [i, j],
                    "host_read": host["reads"][change["input"]["read"]]["at"],
                    "donor_read": donor["reads"][change["from_input"]["read"]]["at"],
                    **change,
                }
            )
            break
    return {"stats": stats, "facts": facts, "proposals": proposals}


def fixed(pools):
    cases = read_json(ROOT / (PREFIX + "panel_r05/inputs.json"))["cases"]
    controls = read_json(ROOT / "20261216_ecgc_order_perturb_r01/perturb.json")
    out = {}
    for sid, check in controls.items():
        issue, rest = cases[sid]["text"].split("\n\nA [U1] ")
        pieces = rest.split("\n\nSOURCE CALLS\n")[0].split("\n\nB [X1] ")
        programs = read(Path(pools[sid]) / "pool.pkl.gz")["material"]
        pair = {}
        for side, block in zip(("A", "B"), pieces, strict=True):
            header, text = block.split("\n", 1)
            original = programs[check["sources"][side]["index"]]
            assert original["id"] == check["sources"][side]["id"]
            assert original["text"] == text and original["path"] == header.split()[0]
            pair[side] = (original["path"], text, original["kind"])
        trial = collect(index_pair(issue, pair))
        trial["edits"] = {}
        for name, edit in check["edits"].items():
            side = edit["side"]
            path, text, kind = pair[side]
            assert text.count(edit["old"]) == edit["occurrences"]
            after = text.replace(edit["old"], edit["new"])
            trial["edits"][name] = collect(
                index_pair(issue, pair | {side: (path, after, kind)})
            )
        out[sid] = trial
    return out


def domain(programs, sites, uses):
    """The pointer syntax is necessary for this hypothesis. Avoid all other parses."""
    entries = [
        (u, i)
        for u, i in uses
        if programs[i]["path"].endswith(SUFFIXES) and "#/" in programs[i]["text"]
    ]
    assert all(u["id"] == programs[i]["id"] for u, i in entries)
    ws = {
        "indices": [i for u, i in entries if u["label"].startswith("U")],
        "neighbors": [i for u, i in entries if u["label"].startswith("X")],
        "uses": [u for u, _ in entries],
    }
    return collect(Uses(ws, programs, sites, (), "", {}))


def main(out):
    cfg = Path(read_json(FLOW / "inputs.json")["panel"])
    pools = read_json(cfg / "sources.json")
    trial = fixed(pools)
    out.mkdir()
    write_json(out / "fixed.json", trial)
    dev, external = {}, {}
    for path in sorted((ROOT / (PREFIX + "domain_r03")).glob("*/uses.json")):
        sid = path.parent.name
        pool = read(Path(pools[sid]) / "pool.pkl.gz")
        uses = [(r, r["index"]) for r in read_json(path)]
        dev[sid] = domain(pool["material"], pool["sites"], uses)
    assert len(dev) == 36
    write_json(out / "dev.json", dev)
    for path in sorted((ROOT / (PREFIX + "catalog_r01")).glob("*/catalog.pkl.gz")):
        key = path.parent.name
        with gzip.open(path, "rb") as f:
            _, programs, sites, *_ = pickle.load(f)
        ids = {p["id"]: i for i, p in enumerate(programs)}
        rows = read_json(ROOT / (PREFIX + "broad_r04") / key / "uses.json")
        uses = [(r, ids[r["id"]]) for r in rows if r["label"].startswith(("U", "X"))]
        external[key] = domain(programs, sites, uses)
    assert len(external) == 110
    write_json(out / "external.json", external)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
