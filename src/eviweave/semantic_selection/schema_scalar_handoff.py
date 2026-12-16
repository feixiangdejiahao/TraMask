"""Static recursive-schema and scalar observations linked at the original call."""

from collections import defaultdict

from eviweave.directed_index import _grammar
from eviweave.go_fixture_bindings import _children, _nodes
from eviweave.js_public_identity import ModuleIndex, _imports
from eviweave.material_behavior import original_coordinates
from eviweave.recursive_schema_witness import (
    Nonliteral,
    _package_entries,
    literal,
    locate,
    observed,
    root_target,
    scalar,
    schema_edges,
    traversed,
)

from .event_handoff import Program, _field, _member

SCALARS = {"null", "string", "boolean", "number", "integer"}


def _vocabulary(sources, submitted):
    diagnostics = {"package_sources": {}, "package_issues": []}
    manifests = _package_entries(sources, submitted, diagnostics)
    modules = ModuleIndex(sources, submitted, ())
    return modules, manifests


def _binding(test, scope_imports, name, modules, manifests):
    if name.type != "identifier" or test.key(name)[:-1] != test.bindings.file:
        return None
    spelling = name.text.decode()
    if spelling not in scope_imports or test.declarations[test.key(name)] or test.writes[test.key(name)]:
        return None
    package, public = scope_imports[spelling]
    owner = (modules.relative(test.material["path"], package) if package.startswith(".")
             else manifests.get(package))
    if owner is not None and owner in modules.sources and len(public) == 1:
        return owner, public[0]
    return None


def _schema_position(test, root, path):
    node = root
    for part in path:
        if isinstance(part, int):
            node = _children(node)[part]
        else:
            for pair in _children(node):
                key = _field(pair, "key")
                name = key.text.decode() if key.type == "property_identifier" else literal(key, test.raw, test.suffix)
                if name == part:
                    node = _field(pair, "value")
                    break
            else:
                raise ValueError("Structural schema path missing in its original AST")
    return test.location(node)


def _documents(material, modules, manifests):
    """Bind a literal constructor argument and directly Boolean-observed receiver calls."""
    test = Program(material)
    if test.root.has_error:
        return
    imports = _imports(test.raw, test.root)
    for declaration in test.nodes:
        if declaration.type != "variable_declarator" or declaration.parent.children[0].type != "const":
            continue
        receiver = _field(declaration, "name")
        call = _field(declaration, "value")
        if receiver.type != "identifier" or call is None or call.type != "call_expression":
            continue
        args = _children(_field(call, "arguments"))
        if len(args) != 1 or args[0].type != "object":
            continue
        schema_node, = args
        ctor = _binding(test, imports, _field(call, "function"), modules, manifests)
        if ctor is None:
            continue
        api = modules.declaration(ctor[0], [ctor[1]])
        constructor_range, schema_range = test.location(call), test.location(schema_node)
        if api is None or constructor_range is None or schema_range is None:
            continue
        try:
            schema = literal(schema_node, test.raw, test.suffix)
        except Nonliteral:
            continue
        if not ({"$ref", "type", "enum", "const"} & schema.keys()):
            continue
        block = declaration.parent.parent
        if block.type not in {"statement_block", "program"}:
            continue
        readings = []
        for statement in _children(block):
            if statement.start_byte <= declaration.end_byte or statement.type != "expression_statement":
                continue
            for probe in _nodes(statement):
                if probe.type != "call_expression" or not observed(probe):
                    continue
                member = _member(probe)
                if member is None or member[0].type != "identifier" or test.key(member[0]) != test.key(receiver):
                    continue
                assertion_call = probe.parent.parent
                outer_member = assertion_call.parent
                if outer_member.type != "member_expression" or outer_member.parent.parent != statement:
                    continue
                consumer = _binding(test, imports, _field(assertion_call, "function"), modules, manifests)
                values = _children(_field(probe, "arguments"))
                if consumer is None or len(values) != 1:
                    continue
                try:
                    data = literal(values[0], test.raw, test.suffix)
                except Nonliteral:
                    continue
                result, = _children(_field(outer_member.parent, "arguments"))
                assert result.type in {"true", "false"}
                reading = {"method": member[1], "observer": consumer, "probe_range": test.location(probe),
                           "data_range": test.location(values[0]), "assertion_range": test.location(outer_member.parent),
                           "expected": result.type == "true", "data": data}
                if all(reading[key] is not None for key in ("probe_range", "data_range", "assertion_range")):
                    readings.append(reading)
        if readings:
            yield test, schema_node, {"source": material["source"], "api": api, "schema": schema,
                                      "constructor_range": constructor_range, "schema_range": schema_range,
                                      "readings": readings}


def _simple_type(node):
    if isinstance(node, dict) and set(node) == {"type"} and isinstance(node["type"], str) and node["type"] in SCALARS:
        return node["type"]
    return None


def _container(value):
    return isinstance(value, (dict, list))


def _recursive_hosts(test, node, doc):
    target = root_target(doc["schema"])
    if target is None:
        return
    ref, path, definition = target
    for site, steps, unions, back in schema_edges(definition):
        if back != ref or not steps or not unions or locate(definition, site) != {"$ref": ref}:
            continue
        groups = []
        for parent, keyword, index, _ in unions:
            siblings = [child for i, child in enumerate(locate(definition, parent)[keyword]) if i != index]
            types = [_simple_type(child) for child in siblings]
            if siblings and None not in types:
                groups.append(((*path, *parent, keyword), keyword, tuple(sorted(set(types)))))
        if len(groups) != len(unions):
            continue
        for union_path, keyword, types in groups:
            edge_range = _schema_position(test, node, [*path, *site])
            union_range = _schema_position(test, node, union_path)
            if edge_range is None or union_range is None:
                continue
            observed_methods = {(read["method"], read["observer"]) for read in doc["readings"] if read["expected"]}
            for method, observer in sorted(observed_methods):
                reads = [r for r in doc["readings"] if r["method"] == method and r["observer"] == observer
                         and r["expected"]]
                reached = [r for r in reads if any(_container(value) for value in traversed(r["data"], steps))]
                stopped = [r for r in reads if not traversed(r["data"], steps)]
                if reached and stopped:
                    yield {"source": doc["source"], "api": doc["api"], "method": method, "observer": observer,
                           "constructor_range": doc["constructor_range"], "schema_range": doc["schema_range"],
                           "edge_path": [*path, *site], "edge_range": edge_range, "steps": steps,
                           "union_path": union_path, "union_range": union_range, "keyword": keyword,
                           "existing_scalar_types": types, "reached": reached[0], "stopped": stopped[0]}


def _scalar_donors(test, node, doc):
    schema = doc["schema"]
    domain = _simple_type(schema)
    path, basis = (), "typed_scalar"
    if set(schema) == {"type", "items"} and schema["type"] == "array":
        domain = _simple_type(schema["items"])
        path, basis = ("items",), "typed_array_item"
    enumerated = set(schema) == {"enum"} and isinstance(schema["enum"], list)
    constant = set(schema) == {"const"}
    if domain is None and not (enumerated or constant):
        return
    for read in doc["readings"]:
        if not read["expected"]:
            continue
        if enumerated or constant:
            value = read["data"]
            domain = next((kind for kind in ("null", "boolean", "string", "number") if scalar(value, kind)), None)
            if domain is None:
                continue
            allowed = schema["enum"] if enumerated else [schema["const"]]
            index = next((i for i, literal in enumerate(allowed) if scalar(literal, domain) and literal == value), None)
            if index is None:
                continue
            path, basis = (("enum", index) if enumerated else ("const",)), "observed_literal"
        elif basis == "typed_array_item":
            values = read["data"]
            if not isinstance(values, list) or not values or not all(scalar(v, domain) for v in values):
                continue
        elif not scalar(read["data"], domain):
            continue
        location = _schema_position(test, node, path)
        if location is None:
            continue
        yield {"source": doc["source"], "api": doc["api"], "method": read["method"], "observer": read["observer"],
               "constructor_range": doc["constructor_range"], "schema_range": doc["schema_range"], "basis": basis,
               "scalar_type": domain, "scalar_path": path, "scalar_range": location, "observation": read}


def schema_handoffs(programs, pairs, sources, submitted):
    """Link an exercised recursive union to a separately observed new scalar domain."""
    indices = {p for pair in pairs for p in (pair["a"], pair["b"])}
    candidates = {i: p for i, p in enumerate(programs)
                  if i in indices and _grammar(p["path"]) in {".ts", ".tsx"}}
    hosts, donors = defaultdict(list), defaultdict(list)
    where = {i for i, p in candidates.items() if "$ref" in p["text"] and "#/" in p["text"]}
    if not where:
        return {}
    modules, manifests = _vocabulary(sources, submitted)
    for index in sorted(where):
        for test, node, doc in _documents(candidates[index], modules, manifests):
            hosts[index].extend(_recursive_hosts(test, node, doc))
    viable = {index for index, rows in hosts.items() if rows}
    peers = {i for pair in pairs for i, other in ((pair["a"], pair["b"]), (pair["b"], pair["a"]))
             if other in viable and i in candidates}
    for index in sorted(peers):
        if not any(word in candidates[index]["text"] for word in ("type", "enum", "const")):
            continue
        for test, node, doc in _documents(candidates[index], modules, manifests):
            donors[index].extend(_scalar_donors(test, node, doc))

    result = defaultdict(list)
    for index, pair in enumerate(pairs):
        for h, d in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            for host in hosts.get(h, ()):
                for donor in donors.get(d, ()):
                    props = ("api", "method", "observer")
                    if any(host[key] != donor[key] for key in props):
                        continue
                    if donor["scalar_type"] in host["existing_scalar_types"]:
                        continue
                    result[index].append({"host_index": h, "donor_index": d, "host": host, "donor": donor})
    return dict(result)


def ranking_relations(programs, pairs, projection, links):
    """Use the existing invocation cell when both exact constructor calls share its target."""
    def roots(index, document, common):
        result = {}
        for name in common:
            for row in projection["programs"][index].get(name, ()):
                if "invocation" not in {port for port, _ in row["ports"]}:
                    continue
                for span in row["receipt"]["operation_ranges"]:
                    coords = original_coordinates(programs[index]["ranges"], span)
                    if (coords["status"] == "one_original_interval"
                            and tuple(coords["source_ranges"][0]) == document["constructor_range"]):
                        result.update((target, row["receipt"]) for target in row["targets"])
        return result

    relations = defaultdict(dict)
    for index, receipts in links.items():
        for link in receipts:
            common = pairs[index]["common"]
            host, donor = link["host"], link["donor"]
            left = roots(link["host_index"], host, common)
            right = roots(link["donor_index"], donor, common)
            atom = ("recursive_scalar_handoff", host["api"], host["method"], host["keyword"],
                    tuple(step[0] for step in host["steps"]), donor["scalar_type"])
            for target in sorted(left.keys() & right.keys(), key=repr):
                key = target, atom
                relations[index].setdefault(key, {"target": target, "port": "invocation", "atom": atom,
                                                  "receipt": {"host_root": left[target], "donor_root": right[target],
                                                              "links": []}})
                relations[index][key]["receipt"]["links"].append(link)
    return {i: list(rows.values()) for i, rows in relations.items()}
