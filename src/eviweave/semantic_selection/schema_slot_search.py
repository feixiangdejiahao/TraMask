"""Find a recorded choice operator and scalar that can wrap a local recursive edge."""

from collections import defaultdict
from copy import deepcopy
from eviweave.material_io import content_digest, material_bytes
from eviweave.recursive_schema_witness import (
    locate,
    root_target,
    schema_edges,
    traversed,
)
from . import schema_scalar_handoff as schema


ORIGIN = "schema_local_choice"


def slots(test, node, record):
    root = root_target(record["schema"])
    if root is None:
        return
    ref, definition_path, definition = root
    for site, steps, unions, back in schema_edges(definition):
        if back != ref or not steps or locate(definition, site) != {"$ref": ref}:
            continue
        edge = schema._schema_position(test, node, [*definition_path, *site])
        if edge is None:
            continue
        for method, observer in sorted({(r["method"], r["observer"]) for r in record["readings"]}):
            witnessed = [r for r in record["readings"] if r["expected"]
                         and (r["method"], r["observer"]) == (method, observer)]
            reached = [r for r in witnessed if any(schema._container(v) for v in traversed(r["data"], steps))]
            stopped = [r for r in witnessed if not traversed(r["data"], steps)]
            if not reached or not stopped:
                continue
            location = {"source": record["source"], "api": record["api"], "method": method,
                        "observer": observer, "schema_range": record["schema_range"],
                        "constructor_range": record["constructor_range"],
                        "edge_path": [*definition_path, *site], "edge_range": edge, "steps": steps,
                        "reached": reached[0], "stopped": stopped[0], "reference": ref}
            if site[-1] == "items" or (len(site) > 1 and site[-2] == "properties"):
                yield "slot", location
            for owner, keyword, index, union_steps in unions:
                branch = locate(definition, owner)[keyword]
                if steps == union_steps or len(branch) < 2:
                    continue
                operator = schema._schema_position(test, node, [*definition_path, *owner, keyword])
                enclosing = schema._schema_position(test, node, [*definition_path, *owner])
                if operator is not None and enclosing is not None:
                    yield "template", {**location, "keyword": keyword, "union_range": operator,
                                       "operator_range": enclosing, "recursive_arm": index}


def member_paths(data, steps):
    paths = [()]
    for kind, *name in steps:
        next_paths = []
        for path in paths:
            node = locate(data, path)
            if kind == "property" and isinstance(node, dict) and name[0] in node:
                next_paths.append((*path, name[0]))
            elif kind == "item" and isinstance(node, list):
                next_paths.extend((*path, index) for index in range(len(node)))
        paths = next_paths
    return paths


def witnessed_choice(doc, host, keyword, donor):
    """Keep edits that change membership for a donor value at the host's actual recursive edge."""
    from jsonschema.validators import validator_for
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    datum = donor["observation"]["data"]
    values = datum if donor["basis"] == "typed_array_item" else [datum]
    schema_path = host["edge_path"]
    original = doc["schema"]
    native = validator_for(original)
    before = native(original, registry=Registry())
    same_call = [r for r in doc["readings"] if (r["method"], r["observer"]) == (host["method"], host["observer"])]
    reads = [r for r in same_call if r["expected"]]
    for value in values:
        alternate = {"enum": [value]} if donor["basis"] == "observed_literal" else {"type": donor["scalar_type"]}
        edited = deepcopy(original)
        parent = locate(edited, schema_path[:-1])
        parent[schema_path[-1]] = {keyword: [parent[schema_path[-1]], alternate]}
        after = native(edited, registry=Registry())
        try:
            if not all(before.is_valid(r["data"]) and after.is_valid(r["data"]) for r in reads):
                continue
            for reading in reads:
                for path in member_paths(reading["data"], host["steps"]):
                    if not schema._container(locate(reading["data"], path)):
                        continue
                    sample = deepcopy(reading["data"])
                    locate(sample, path[:-1])[path[-1]] = value
                    if not before.is_valid(sample) and after.is_valid(sample):
                        changed = [r["assertion_range"] for r in same_call if not r["expected"]
                                   and not before.is_valid(r["data"]) and after.is_valid(r["data"])]
                        return alternate, {"input": sample, "member": path, "from": reading["data_range"],
                                           "superseded_negative_checks": changed}
        except (Unresolvable, RecursionError):
            # The finite, local schema interpretation cannot establish this transfer.
            continue
    return None


def links(programs, pairs, sources, submitted, report, transfers):
    baseline = schema.schema_handoffs(programs, pairs, sources, submitted)
    endpoints = {idx for pair in pairs for idx in (pair["a"], pair["b"])}
    candidates = {i: programs[i] for i in sorted(endpoints)
                  if programs[i]["path"].endswith((".ts", ".tsx"))}
    recursive = [i for i, p in candidates.items() if "$ref" in p["text"] and "#/" in p["text"]]
    if not recursive:
        return baseline
    modules, entries = schema._vocabulary(sources, submitted)
    operators, destinations = defaultdict(list), defaultdict(list)
    for i in recursive:
        for test, node, doc in schema._documents(candidates[i], modules, entries):
            for kind, location in slots(test, node, doc):
                key = (location["api"], location["method"], location["observer"])
                if kind == "template":
                    source = sources[location["source"]]
                    begin, stop = location["union_range"]
                    location.update(sha256=source["sha256"], quote=source["text"].encode()[begin:stop].decode())
                    operators[key].append(location)
                else:
                    destinations[i].append((key, location, doc))
    donors = {}
    merged = defaultdict(list, {i: rows.copy() for i, rows in baseline.items()})
    counter = 0
    for i, pair in enumerate(pairs):
        for a, b in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            if a not in destinations or b not in candidates:
                continue
            if b not in donors:
                donors[b] = [value for test, node, doc in schema._documents(candidates[b], modules, entries)
                             for value in schema._scalar_donors(test, node, doc)]
            for key, host, doc in destinations[a]:
                if key not in operators:
                    continue
                templates = {op["keyword"]: op for op in reversed(operators[key])}
                for donor in donors[b]:
                    if (donor["api"], donor["method"], donor["observer"]) != key:
                        continue
                    matches = ((op, witnessed_choice(doc, host, op["keyword"], donor)) for op in templates.values())
                    match = next(((op, proof) for op, proof in matches if proof is not None), None)
                    if match is None:
                        continue
                    operator, (alternate, sample) = match
                    guard = {**host, "keyword": operator["keyword"],
                             "union_range": operator["union_range"], "existing_scalar_types": (),
                             "operator_evidence": operator, "preserve_root_reference": True,
                             "local_alternative": alternate, "witnessed_change": sample}
                    merged[i].append({"host_index": a, "donor_index": b, "host": guard, "donor": donor})
                    if programs[a]["agent_eligible"]:
                        cell = (a, key, tuple(host["edge_range"]), guard["keyword"])
                        alternative = content_digest(alternate)
                        transfers[cell][b].setdefault(alternative, (programs[a], programs[b], guard, donor))
                    counter += 1
    report.update(placement_links=counter, hosts=len(destinations), operator_contracts=len(operators))
    return dict(merged)


def closed_offer(edits):
    a, b, host, _ = next(iter(edits.values()))
    operator = host["operator_evidence"]
    proof_source, proof_span = operator["source"], operator["operator_range"]
    parts = defaultdict(set)
    for part in b["parts"]:
        parts[part["source"]].update(tuple(span) for span in part["ranges"])
    parts[proof_source].add(proof_span)
    closed = {**b, "id": content_digest((b["id"], proof_source, proof_span)),
              "support_sources": sorted(set(b["support_sources"]) | parts.keys()),
              "parts": [{"source": sid, "ranges": sorted(spans)} for sid, spans in sorted(parts.items())]}
    before = {"$ref": host["reference"]}
    interaction = {
        "operation": host["api"], "source": host["source"], "range": host["edge_range"],
        "schema_path": host["edge_path"], "before": before,
        "unchanged_root_reference": host["reference"],
        "value_path_repeated_inside_recursive_value": host["steps"],
        "observation_on_original_nested_value": host["reached"],
        "options": [
            {"after": {edge["keyword"]: [before, edge["local_alternative"]]},
             "donor_observation": value["observation"], "witness": edge["witnessed_change"]}
            for _, _, edge, value in edits.values()
        ],
    }
    anchored = {**a, "id": content_digest((a["id"], interaction)), "combination_edit": interaction}
    return ({"A": anchored["id"], "B": closed["id"], "combination_edit": interaction,
             "operator_evidence": operator},
            anchored, closed)


def distinct_offers(transfers):
    """One A+B can carry every witnessed edit from that donor at this position."""
    def offer_order(edits):
        _, donor, _, _ = next(iter(edits.values()))
        return -len(edits), material_bytes(donor), donor["id"]

    for offers in transfers.values():
        covered = []
        for edits in sorted(offers.values(), key=offer_order):
            if any(edits.keys() <= previous for previous in covered):
                continue
            covered.append(edits.keys())
            yield closed_offer(edits)
