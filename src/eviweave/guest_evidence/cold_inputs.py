"""Recover source-bound input locations from case-local material and public patch."""

import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path

from ..material_io import content_digest as digest
from ..source_parameter_relations import _patch_sources
from ..source_task_entries import _changed_lines, _GoTaskIndex
from . import extensions, language
from .cli import flows as cli_flows
from .input_observers import make_observer
from .port_flow import PatchRoots
from .port_query import query


def decode_literals(literals):
    if not literals:
        return {}
    decoder = Path(__file__).with_name("decode_literals.go")
    result = subprocess.run(
        ["go", "run", decoder],
        input=json.dumps(literals),
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    )
    return dict(zip(literals, json.loads(result.stdout), strict=True))


def excluded_mutation(record, data):
    """Evaluate the restricted immutable length/prefix guard on archived bytes."""
    if record["reason"] != "carrier_mutation_before_use" or len(record["guards"]) != 1:
        return None
    condition = record["guards"][0]["condition"]["text"]
    guard = re.fullmatch(
        r'len\((\w+)\)\s*>\s*(\d+)\s*&&\s*string\(\1\[:(\d+)\]\)\s*==\s*"([\x20-\x21\x23-\x5b\x5d-\x7e]*)"',
        condition,
    )
    if not guard or not re.fullmatch(
        r"copy\(" + guard[1] + r',\s*"[^"\\]*"\)', record["mutation"]["text"]
    ):
        return None
    length, stop = int(guard[2]), int(guard[3])
    if len(data) > length and (len(data) < stop or data[:stop] == guard[4].encode()):
        return None
    return {
        "condition": condition,
        "bytes": len(data),
        "prefix_hex": data[:stop].hex(),
        "predicate": False,
        "mutation": record["mutation"],
    }


def inputs(agent, repo, src, submitted, executions, public):
    index = _GoTaskIndex(src, submitted)
    index.material({"id": "query", "source": "", "ranges": [], "parts": []})
    changed = _changed_lines(public["patch"])
    postimages, unresolved = _patch_sources(public["patch"], src)
    roots = []
    for rel, text, _ in postimages:
        matches = [
            s
            for s in index.production
            if (s.path == rel or s.path.endswith("/" + rel)) and s.raw.decode() == text
        ]
        if len(matches) != 1:
            continue
        s = matches[0]
        for d in s.declarations:
            node = d["node"]
            if d["kind"] == "callable" and any(
                (
                    node.start_point.row <= i <= node.end_point.row
                    if why == "added"
                    else node.start_point.row < i <= node.end_point.row
                )
                for i, why in changed[rel]
            ):
                roots.append(
                    (
                        s.path,
                        (d["owner"] + "." if d["owner"] else "") + d["name"],
                        (node.start_byte, node.end_byte),
                    )
                )
    graph = PatchRoots(index, roots)
    observe = make_observer(index)
    declarations = set()
    rows = []
    ports = {}
    keys = {}
    diagnostics = {"patch_roots": len(roots), "unparsed_materials": []}

    def visit(p):
        f = query(p, index)
        if f["status"] == "unknown":
            diagnostics["unparsed_materials"].append(f["unresolved"])
        for r in f["rows"]:
            contract = r["contract"]
            if not r["first_production_port"] or not contract:
                continue
            logical = contract["logical"]
            declarations.add(logical["declaration"])
            if (
                logical["formal_type"] not in ("string", "[]byte")
                or logical["receiver"]
                or graph.admit(r)["status"] != "admitted"
            ):
                continue
            pid = digest(logical)
            ports[pid] = {
                "logical": logical,
                "query_declaration": contract["declaration"],
            }
            keys[contract["key"]] = pid
            observations = observe(p, r)
            for oid in r["origins"]:
                orig = f["origins"][oid]
                rows.append(
                    {
                        "program": p["id"],
                        "source": orig["source"],
                        "port": pid,
                        "range": orig["range"],
                        "literal": orig["text"],
                        "kind": "bound_input",
                        "route": r["route"],
                        "observations": observations,
                    }
                )

    for p in agent:
        if p["path"].endswith(".go") and p["kind"] in ("formal_test", "direct_script"):
            visit(p)
    names = (
        re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(declarations))) + r")\b")
        if declarations
        else None
    )
    ids = {p["id"] for p in agent}
    for p in repo:
        if (
            names
            and p["id"] not in ids
            and p["path"].endswith(".go")
            and names.search(p["text"])
        ):
            visit(p)
    byname = defaultdict(list)
    for pid, p in ports.items():
        byname[p["logical"]["declaration"]].append(pid)
    pool = {p["id"]: p for p in repo + agent}
    tables = []
    for p in pool.values():
        if not byname or not p["path"].endswith(".go"):
            continue
        source = src[p["source"]]
        tables.extend(language.table_payloads(p, source, ports, byname))
        tables.extend(extensions.direct_ranges(p, source, ports, byname, language))
    unique = list(
        dict.fromkeys(
            [r["literal"] for r in rows]
            + [r["host_literal"] for r in tables if r["kind"] == "range_string_element"]
        )
    )
    values = decode_literals(unique)
    failures = []

    def attach_payload(row, field):
        decoded = values[row[field]]
        if decoded["reason"]:
            failures.append({key: row[key] for key in ("program", "source", "range")} |
                            {"reason": decoded["reason"]})
            return None
        return {**row, "payload": decoded["text"]}

    raw = [decoded for row in rows if (decoded := attach_payload(row, "literal")) is not None]
    tables = [decoded for row in tables
              if (decoded := attach_payload(row, "host_literal")
                  if row["kind"] == "range_string_element" else row) is not None]
    diagnostics["unparsed_literals"] = failures
    bysource = defaultdict(list)
    for p in agent:
        bysource[p["source"]].append(p)
    for f in cli_flows(src, executions) if ports else []:
        if "rows" not in f:
            continue
        b = f["input_binding"]
        mids = [
            p
            for p in bysource[b["source"]]
            if f["execution"] in p.get("execution_refs", ())
        ]
        if len(mids) != 1:
            continue
        p = mids[0]
        for r in f["rows"]:
            if not r["contract"] or not r["whole_value"]:
                continue
            pid = digest(r["contract"]["logical"])
            if pid not in ports:
                continue
            d = r["contract"]["declaration"]
            q = ports[pid]["query_declaration"]
            if d["path"] != q["path"]:
                continue
            if (
                src[d["source"]]["text"].encode()[slice(*d["range"])]
                != src[q["source"]]["text"].encode()[slice(*q["range"])]
            ):
                continue
            guards = [
                excluded_mutation(reason, p["text"].encode()) for reason in r["unknown"]
            ]
            if r["identity"] or guards and all(guards):
                raw.append(
                    {
                        "program": p["id"],
                        "source": p["source"],
                        "range": p["body_range"],
                        "port": pid,
                        "kind": "observed_argv_input",
                        "payload": p["text"],
                        "execution": f["execution"],
                        "route": r["route"],
                    }
                )
    raw.extend(tables)
    sites = {}
    for r in raw:
        key = r["program"], r["port"], r["source"], tuple(r["range"])
        if key in sites and sites[key]["kind"] == r["kind"] == "bound_input":
            observed = sites[key]["observations"]
            observed.extend(v for v in r["observations"] if v not in observed)
        else:
            sites[key] = r
    raw = list(sites.values())
    # Signatures within an input port's owning production package establish downstream consumers.
    signatures = defaultdict(dict)
    for pid, p in ports.items():
        addr = p["query_declaration"]
        declaration = graph.declaration(addr)
        if not declaration:
            continue
        owner = declaration["file"].package
        for s in index.production:
            if s.package != owner:
                continue
            for d in s.declarations:
                if d["kind"] == "callable" and not d["owner"]:
                    node = d["node"]
                    params = node.child_by_field_name("parameters")
                    types = [
                        s.text(x.child_by_field_name("type"))
                        for x in params.named_children
                        if x.type
                        in {"parameter_declaration", "variadic_parameter_declaration"}
                    ]
                    signatures[p["logical"]["module_package"]][d["name"]] = {
                        "inputs": types,
                        "outputs": list(s.results(node)),
                    }
    return ports, raw, signatures, diagnostics
