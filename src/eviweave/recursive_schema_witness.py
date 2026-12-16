"""Observed finite data traversals across a local JSON Schema back-reference."""

import itertools
import json
import posixpath
from collections import defaultdict
from copy import deepcopy
from pathlib import PurePosixPath

from .anchors import _parser
from .js_public_identity import SUFFIXES
from .regions import _decode_literal


class Nonliteral(Exception):
    """This example requires evaluating the host language."""


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def literal(n, raw, ext):
    if n.type == "object":
        d = {}
        for pair in n.named_children:
            if pair.type == "comment":
                continue
            if pair.type != "pair":
                raise Nonliteral
            k = pair.child_by_field_name("key")
            if k.type == "property_identifier":
                key = k.text.decode()
            elif k.type == "string":
                key = literal(k, raw, ext)
            else:
                raise Nonliteral
            if key in d:
                raise Nonliteral
            d[key] = literal(pair.child_by_field_name("value"), raw, ext)
        return d
    if n.type == "array":
        parts = [p for p in n.children if p.type != "comment"]
        if any(
            a.type in {"[", ","} and b.type == "," for a, b in itertools.pairwise(parts)
        ):
            raise Nonliteral
        return [literal(v, raw, ext) for v in n.named_children if v.type != "comment"]
    if n.type in {"true", "false", "null", "number"}:
        try:
            return json.loads(n.text)
        except ValueError:
            raise Nonliteral from None
    if n.type == "string":
        val, _, _, reason = _decode_literal(raw, n, ext)
        if reason:
            raise Nonliteral
        return val.decode()
    raise Nonliteral


def observed(node):
    """Recognize direct forwarding to console or a Boolean-checked assertion chain."""
    args = node.parent
    if args.type != "arguments" or args.parent.type != "call_expression":
        return False
    carrier = args.parent
    fun = carrier.child_by_field_name("function")
    if fun.text in {b"console.log", b"console.info", b"console.error"}:
        return True
    member = carrier.parent
    if member.type != "member_expression" or member.parent.type != "call_expression":
        return False
    expected = member.parent.child_by_field_name("arguments").named_children
    return (
        member.child_by_field_name("object") == carrier
        and member.child_by_field_name("property").text
        in {b"equals", b"toBe", b"toEqual", b"equal"}
        and len(expected) == 1
        and expected[0].type in {"false", "true"}
    )


def observations(text, path, packages):
    ext = PurePosixPath(path).suffix
    raw = text.encode()
    root = _parser(ext).parse(raw).root_node
    if root.has_error:
        return [], ["unparsed_host"]
    imports = {}
    reasons = []
    rows = []
    for imp in (n for n in root.named_children if n.type == "import_statement"):
        source = imp.child_by_field_name("source")
        name = literal(source, raw, ext)
        if name.startswith("."):
            module = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
        else:
            module = packages.get(name, name)
        for spec in (n for n in walk(imp) if n.type == "import_specifier"):
            public = spec.child_by_field_name("name").text.decode()
            alias = spec.child_by_field_name("alias")
            imports[alias.text.decode() if alias else public] = (module, public)
    for n in walk(root):
        if n.type != "variable_declarator":
            continue
        val = n.child_by_field_name("value")
        if (
            val is None
            or val.type != "call_expression"
            or n.parent.children[0].type != "const"
        ):
            continue
        fn = val.child_by_field_name("function")
        if fn.type != "identifier" or fn.text.decode() not in imports:
            continue
        args = val.child_by_field_name("arguments").named_children
        if len(args) != 1 or args[0].type != "object" or b"$ref" not in args[0].text:
            continue
        try:
            schema = literal(args[0], raw, ext)
        except Nonliteral:
            reasons.append("nonliteral_schema")
            continue
        block = n.parent.parent
        if block.type not in {"statement_block", "program"}:
            continue
        name = n.child_by_field_name("name")
        if name.type != "identifier":
            continue
        readings = []
        for stmt in block.named_children:
            if stmt.start_byte < n.end_byte or stmt.type != "expression_statement":
                continue
            for c in walk(stmt):
                if c.type != "call_expression" or not observed(c):
                    continue
                member = c.child_by_field_name("function")
                if (
                    member.type != "member_expression"
                    or member.child_by_field_name("object").text != name.text
                ):
                    continue
                if any(
                    i.type in {"arrow_function", "function_expression"}
                    and i.start_byte <= c.start_byte < i.end_byte
                    for i in walk(stmt)
                ):
                    continue
                values = c.child_by_field_name("arguments").named_children
                if len(values) != 1:
                    continue
                try:
                    data = literal(values[0], raw, ext)
                except Nonliteral:
                    reasons.append("nonliteral_observed_data")
                    continue
                readings.append(
                    {
                        "method": member.child_by_field_name("property").text.decode(),
                        "data": data,
                        "range": [c.start_byte, c.end_byte],
                    }
                )
        if readings:
            rows.append(
                {
                    "schema": schema,
                    "constructor": imports[fn.text.decode()],
                    "schema_range": [args[0].start_byte, args[0].end_byte],
                    "readings": readings,
                }
            )
        else:
            reasons.append("no_literal_data_observed_on_constructed_value")
    return rows, reasons


def locate(value, path):
    for item in path:
        value = value[item]
    return value


def root_target(schema):
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    path = [s.replace("~1", "/").replace("~0", "~") for s in ref[2:].split("/")]
    node = schema
    for item in path:
        if not isinstance(node, dict) or item not in node:
            return None
        node = node[item]
    return (ref, path, node) if isinstance(node, dict) else None


def schema_edges(schema, path=(), steps=(), unions=()):
    if not isinstance(schema, dict):
        return
    if "$ref" in schema:
        yield path, steps, unions, schema["$ref"]
    for prop, child in schema.get("properties", {}).items():
        yield from schema_edges(
            child, (*path, "properties", prop), (*steps, ("property", prop)), unions
        )
    if "items" in schema:
        yield from schema_edges(
            schema["items"], (*path, "items"), (*steps, ("item",)), unions
        )
    for keyword in ("anyOf", "oneOf"):
        for i, child in enumerate(schema.get(keyword, [])):
            yield from schema_edges(
                child, (*path, keyword, i), steps, (*unions, (path, keyword, i, steps))
            )


def traversed(data, steps):
    values = [data]
    for op, *key in steps:
        if op == "property":
            values = [v[key[0]] for v in values if isinstance(v, dict) and key[0] in v]
        else:
            values = [item for v in values if isinstance(v, list) for item in v]
    return values


def scalar(v, kind):
    return {
        "null": v is None,
        "string": isinstance(v, str),
        "boolean": isinstance(v, bool),
        "number": type(v) in {int, float},
        "integer": type(v) is int,
    }.get(kind, False)


def features(row):
    target = root_target(row["schema"])
    if not target:
        return [], []
    ref, path, definition = target
    anchors, donors = [], []
    for site, steps, unions, back in schema_edges(definition):
        if back != ref or not steps:
            continue
        for method in sorted({r["method"] for r in row["readings"]}):
            readings = [r for r in row["readings"] if r["method"] == method]
            reaches = [r for r in readings if traversed(r["data"], steps)]
            stops = [r for r in readings if not traversed(r["data"], steps)]
            if not reaches or not stops:
                continue
            material = {
                "ref": ref,
                "site": [*path, *site],
                "method": method,
                "steps": steps,
                "reached_range": reaches[0]["range"],
                "stopped_range": stops[0]["range"],
            }
            if not unions and locate(row["schema"], material["site"]) == {"$ref": ref}:
                anchors.append(material)
            for parent, keyword, idx, to_union in unions:
                branches = locate(definition, parent)[keyword]
                for j, b in enumerate(branches):
                    if (
                        j == idx
                        or not isinstance(b, dict)
                        or set(b) != {"type"}
                        or not isinstance(b["type"], str)
                    ):
                        continue
                    # Check an actual scalar passed to the alternative at entry or upon re-entry.
                    args = [v for r in readings for v in traversed(r["data"], to_union)]
                    args.extend(
                        v
                        for r in reaches
                        for d in traversed(r["data"], steps)
                        for v in traversed(d, to_union)
                    )
                    if any(scalar(v, b["type"]) for v in args):
                        donors.append(
                            dict(
                                material,
                                keyword=keyword,
                                scalar=b,
                                scalar_path=[*path, *parent, keyword, j],
                                recursive_arm_path=[*path, *parent, keyword, idx],
                            )
                        )
    return anchors, donors


def compose(a, site, b):
    doc = deepcopy(a["schema"])
    path = site["site"]
    owner = locate(doc, path[:-1])
    old = owner[path[-1]]
    i = b["recursive_arm_path"][-1]
    j = b["scalar_path"][-1]
    arms = [old, b["scalar"]] if i < j else [b["scalar"], old]
    owner[path[-1]] = {b["keyword"]: arms}
    return doc


def _export_targets(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for branch in value.values():
            yield from _export_targets(branch)


def _package_entries(sources, submitted, diagnostics):
    """Resolve unambiguous local package exports in the submitted snapshot."""
    entries = {}
    for sid, source in sources.items():
        path = PurePosixPath(source["path"])
        if path.name != "package.json" or submitted.get(str(path)) != source["sha256"]:
            continue
        try:
            package = json.loads(source["text"])
        except json.JSONDecodeError as exc:
            diagnostics["package_issues"].append(
                {"source": sid, "reason": "invalid_package_json", "detail": str(exc)}
            )
            continue
        if not isinstance(package, dict) or "name" not in package:
            continue
        exports = package.get("exports")
        if not isinstance(exports, dict) or "." not in exports:
            continue
        targets = {
            str(path.parent / target)
            for target in _export_targets(exports["."])
            if target.startswith("./")
            and target.endswith((".ts", ".js", ".mjs", ".cjs"))
            and not target.endswith(".d.ts")
            and str(path.parent / target) in submitted
        }
        if len(targets) == 1:
            (target,) = targets
            entries[package["name"]] = target
            diagnostics["package_sources"][package["name"]] = {
                "manifest_source": sid,
                "target": target,
                "target_sha256": submitted[target],
            }
        else:
            diagnostics["package_issues"].append(
                {
                    "source": sid,
                    "reason": "no_unique_submitted_export",
                    "targets": sorted(targets),
                }
            )
    return entries


def recursive_schema_offers(
    agents, repository, inventory, load_sources, load_submitted, material_bytes
):
    """Return observed schema substitutions and the documents backing their witnesses.

    Read the submitted source only when a program contains a schema reference.
    Witness indices address the ordered documents in diagnostics["observed"].
    """
    diagnostics = {
        "observed": [],
        "issues": [],
        "package_sources": {},
        "package_issues": [],
    }
    usable = {p["id"] for p in inventory}
    hosts = {p["id"] for p in inventory if p["agent_eligible"]}
    primaries = {}
    authored = set()
    for pool, is_agent in ((agents, True), (repository, False)):
        for program in pool:
            key = program["id"]
            if (
                key not in usable
                or not program["path"].endswith(SUFFIXES)
                or "$ref" not in program["text"]
                or "#/" not in program["text"]
            ):
                continue
            primaries.setdefault(key, program)
            if is_agent and key in hosts:
                authored.add(key)
    if not primaries:
        return [], diagnostics
    packages = _package_entries(load_sources(), load_submitted(), diagnostics)
    documents = diagnostics["observed"]
    anchors = []
    donors = defaultdict(list)
    for key, program in primaries.items():
        rows, issues = observations(program["text"], program["path"], packages)
        if issues:
            diagnostics["issues"].append({"id": key, "reasons": sorted(set(issues))})
        for doc in rows:
            local, alternatives = features(doc)
            index = len(documents)
            documents.append(
                {"program": key, **doc, "anchors": local, "donors": alternatives}
            )
            if key in authored:
                anchors.extend((key, index, site) for site in local)
            for donor in alternatives:
                donors[doc["constructor"], donor["method"]].append((key, index, donor))

    offers = defaultdict(dict)
    for a, ai, anchor in anchors:
        constructor = documents[ai]["constructor"]
        for b, bi, donor in donors[constructor, anchor["method"]]:
            if a == b:
                continue
            for role in {step[0] for step in anchor["steps"]}:
                cell = (
                    *constructor,
                    anchor["method"],
                    role,
                    donor["keyword"],
                    donor["scalar"]["type"],
                )
                offers[a, b].setdefault(
                    cell,
                    {
                        "host_index": ai,
                        "donor_index": bi,
                        "host": anchor,
                        "donor": donor,
                    },
                )

    endpoints = {key for pair in offers for key in pair}
    costs = {key: material_bytes(primaries[key]) for key in endpoints}
    ranked, covered, used = [], set(), set()
    while len(ranked) < 10:
        choices = (
            (-len(cells.keys() - covered), costs[a] + costs[b], a, b)
            for (a, b), cells in offers.items()
            if b not in used and cells.keys() - covered
        )
        best = min(choices, default=None)
        if best is None:
            break
        _, _, a, b = best
        cells = offers[a, b]
        witnesses = []
        for cell in sorted(cells.keys() - covered):
            binding = cells[cell]
            witnesses.append(
                {
                    "cell": cell,
                    "binding": binding,
                    "composed_schema": compose(
                        documents[binding["host_index"]],
                        binding["host"],
                        binding["donor"],
                    ),
                }
            )
        ranked.append({"A": a, "B": b, "witnesses": witnesses})
        covered.update(cells)
        used.add(b)
    return ranked, diagnostics
