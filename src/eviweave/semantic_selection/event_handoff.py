"""Static nomination receipts for submitted CommonJS event observations and input contrasts."""

from collections import defaultdict
from functools import cached_property
from pathlib import PurePosixPath
from posixpath import dirname, join, normpath

from eviweave.anchors import _js_registration_call, _parser
from eviweave.directed_index import _aliases, _grammar
from eviweave.go_fixture_bindings import _children, _nodes, _span
from eviweave.material_behavior import original_coordinates
from eviweave.program_bindings import JavaScriptBindings
from eviweave.regions import _decode_literal

from .event_uses import (
    BINDING_WRITES,
    _assertion_origin,
    _field,
    _member,
    _statement,
    event_uses,
)

SCALARS = {"true", "false", "number", "string", "null"}


def _name(node):
    return node.text.decode()


def _parameters(function):
    params = _field(function, "parameters")
    if params is None:
        return []
    names = [_field(node, "pattern") for node in _children(params)]
    return names if all(n is not None and n.type == "identifier" for n in names) else []


def _literal(raw, node, suffix):
    value, _, _, reason = _decode_literal(raw, node, suffix)
    return value.decode() if reason is None else None


class Program:
    """Original source coordinates and local bindings in one closed program."""

    def __init__(self, material, *, root=None):
        self.material = material
        self.raw = material["text"].encode()
        self.suffix = PurePosixPath(material["path"]).suffix
        self.root = root if root is not None else _parser(_grammar(material["path"])).parse(self.raw).root_node
        self.bindings = JavaScriptBindings(self.raw, self.root)
        self.nodes = tuple(_nodes(self.root))
        self.declarations, self.functions, self.writes = (defaultdict(list) for _ in range(3))
        for node in self.nodes:
            if node.type in {"variable_declarator", "function_declaration"}:
                name = _field(node, "name")
                if name is not None and name.type == "identifier":
                    if node.type == "variable_declarator":
                        self.declarations[self.key(name, declaration=True)].append(node)
                    else:
                        self.functions[self.key(name)].append(node)
            elif node.type in BINDING_WRITES:
                for key in self.bindings.written_keys(_field(node, "left") or _field(node, "argument")):
                    self.writes[key].append(node)

    def key(self, node, *, declaration=False):
        return self.bindings.key(_name(node), node, declaration=declaration)

    def location(self, node):
        if node.start_byte == node.end_byte:
            return None
        mapping = original_coordinates(self.material["ranges"], _span(node))
        return (tuple(mapping["source_ranges"][0])
                if mapping["status"] == "one_original_interval" else None)

    @cached_property
    def locations(self):
        return {location: node for node in self.nodes if (location := self.location(node)) is not None}

    def initializer(self, name, *, until=None):
        key = self.key(name)
        rows = self.declarations[key]
        stop = name.start_byte if until is None else until
        if len(rows) == 1 and rows[0].end_byte <= name.start_byte and not any(
            rows[0].end_byte <= write.start_byte < stop for write in self.writes[key]
        ):
            return _field(rows[0], "value")
        return None

    def provider(self, name):
        key = self.key(name)
        declarations = self.functions[key]
        if len(declarations) == 1 and not self.writes[key]:
            location = self.location(declarations[0])
            if location is not None:
                return self.material["source"], location
        return None

    def constructor(self, setup, modules):
        name = _field(setup, "constructor")
        if name.type != "identifier":
            return None
        origin = self.initializer(name)
        if origin is None or origin.type != "call_expression":
            return None
        head = _field(origin, "function")
        args = _children(_field(origin, "arguments"))
        if head.text != b"require" or self.bindings.bound("require", head) or len(args) != 1 or args[0].type != "string":
            return None
        module = _literal(self.raw, args[0], self.suffix)
        if not module or not module.startswith(("./", "../")):
            return None
        path = normpath(join(dirname(self.material["path"]), module))
        paths = [p for p in (path, path + ".js") if p in modules]
        return modules[paths[0]] if len(paths) == 1 else None

    def shape(self, node, *, resolve=False):
        """Record literal, fixture-helper, object, or unchanged lexical input shape."""
        if node.type in SCALARS:
            value = _literal(self.raw, node, self.suffix) if node.type == "string" else _name(node)
            return ("literal", node.type, value) if value is not None else None
        if node.type == "identifier":
            if resolve:
                initial = self.initializer(node)
                if initial is not None:
                    return self.shape(initial)
            key = self.key(node)
            if len(self.declarations[key]) == 1:
                where = self.location(self.declarations[key][0])
                if where is not None:
                    return ("binding", self.material["source"], where)
        elif node.type == "object":
            fields = {}
            for pair in _children(node):
                if pair.type != "pair" or _field(pair, "key").type != "property_identifier":
                    return None
                key = _name(_field(pair, "key"))
                value = self.shape(_field(pair, "value"))
                if key in fields or value is None:
                    return None
                fields[key] = value
            return ("object", tuple(sorted(fields.items())))
        elif node.type == "call_expression":
            name = _field(node, "function")
            provider = self.provider(name) if name.type == "identifier" else None
            arguments = tuple(self.shape(arg) for arg in _children(_field(node, "arguments")))
            if provider is not None and None not in arguments:
                return ("call", provider, arguments)
        return None

    def site(self, call, modules, *, through=None):
        member = _member(call)
        if member is None or member[0].type != "identifier":
            return None
        receiver, method = member
        setup = self.initializer(receiver, until=through)
        if setup is None or setup.type != "new_expression":
            return None
        setup_statement = _statement(setup)
        if setup_statement is None or setup_statement.parent != _statement(call).parent:
            return None
        constructor = self.constructor(setup, modules)
        options = tuple(self.shape(arg) for arg in _children(_field(setup, "arguments")))
        payload = tuple(self.shape(arg, resolve=True) for arg in _children(_field(call, "arguments")))
        positions = {"setup_range": self.location(setup), "trigger_range": self.location(call)}
        if constructor is None or None in options or None in positions.values():
            return None
        return {"source": self.material["source"], "constructor": constructor, "method": method,
                "options": options, "payload": payload, **positions}

    def observations(self):
        imports = _aliases([_name(node) for node in self.nodes if node.type == "import_statement"])
        for node in self.nodes:
            if node.type != "call_expression":
                continue
            statement = _statement(node)
            if statement is None:
                continue
            head, members, _ = _js_registration_call(self.raw, node)
            if head.type != "identifier":
                continue
            origin = _assertion_origin(
                self.raw, self.suffix, head, members, self.bindings, self.declarations, self.writes, imports
            )
            if origin is not None:
                yield node, statement, origin

    def assertions(self):
        for node, statement, origin in self.observations():
            if origin != "console.log":
                yield node, statement


def _method_emissions(sid, source):
    """Tie each port to a direct class method and its forwarded parameter positions."""
    raw = source["text"].encode()
    root = _parser(_grammar(source["path"])).parse(raw).root_node
    if root.has_error:
        return {}
    classes = {_name(_field(n, "name")): n for n in _children(root) if n.type == "class_declaration"}
    exports = []
    for statement in _children(root):
        if statement.type != "expression_statement":
            continue
        expression, = _children(statement)
        if expression.type == "assignment_expression" and _field(expression, "left").text == b"module.exports":
            exports.append(_name(_field(expression, "right")))
    if len(exports) != 1 or exports[0] not in classes:
        return {}
    methods = [n for n in _children(_field(classes[exports[0]], "body")) if n.type == "method_definition"]
    if any(_field(method, "name").text == b"emit" for method in methods):
        return {}
    bindings = JavaScriptBindings(raw, root)
    suffix = PurePosixPath(source["path"]).suffix
    result = defaultdict(list)
    for method in methods:
        body = _field(method, "body")
        keys = {bindings.key(_name(p), p): i for i, p in enumerate(_parameters(method))}
        pending = _children(body)
        while pending:
            node = pending.pop()
            if node.type in JavaScriptBindings.FUNCTIONS | {"class_declaration", "class"}:
                continue
            pending.extend(_children(node))
            if node.type != "call_expression":
                continue
            member = _member(node)
            if member is None or member[0].type != "this" or member[1] != "emit":
                continue
            args = _children(_field(node, "arguments"))
            label = _literal(raw, args[0], suffix) if args and args[0].type == "string" else None
            if label is None:
                continue
            positions = []
            for arg in args[1:]:
                key = bindings.key(_name(arg), arg)
                writes = any(key in bindings.written_keys(_field(n, "left") or _field(n, "argument"))
                             for n in _nodes(body) if n.type in BINDING_WRITES)
                positions.append(keys.get(key) if arg.type == "identifier" and not writes else None)
            result[_name(_field(method, "name")), label].append(
                {"source": sid, "method_range": _span(method), "emit_range": _span(node),
                 "argument_ranges": [_span(arg) for arg in args[1:]], "forwarded_parameters": positions})
    return result


def _observations(test, use):
    """Follow inline callback arguments through one pushed object into a field read."""
    if use["write_kind"] != "array_push" or use["observation"] == "console.log":
        return
    callback = test.locations[tuple(use["callback_range"])]
    write = test.locations[tuple(use["write_range"])]
    positions = {test.key(p): i for i, p in enumerate(_parameters(callback))}
    args = _children(_field(write, "arguments"))
    if len(args) != 1 or args[0].type != "object":
        return
    fields = {}
    for pair in _children(args[0]):
        if pair.type != "pair" or _field(pair, "key").type != "property_identifier":
            return
        field, value = _name(_field(pair, "key")), _field(pair, "value")
        if field in fields:
            return
        fields[field] = value
    for span in use["reads"]:
        read = test.locations[tuple(span)]
        if read.type != "member_expression" or _field(read, "object").type != "subscript_expression":
            continue
        item = _field(read, "object")
        field = _name(_field(read, "property"))
        value = fields.get(field)
        if _field(item, "index").type == "number" and value is not None and value.type == "identifier":
            position = positions.get(test.key(value))
            if position is not None:
                yield {"field": field, "read_range": span, "written_value_range": test.location(value),
                       "listener_position": position}


def _option_changes(left, right, path=()):
    """Hold the rest of the setup shape fixed and return explicit scalar leaves."""
    if left == right:
        return []
    if left[0] == right[0] == "literal" and path and path[-1][0] == "field":
        return [(path, left, right)]
    if left[0] == right[0] == "object":
        first, second = dict(left[1]), dict(right[1])
        if first.keys() == second.keys():
            children = [(("field", key), value, second[key]) for key, value in first.items()]
        else:
            return None
    elif (left[0] == right[0] == "call" and left[1] == right[1] and len(left[2]) == len(right[2])):
        children = [(("argument", i), a, b) for i, (a, b) in enumerate(zip(left[2], right[2], strict=True))]
    else:
        return None
    changes = []
    for slot, a, b in children:
        change = _option_changes(a, b, (*path, slot))
        if change is None:
            return None
        changes.extend(change)
    return changes


def _same_payload_route(left, right):
    if left is None or right is None:
        return False
    if left == right:
        return True
    if left[0] == right[0] == "call" and left[1] == right[1] and len(left[2]) == len(right[2]):
        return all(a == b or a[:2] == b[:2] == ("literal", "string")
                   for a, b in zip(left[2], right[2], strict=True))
    return False


def _complementary(host, donor):
    first, second = host["site"], donor["site"]
    if first["constructor"] != second["constructor"] or first["method"] != second["method"]:
        return None
    if len(first["payload"]) != len(second["payload"]):
        return None
    a, b = (("call", site["constructor"], site["options"]) for site in (first, second))
    changes = _option_changes(a, b)
    if not changes or len(changes) != 1:
        return None
    positions = host["emission"]["forwarded_parameters"]
    if not all(position is not None and position < len(first["payload"])
               and _same_payload_route(first["payload"][position], second["payload"][position])
               for position in positions):
        return None
    address, old, new = changes[0]
    return {"option_path": address, "host_value": old, "donor_value": new,
            "matching_arguments": sorted(set(positions)), "host": host, "donor": donor}


def _host_observations(test, modules, emissions, sources):
    report = event_uses(test.material, root=test.root)
    for use in report["uses"]:
        for field in _observations(test, use):
            for trigger in use["triggers"]:
                if trigger["basis"] != "same_receiver_call":
                    continue
                call = test.locations[tuple(trigger["range"])]
                site = test.site(call, modules)
                if site is None or site["setup_range"] != tuple(use["receiver_setup_range"]):
                    continue
                constructor = site["constructor"]
                if constructor not in emissions:
                    emissions[constructor] = _method_emissions(constructor, sources[constructor])
                found = emissions[constructor].get((site["method"], use["event"]), ())
                if len(found) != 1:
                    continue
                emission, = found
                positions = emission["forwarded_parameters"]
                callback_position = field["listener_position"]
                if callback_position >= len(positions) or positions[callback_position] is None:
                    continue
                parameter = positions[callback_position]
                if parameter < len(site["payload"]) and site["payload"][parameter] is not None:
                    yield {"site": site, "listener": use, "emission": emission,
                           "field": {**field, "trigger_position": parameter}}


def _donor_exercises(test, modules, methods):
    observations = defaultdict(list)
    for assertion, statement in test.assertions():
        for node in _nodes(assertion):
            if node.type != "member_expression":
                continue
            receiver = _field(node, "object")
            if receiver.type == "identifier":
                observations[statement.parent.id, test.key(receiver)].append((node, statement))
    for call in test.nodes:
        if call.type != "call_expression":
            continue
        member = _member(call)
        if member is None or member[0].type != "identifier" or member[1] not in methods:
            continue
        statement = _statement(call)
        if statement is None:
            continue
        for observation, later in observations[statement.parent.id, test.key(member[0])]:
            if later.start_byte <= statement.end_byte:
                continue
            site = test.site(call, modules, through=later.start_byte)
            position = test.location(observation)
            if site is not None and position is not None:
                yield {"site": site, "receiver_observation_range": position}
                break


def event_handoffs(programs, pairs, sources, submitted):
    """Return source-linked receipts indexed by the existing qualified pair index.

    This static experiment is limited to submitted source versions and direct
    CommonJS class exports. A relation records fresh syntactic settings and an
    existing, observed payload path. Matching a call to the same local fixture
    helper does not establish equivalent generated arguments. Possible dynamic
    dispatch, helper side effects, trigger guards, delivery and a combined
    observation under the donor configuration remain unverified.
    """
    modules = {source["path"]: sid for sid, source in sources.items()
               if _grammar(source["path"]) in {".ts", ".tsx"}
               and submitted.get(source["path"]) == source["sha256"]}
    eligible = {p for pair in pairs for p in (pair["a"], pair["b"])}
    tests = {i: Program(p) for i, p in enumerate(programs)
             if i in eligible and _grammar(p["path"]) in {".ts", ".tsx"}
             and submitted.get(p["path"]) == p["sha256"]}
    donors, emissions = {}, {}
    hosts = {i: list(_host_observations(test, modules, emissions, sources)) for i, test in tests.items()}
    methods = {host["site"]["method"] for rows in hosts.values() for host in rows}
    if not methods:
        return {}
    answer = {}
    for i, pair in enumerate(pairs):
        matches = []
        for host, donor in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            if not hosts.get(host) or donor not in tests:
                continue
            if donor not in donors:
                donors[donor] = list(_donor_exercises(tests[donor], modules, methods))
            for observed in hosts[host]:
                for alternative in donors[donor]:
                    link = _complementary(observed, alternative)
                    if link is not None:
                        matches.append({"host_index": host, "donor_index": donor, **link})
        if matches:
            answer[i] = matches
    return answer


def ranking_relations(programs, pairs, projection, receipt_index):
    """Attach one constructor invocation cell per verified input alternative."""
    relations = defaultdict(dict)
    for index, links in receipt_index.items():
        for link in links:
            pair = pairs[index]
            ends = []
            for side in ("host", "donor"):
                endpoint = link[side + "_index"]
                setup = link[side]["site"]["setup_range"]
                roots = {}
                for api in pair["common"]:
                    for row in projection["programs"][endpoint].get(api, ()):
                        if "invocation" not in {port for port, _ in row["ports"]}:
                            continue
                        for span in row["receipt"]["operation_ranges"]:
                            coords = original_coordinates(programs[endpoint]["ranges"], span)
                            if coords["status"] == "one_original_interval" and tuple(coords["source_ranges"][0]) == setup:
                                roots.update(((api, target), row["receipt"]) for target in row["targets"])
                ends.append(roots)
            host, donor = ends
            for api, target in host.keys() & donor.keys():
                site = link["host"]["site"]
                atom = ("event_handoff", api, site["method"], link["option_path"], link["host_value"], link["donor_value"])
                if (target, atom) not in relations[index]:
                    relations[index][target, atom] = {
                        "target": target, "port": "invocation", "atom": atom,
                        "receipt": {"host_root": host[api, target], "donor_root": donor[api, target], "links": []},
                    }
                relations[index][target, atom]["receipt"]["links"].append(link)
    return {i: list(rows.values()) for i, rows in relations.items()}
