"""Link a routed schema input and independently asserted raw encoder framing."""

import json
from collections import defaultdict
from pathlib import PurePosixPath

from eviweave.directed_index import _grammar
from eviweave.go_fixture_bindings import _children, _span
from eviweave.js_public_identity import _imports, _reference
from eviweave.material_behavior import original_coordinates
from eviweave.program_bindings import JavaScriptBindings
from eviweave.recursive_schema_witness import Nonliteral, literal
from eviweave.regions import _decode_literal

from .context_order import CapturedModules, ModuleState, _ordinary_nodes
from .event_handoff import Program, _field, _member


def _unwrap(node):
    while node is not None and node.type in {"as_expression", "parenthesized_expression", "yield_expression"}:
        node = _children(node)[0]
    return node


class WireModules(CapturedModules):
    def exports(self, path):
        cached = path in self.parsed
        result = super().exports(path)
        if cached:
            return result
        from eviweave.anchors import _parser

        source = self.sources[path]
        raw = source["text"].encode()
        root = _parser(_grammar(path)).parse(raw).root_node
        for node in _children(root):
            if node.type != "export_statement":
                continue
            declaration = _field(node, "declaration")
            if declaration is None or declaration.type != "lexical_declaration" or declaration.children[0].type != "const":
                continue
            for item in _children(declaration):
                if item.type != "variable_declarator":
                    continue
                name, value = _field(item, "name"), _unwrap(_field(item, "value"))
                if value is None or value.has_error or value.type not in {"arrow_function", "call_expression"}:
                    continue
                if name.type == "identifier":
                    result.setdefault(name.text.decode(), ("declaration", *_span(item)))
                elif name.type == "object_pattern":
                    for member in _children(name):
                        if member.type == "shorthand_property_identifier_pattern":
                            result.setdefault(member.text.decode(), ("declaration", *_span(item)))
        return result


def _symbol(raw, node, imports, index, path, key):
    root, members = _reference(raw, node)
    if root is None or root.type != "identifier":
        return None
    name = root.text.decode()
    if not key(root) or name not in imports:
        return None
    module, public = imports[name]
    return index.declaration(index.module(path, module), [*public, *members])


def _string(test, node):
    if node.type not in {"string", "template_string"}:
        return None
    v, _, _, problem = _decode_literal(test.raw, node, test.suffix)
    return None if problem is not None else v.decode()


def _frames(text):
    """Parse literal frames with one JSON-valued line and any additional simple fields."""
    if not text or not text.endswith("\n\n"):
        return ()
    frames = []
    for frame in text[:-2].split("\n\n"):
        fields, data = {}, []
        for line in frame.split("\n"):
            key, sep, value = line.partition(": ")
            if not sep or key in fields:
                return ()
            fields[key] = value
            try:
                obj = json.loads(value)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                data.append((key, obj))
        if len(data) != 1:
            return ()
        key, payload = data[0]
        frames.append((key, payload, {k: v for k, v in fields.items() if k != key}))
    return frames


def _route_candidates(test, calls, resolve, classes, route):
    for endpoint_call in calls:
        arguments = _children(_field(endpoint_call, "arguments"))
        strings = {_string(test, argument) for argument in arguments}
        if route not in strings:
            continue
        constructor = resolve(_field(endpoint_call, "function"))
        if constructor is None:
            continue
        labels = strings - {route, None}
        for slot, argument in enumerate(arguments):
            value = test.initializer(argument) if argument.type == "identifier" else argument
            alternatives = _unwrap(value)
            if alternatives is None or alternatives.type != "call_expression":
                continue
            combine = resolve(_field(alternatives, "function"))
            if combine is None:
                continue
            variants = _children(_field(alternatives, "arguments"))
            if len(variants) < 2 or any(v.type != "identifier" or test.key(v) not in classes for v in variants):
                continue
            yield endpoint_call, constructor, labels, slot, argument, combine, variants


def _registered_handlers(test, calls, labels):
    for registration in calls:
        args = _children(_field(registration, "arguments"))
        if not any(_string(test, arg) in labels for arg in args):
            continue
        callbacks = [arg for arg in args if arg.type in {"arrow_function", "function_expression"}]
        if len(callbacks) == 1:
            yield registration, callbacks[0]


def _profile(program, state):
    observers, encoders = [], []
    test = Program(program)
    if test.root.has_error:
        return observers, encoders
    imports = _imports(test.raw, test.root)
    def resolve(node):
        return _symbol(test.raw, node, imports, state.index, program["path"],
                       lambda n: test.key(n)[:-1] == test.bindings.file and not test.writes[test.key(n)])

    cls = {test.key(_field(n, "name")): n for n in test.nodes if n.type == "class_declaration"}
    calls = [n for n in test.nodes if n.type == "call_expression"]

    for check in calls:
        member = _member(check)
        if member is None or member[1] not in {"strictEqual", "equal", "equals", "toEqual"}:
            continue
        assertion = member[0]
        if (assertion.type != "identifier" or assertion.text.decode() not in imports
                or test.key(assertion)[:-1] != test.bindings.file):
            continue
        args = _children(_field(check, "arguments"))
        if len(args) != 2:
            continue
        obs, expected = args
        frames = _frames(_string(test, expected))
        if not frames:
            continue
        read = _unwrap(obs)
        if read.type == "call_expression":
            fn = _field(read, "function")
            creation = _unwrap(test.initializer(fn)) if fn.type == "identifier" else None
            if len(frames) != 1 or frames[0][2] or creation is None or creation.type != "call_expression":
                continue
            origin = resolve(_field(creation, "function"))
            inputs = _children(_field(creation, "arguments"))
            if origin is None or len(inputs) != 1 or inputs[0].type != "call_expression":
                continue
            values = _children(_field(read, "arguments"))
            if len(values) != 1:
                continue
            try:
                supplied = literal(values[0], test.raw, test.suffix)
            except Nonliteral:
                continue
            if supplied != frames[0][1]:
                continue
            schema = resolve(_field(inputs[0], "function"))
            if schema is not None:
                encoders.append({"source": program["source"], "constructor": origin, "schema_builder": schema,
                                 "call": test.location(creation), "schema": test.location(inputs[0]),
                                 "wire": test.location(expected), "read": test.location(read), "data_key": frames[0][0]})
            continue
        if read.type != "member_expression":
            continue
        response = _field(read, "object")
        expected_tags = {value for _, payload, fields in frames for value in fields.values()
                         if value in payload.values()}
        request = _unwrap(test.initializer(response)) if response.type == "identifier" else None
        if len(expected_tags) < 2 or request is None or request.type != "call_expression":
            continue
        routes = {_string(test, arg) for arg in _children(_field(request, "arguments"))} - {None}
        if len(routes) != 1 or resolve(_field(request, "function")) is None:
            continue
        route, = routes
        factory_modules = {decl[0] for call in calls if (decl := resolve(_field(call, "function"))) is not None}
        for possible, endpoint, labels, slot, argument, combine, branch_values in _route_candidates(
            test, calls, resolve, cls, route
        ):
            for registration, callback in _registered_handlers(test, calls, labels):
                producer = _unwrap(_field(callback, "body"))
                if producer.type != "call_expression" or resolve(_field(producer, "function")) is None:
                    continue
                for value in _children(_field(producer, "arguments")):
                    if value.type != "new_expression":
                        continue
                    instance = _field(value, "constructor")
                    owns = next((item for item in branch_values if item.type == instance.type
                                 and test.key(item) == test.key(instance)), None)
                    if owns is None:
                        continue
                    klass = cls[test.key(owns)]
                    heritage = next((n for n in _children(klass) if n.type == "class_heritage"), None)
                    if heritage is None:
                        continue
                    ext = _field(_children(heritage)[0], "value")
                    if ext is None or ext.type != "call_expression":
                        continue
                    tags = {_string(test, arg) for arg in _children(_field(ext, "arguments"))} & expected_tags
                    if len(tags) != 1:
                        continue
                    tag, = tags
                    observations = {
                        "endpoint_call": test.location(possible), "schema_argument": test.location(argument),
                        "individual_class": test.location(klass), "individual_value": test.location(value),
                        "handler_registration": test.location(registration), "request": test.location(request),
                        "wire_reader": test.location(read), "wire_check": test.location(check),
                    }
                    if None not in observations.values():
                        observers.append({"source": program["source"], "constructor": endpoint,
                                          "combinator": combine, "class_tag": tag, "schema_slot_index": slot,
                                          "modules": sorted(factory_modules), "data_key": frames[0][0], **observations})
    return observers, [e for e in encoders if all(e[key] is not None for key in ("call", "schema", "wire", "read"))]


def _definition(state, declaration):
    path, _, span = declaration
    source, raw, _, bindings, imports, nodes, _ = state.file(path)
    found = next((node for node in nodes if _span(node) == span and node.type in {
        "function_declaration", "variable_declarator"
    }), None)
    if found is None:
        return None
    function = _unwrap(_field(found, "value")) if found.type == "variable_declarator" else found
    if function is not None and not function.has_error:
        return source, raw, bindings, imports, function
    return None


def _params(function):
    parameters = _field(function, "parameters")
    if parameters is None:
        parameter = _field(function, "parameter")
        return [parameter] if parameter is not None else []
    return [_field(node, "pattern") or node for node in _children(parameters)]


def _input_slots(fn, bindings):
    """Map straight parameters and one immutable rest-array indexing binding."""
    params = _params(fn)
    direct, indexed = {}, {}
    for i, param in enumerate(params):
        if param.type == "identifier":
            direct[bindings.key(param.text.decode(), param)] = i
        elif param.type == "rest_pattern":
            names = _children(param)
            if len(names) == 1 and names[0].type == "identifier":
                name, = names
                indexed[bindings.key(name.text.decode(), name)] = i
    body = _field(fn, "body")
    for n in _children(body):
        if n.type != "lexical_declaration" or n.children[0].type != "const":
            continue
        for item in _children(n):
            if item.type != "variable_declarator":
                continue
            alias, val = _field(item, "name"), _field(item, "value")
            if alias.type != "identifier" or val is None or val.type != "subscript_expression":
                continue
            base, index = _field(val, "object"), _field(val, "index")
            if base.type == "identifier" and index.type == "number" and index.text.isdigit():
                key = bindings.key(base.text.decode(), base)
                if key in indexed:
                    direct[bindings.key(alias.text.decode(), alias)] = indexed[key] + int(index.text)
    return direct


def _field_provider(state, endpoint, field):
    definition = _definition(state, endpoint)
    if definition is None:
        return None
    src, _, bindings, _, fn = definition
    if fn is None or fn.type not in JavaScriptBindings.FUNCTIONS:
        return None
    formals = _input_slots(fn, bindings)
    for statement in _children(_field(fn, "body")):
        if statement.type != "return_statement":
            continue
        returned = _unwrap(_children(statement)[0])
        if returned.type != "call_expression":
            continue
        args = _children(_field(returned, "arguments"))
        if len(args) != 1 or args[0].type != "object":
            continue
        maker = _field(returned, "function")
        _, _, _, _, _, _, names = state.file(endpoint[0])
        if maker.type != "identifier":
            continue
        provider = names.get(bindings.key(maker.text.decode(), maker))
        if provider is None:
            # A lexical arrow-implemented record factory is also a named provider.
            _, _, _, _, _, nodes, _ = state.file(endpoint[0])
            maker_key = bindings.key(maker.text.decode(), maker)
            declarations = [n for n in nodes if n.type == "variable_declarator"
                            and (name := _field(n, "name")).type == "identifier"
                            and bindings.key(name.text.decode(), name) == maker_key]
            if len(declarations) != 1:
                continue
            provider = (endpoint[0], maker.text.decode(), _span(declarations[0]))
        maker_definition = _definition(state, provider)
        if maker_definition is None:
            continue
        _, _, maker_bindings, _, builder = maker_definition
        if builder is None or builder.type != "arrow_function":
            continue
        body = _unwrap(_field(builder, "body"))
        if body.type != "call_expression" or _field(body, "function").text != b"Object.assign":
            continue
        slots = _params(builder)
        supplied = _children(_field(body, "arguments"))
        if (len(slots) != 1 or not supplied or supplied[-1].type != "identifier"
                or maker_bindings.key(supplied[-1].text.decode(), supplied[-1])
                != maker_bindings.key(slots[0].text.decode(), slots[0])):
            continue
        for pair in _children(args[0]):
            if pair.type != "pair" or _field(pair, "key").text.decode() != field:
                continue
            val = _field(pair, "value")
            indexes = {formals[k] for n in _ordinary_nodes(val) if n.type == "identifier"
                       and (k := bindings.key(n.text.decode(), n)) in formals}
            if len(indexes) == 1:
                return {"path": endpoint[0], "sha256": src["sha256"], "field": field,
                        "argument_index": indexes.pop(), "field_range": _span(pair), "record_factory": provider}
    return None


def _consumer_fields(state, host, encoder):
    """Find the encoder call whose actual argument is a field of the endpoint type."""
    for path in host["modules"]:
        if _grammar(path) not in {".ts", ".tsx"}:
            continue
        source, raw, _, bindings, imports, nodes, _ = state.file(path)
        def referenced(name, bindings=bindings):
            return bindings.key(name.text.decode(), name)[:-1] == bindings.file

        for call in nodes:
            if call.type != "call_expression" or call.has_error:
                continue
            value = _symbol(raw, _field(call, "function"), imports, state.index, path, referenced)
            if value != encoder:
                continue
            args = _children(_field(call, "arguments"))
            arg = _unwrap(args[0]) if len(args) == 1 else None
            if arg is None or arg.type != "member_expression":
                continue
            receiver = _field(arg, "object")
            if receiver.type != "identifier":
                continue
            scope = call.parent
            while scope is not None and scope.type not in JavaScriptBindings.FUNCTIONS:
                scope = scope.parent
            if scope is None or _field(scope, "parameters") is None:
                continue
            for formal in _children(_field(scope, "parameters")):
                name, kind = _field(formal, "pattern"), _field(formal, "type")
                if name is None or name.type != "identifier" or kind is None:
                    continue
                if bindings.key(name.text.decode(), name) != bindings.key(receiver.text.decode(), receiver):
                    continue
                nominal = kind.text.decode().removeprefix(":").strip().split(".")[0]
                if nominal not in imports:
                    continue
                package, _ = imports[nominal]
                if state.index.module(path, package) != host["constructor"][0]:
                    continue
                yield {"source": path, "sha256": source["sha256"], "encoder_range": _span(call),
                       "argument_range": _span(arg), "endpoint_type_range": _span(kind),
                       "field": _field(arg, "property").text.decode()}


def _fallback(state, encoder):
    """Find an exact input-dependent emptiness guard that forwards to a default encoder."""
    definition = _definition(state, encoder)
    if definition is None:
        return None
    record, _, bindings, _, fn = definition
    if fn is None or fn.type not in JavaScriptBindings.FUNCTIONS:
        return None
    formals = _params(fn)
    if len(formals) != 1 or formals[0].type != "identifier":
        return None
    formal, = formals
    key = bindings.key(formal.text.decode(), formal)
    for statement in _children(_field(fn, "body")):
        if statement.type != "if_statement":
            continue
        guard = _unwrap(_field(statement, "condition"))
        if guard.type != "binary_expression" or _field(guard, "operator").text not in {b"===", b"=="}:
            continue
        left, right = _field(guard, "left"), _field(guard, "right")
        if left.type != "member_expression" or right.text != b"0":
            continue
        predicate = _field(left, "object")
        if predicate.type != "call_expression" or not any(
            node.type == "identifier" and bindings.key(node.text.decode(), node) == key
            for node in _ordinary_nodes(predicate)
        ):
            continue
        consequence = _field(statement, "consequence")
        if consequence.type == "statement_block":
            nodes = _children(consequence)
            consequence = nodes[0] if len(nodes) == 1 else consequence
        if consequence.type != "return_statement":
            continue
        call = _unwrap(_children(consequence)[0])
        if call.type != "call_expression":
            continue
        actual = _children(_field(call, "arguments"))
        if (len(actual) == 1 and actual[0].type == "identifier"
                and bindings.key(actual[0].text.decode(), actual[0]) == key):
            return {"source": encoder[0], "sha256": record["sha256"],
                    "condition_range": _span(guard), "fallback_range": _span(call)}
    return None


def _package_config(sources, submitted):
    metadata = []
    for s in sources.values():
        path = PurePosixPath(s["path"])
        if path.name != "package.json" or submitted.get(str(path)) != s["sha256"]:
            continue
        try:
            package = json.loads(s["text"])
        except json.JSONDecodeError:
            continue
        exports = package.get("exports")
        entry = exports.get(".") if isinstance(exports, dict) else exports
        if (isinstance(entry, str) and entry.endswith((".ts", ".tsx")) and not entry.endswith(".d.ts")
                and str(path.parent / entry) in submitted):
            metadata.append(s)
    return metadata


def wire_links(programs, pairs, sources, submitted, report):
    """Use the existing qualified pairs and retain exact route and branch receipts."""
    eligible = {p for row in pairs for p in (row["a"], row["b"])}
    state = ModuleState(sources, submitted)
    state.index = WireModules(sources, submitted, _package_config(sources, submitted))
    profiles = {i: _profile(p, state) for i, p in enumerate(programs)
                if (i in eligible and _grammar(p["path"]) in {".ts", ".tsx"} and "\\n\\n" in p["text"])}
    report["host_profiles"] = len({i for i, (hosts, _) in profiles.items() if hosts})
    report["encoder_profiles"] = len({i for i, (_, encoders) in profiles.items() if encoders})
    pairs_considered, links = [], defaultdict(list)
    cache = {}
    for index, pair in enumerate(pairs):
        for h, d in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            for a in profiles.get(h, ((), ()))[0]:
                for b in profiles.get(d, ((), ()))[1]:
                    if a["data_key"] != b["data_key"]:
                        continue
                    pairs_considered.append(index)
                    key = a["constructor"], b["constructor"], tuple(a["modules"]), a["schema_slot_index"]
                    if key not in cache:
                        fallback = _fallback(state, b["constructor"])
                        if fallback is None:
                            cache[key] = ()
                        else:
                            cache[key] = [
                                {"schema_slot": slot, "encoder_argument": field, "fallback": fallback}
                                for field in _consumer_fields(state, a, b["constructor"])
                                if (slot := _field_provider(state, a["constructor"], field["field"])) is not None
                                and slot["argument_index"] == a["schema_slot_index"]
                            ]
                    for proof in cache[key]:
                        links[index].append({"host_index": h, "donor_index": d, "host": a, "donor": b, **proof})
    report["paired_observations"] = len(set(pairs_considered))
    return dict(links)


def ranking_relations(programs, projection, links):
    """Anchor the cross-operation handoff to the existing endpoint call target."""
    result = defaultdict(dict)
    for index, facts in links.items():
        for link in facts:
            h, d = link["host_index"], link["donor_index"]
            rows = {}
            for label, endpoint, needle in (("host", h, link["host"]["endpoint_call"]), ("donor", d, link["donor"]["call"])):
                roots = []
                for alternatives in projection["programs"][endpoint].values():
                    for row in alternatives:
                        if "invocation" not in {k for k, _ in row["ports"]}:
                            continue
                        for span in row["receipt"]["operation_ranges"]:
                            loc = original_coordinates(programs[endpoint]["ranges"], span)
                            if loc["status"] == "one_original_interval" and tuple(loc["source_ranges"][0]) == needle:
                                roots.append(row)
                rows[label] = roots
            if not rows["donor"]:
                continue
            for root in rows["host"]:
                for target in root["targets"]:
                    atom = ("routed_schema_frame", link["host"]["constructor"], link["donor"]["constructor"],
                            link["schema_slot"]["field"], link["schema_slot"]["argument_index"], link["host"]["data_key"])
                    result[index].setdefault((target, atom), {
                        "target": target, "port": "invocation", "atom": atom,
                        "receipt": {**link, "host_root": root["receipt"], "encoder_root": rows["donor"][0]["receipt"]},
                    })
    return {i: list(rows.values()) for i, rows in result.items()}
