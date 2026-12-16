"""Audit frozen slots and perturb the source of one side of a real evidence pair.

Only invokes the parser and path generators. No model, test author or runtime.
"""

import gzip
import json
import pickle
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses, direct_paths
from eviweave.combination_guidance import program_workspace
from eviweave.event_routes import event_routes
from eviweave.operand_paths import _cells, operand_relations
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile
from eviweave.value_routes import value_routes
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data

ROOT = Path("results/behavioral_masking")
PREFIX = "20261215_ecgc_completion_"

# Each replacement starts from the frozen pair. Keep language-preserving
# perturbations separate from edits that change the evidence or API contract.
EDITS = {
    "S005": [
        ("constraint", "B", '{ type: "string" }', '{ type: "string", minLength: 1 }'),
        ("nested_only", "B", 't.allows("x"), ', ""),
        (
            "annotation",
            "A",
            'items: { $ref: "#/$defs/node" }',
            'items: { $ref: "#/$defs/node", description: "child" }',
        ),
    ],
    "S020": [
        (
            "alias_return",
            "A",
            "return Stream.make(new EventA({ value }))",
            "const out = Stream.make(new EventA({ value }))\n      return out",
        ),
        (
            "alias_payload",
            "A",
            "return Stream.make(new EventA({ value }))",
            "const item = new EventA({ value })\n      return Stream.make(item)",
        ),
        ("stream_only", "A", "handlers.handle(", "handlers.handleStream("),
        ("log", "B", "deepStrictEqual(await", "console.log(await"),
    ],
    "S042": [
        ("rename", "B", "apple", "pear"),
        (
            "spacing",
            "B",
            "world.query(Removed(Likes(apple)))",
            "world.query( Removed(Likes(apple)) )",
        ),
        ("omit_action", "B", "player.remove(Likes(apple));", ""),
    ],
    "S066": [],
}


def index_pair(issue, pair):
    programs = []
    for path, text, kind in pair.values():
        raw = text.encode()
        digest = sha256(raw).hexdigest()
        programs.append(
            {
                "path": path,
                "text": text,
                "source": digest,
                "sha256": digest,
                "id": digest,
                "ranges": [[0, len(raw)]],
                "parts": [],
                "kind": kind,
            }
        )
    sites = [
        operation_sites(program_profile(p, collect_material_facts=True))
        for p in programs
    ]
    ws = {
        "indices": [0],
        "neighbors": [1],
        "uses": [dict(programs[0], label="U1"), dict(programs[1], label="X1")],
    }
    index = Uses(ws, programs, sites, (), issue, {})
    assert len(index.roots) == 2 and not any(
        root.has_error for root in index.roots.values()
    )
    return index


def tokens(node):
    if not node.children:
        yield node.type, node.text
    for child in node.children:
        yield from tokens(child)


def route_rows(index):
    return [
        {
            "slot": r.slot,
            "at": r.at,
            "donor": r.donor,
            "variant": r.variant,
            "read": r.read,
        }
        for gen in (
            value_routes(index),
            event_routes(index),
            *(edits for _, edits in operand_relations(index)),
        )
        for r in gen
    ]


def perturb(sid, case, programs, expanded):
    issue, rest = case["text"].removeprefix("PUBLIC REQUEST\n").split("\n\nA [U1] ")
    a, b = rest.split("\n\nSOURCE CALLS\n")[0].split("\n\nB [X1] ")
    pair = {}
    origins = {}
    for side, block in (("A", a), ("B", b)):
        header, text = block.split("\n", 1)
        path, name = header.split(" ", 1)
        (i,) = [
            i
            for i, p in enumerate(programs)
            if (p["path"], p["name"], p["text"]) == (path, name, text)
        ]
        pair[side] = path, text, programs[i]["kind"]
        origins[side] = {
            "index": i,
            "id": programs[i]["id"],
            "in_expanded": i in expanded["indices"] or i in expanded["neighbors"],
        }
    baseline = index_pair(issue, pair)
    anchors = {
        side + str(i + 1): baseline.anchor((label, i))
        for side, label in (("A", "U1"), ("B", "X1"))
        for _, i in baseline.by_label[label]
    }
    assert json.loads(json.dumps(anchors)) == case["calls"]
    rows = route_rows(baseline)
    offer = case["offer"]
    if offer:
        assert len(rows) == 1 and rows[0]["slot"] == offer["path"]["slot"]
        assert (
            rows[0]["variant"] == offer["variant"] and rows[0]["read"] == offer["read"]
        )
    else:
        assert rows == []
    result = {"sources": origins, "calls": len(anchors), "baseline": rows, "edits": {}}
    for name, side, old, new in EDITS[sid]:
        path, text, kind = pair[side]
        count = 4 if name == "rename" else 1
        assert text.count(old) == count
        changed = text.replace(old, new)
        after = index_pair(issue, pair | {side: (path, changed, kind)})
        label, fixed = ("U1", "X1") if side == "A" else ("X1", "U1")
        assert baseline.raw[fixed] == after.raw[fixed]
        if name in {"rename", "spacing"}:
            before = list(tokens(baseline.roots[label]))
            if name == "rename":
                assert sum(token == old.encode() for _, token in before) == count
                before = [
                    (k, new.encode() if token == old.encode() else token)
                    for k, token in before
                ]
            assert before == list(tokens(after.roots[label]))
        result["edits"][name] = {
            "side": side,
            "old": old,
            "new": new,
            "occurrences": count,
            "routes": route_rows(after),
        }
    return result, baseline


def settings(index):
    cells = [c for c in _cells(index) if c.port == ("format", "arg1", "keywordCase")]
    contexts = defaultdict(set)
    for c in cells:
        contexts[c.context].add(c.value)
    return {
        "values": Counter(c.content for c in cells),
        "contexts_with_contrast": sum(len(v) >= 2 for v in contexts.values()),
        "sites": [
            {
                "use": c.at,
                "call": index.call(c.at),
                "read": index.events[c.at]["read"],
                "fields": direct_paths(index, c.at),
            }
            for c in cells
        ],
    }


def slots(folder, filename, size):
    hits = {}
    files = sorted((ROOT / (PREFIX + folder)).glob("*/" + filename))
    assert len(files) == size
    for path in files:
        rows = read_json(path)
        assert len(rows) <= 10
        for rank, row in enumerate(rows, 1):
            slot = row["path"]["slot"]
            if slot in {"creation order", "callback return", "keywordCase"} or (
                slot.startswith("arg0.") and "enclosing definition" in row["variant"]
            ):
                hits.setdefault(path.parent.name, []).append(
                    {
                        "rank": rank,
                        "slot": slot,
                        "host": row["host"],
                        "donor": row["donor"],
                    }
                )
    return {"deliveries": len(files), "hits": hits}


def external_routes():
    counts = {}
    for path in sorted((ROOT / (PREFIX + "catalog_r01")).glob("*/catalog.pkl.gz")):
        with gzip.open(path, "rb") as stream:
            ws, programs, sites, prior, issue, _ = pickle.load(stream)
        expanded = program_workspace(ws, programs, sites)
        index = Uses(expanded, programs, sites, prior, issue, {})
        counts[path.parent.name] = [
            r.slot for gen in (value_routes, event_routes) for r in gen(index)
        ]
    assert set(counts) == {
        p.parent.name for p in (ROOT / (PREFIX + "broad_r04")).glob("*/expanded.json")
    }
    return counts


def main(out):
    cases = read_json(ROOT / (PREFIX + "panel_r05/inputs.json"))["cases"]
    pairs = {}
    for sid in EDITS:
        pool, ws, _, _, _, obs = data(FLOW, sid)
        programs, sites = pool["material"], pool["sites"]
        expanded = program_workspace(ws, programs, sites)
        pairs[sid], index = perturb(sid, cases[sid], programs, expanded)
        if sid == "S066":
            full = Uses(expanded, programs, sites, pool["prior"], pool["issue"], obs)
            settings_report = {"fixed": settings(index), "expanded": settings(full)}
    stats = {
        "development": slots("domain_r03", "choices.json", 36),
        "external": slots("broad_r04", "expanded.json", 110),
    }
    raw = external_routes()
    out.mkdir()
    write_json(out / "perturb.json", pairs)
    write_json(out / "settings.json", settings_report)
    write_json(out / "slots.json", stats)
    write_json(out / "external_raw.json", raw)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
