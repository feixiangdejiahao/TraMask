"""Use a recorded wrapper lifetime across a module-state transition as an order witness."""

from collections import defaultdict
from posixpath import dirname, join, normpath

from eviweave.anchors import _parser
from eviweave.directed_index import _grammar
from eviweave.go_fixture_bindings import _children, _nodes
from eviweave.js_public_identity import ModuleIndex, _imports
from eviweave.material_behavior import original_coordinates
from eviweave.program_bindings import JavaScriptBindings

from .event_handoff import Program, _field, _member, _statement


class CapturedModules(ModuleIndex):
    """Resolve an explicit relative path or one captured TypeScript/JS entry point."""

    def relative(self, path, spelling):
        resolved = super().relative(path, spelling)
        if resolved is not None:
            return resolved
        base = normpath(join(dirname(path), spelling))
        items = [(base + ext) for ext in (".ts", ".js", ".tsx", ".jsx")]
        items += [join(base, "index" + ext) for ext in (".ts", ".js", ".tsx", ".jsx")]
        found = [name for name in items if name in self.sources]
        return found[0] if len(found) == 1 else None


def _ordinary_nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        if node != root and node.type in JavaScriptBindings.FUNCTIONS:
            continue
        yield node
        pending.extend(reversed(_children(node)))


class ModuleState:
    """Direct-call source evidence for reads and writes of module lexical cells."""

    def __init__(self, sources, submitted):
        self.index = CapturedModules(sources, submitted, ())
        self.files, self.effects, self.reach = {}, {}, {}

    def file(self, path):
        if path not in self.files:
            src = self.index.sources[path]
            raw = src["text"].encode()
            root = _parser(_grammar(path)).parse(raw).root_node
            bindings = JavaScriptBindings(raw, root)
            imports = _imports(raw, root)
            nodes = tuple(_nodes(root))
            declared = {}
            for node in nodes:
                if node.type != "function_declaration":
                    continue
                name = _field(node, "name")
                if name is not None:
                    declared[bindings.key(name.text.decode(), name)] = (path, name.text.decode(),
                                                                   (node.start_byte, node.end_byte))
            self.files[path] = src, raw, root, bindings, imports, nodes, declared
        return self.files[path]

    def direct_effects(self, definition):
        if definition in self.effects:
            return self.effects[definition]
        path, _, bounds = definition
        src, _, root, bindings, imports, nodes, declared = self.file(path)
        reads, writes, edges = [], [], []
        candidate = next((node for node in nodes if (node.start_byte, node.end_byte) == bounds
                          and node.type in {"function_declaration", "variable_declarator"}), None)
        if candidate is not None and not root.has_error:
            function = _field(candidate, "value") if candidate.type == "variable_declarator" else candidate
            body = _field(function, "body")
            for node in _ordinary_nodes(body):
                if node.type == "call_expression":
                    fn = _field(node, "function")
                    if fn.type != "identifier":
                        continue
                    name = fn.text.decode()
                    token = bindings.key(name, fn)
                    target = declared.get(token)
                    if target is None and token[:-1] == bindings.file and name in imports:
                        spelling, public = imports[name]
                        owner = self.index.module(path, spelling)
                        target = self.index.declaration(owner, public)
                    if target is not None:
                        edges.append((target, (node.start_byte, node.end_byte)))
                elif node.type in {"assignment_expression", "return_statement"}:
                    leaf = _field(node, "left") if node.type == "assignment_expression" else (
                        _children(node)[0] if len(_children(node)) == 1 else None)
                    if leaf is None or leaf.type != "identifier":
                        continue
                    name = leaf.text.decode()
                    if not bindings.bound(name, leaf) or bindings.key(name, leaf)[:-1] != bindings.file:
                        continue
                    receipt = {"path": path, "sha256": src["sha256"], "range": (node.start_byte, node.end_byte)}
                    table = writes if node.type == "assignment_expression" else reads
                    table.append(((path, name), receipt))
        self.effects[definition] = reads, writes, edges
        return self.effects[definition]

    def footprint(self, endpoint):
        if endpoint not in self.reach:
            pending = [(endpoint, ())]
            seen = set()
            reads, writes = defaultdict(list), defaultdict(list)
            while pending:
                declaration, route = pending.pop()
                if declaration in seen:
                    continue
                seen.add(declaration)
                source_reads, source_writes, outgoing = self.direct_effects(declaration)
                for rows, into in ((source_reads, reads), (source_writes, writes)):
                    for cell, occurrence in rows:
                        into[cell].append({**occurrence, "calls": route})
                pending.extend((other, (*route, (declaration[0], call))) for other, call in reversed(outgoing))
            self.reach[endpoint] = reads, writes
        return self.reach[endpoint]


def _local_import(test, imports, context, node):
    if node.type != "identifier" or test.key(node)[:-1] != test.bindings.file:
        return None
    name = node.text.decode()
    if name not in imports:
        return None
    module, symbols = imports[name]
    if not module.startswith(".") or len(symbols) != 1:
        return None
    if context is None:
        owner = normpath(join(dirname(test.material["path"]), module))
        return owner, (owner, symbols[0])
    owner = context.index.relative(test.material["path"], module)
    api = context.index.declaration(owner, symbols)
    if api is not None:
        return owner, api
    return None


def _observers(test, key, start, *, include_logs=False):
    """Recover the consumed member, including observations via an immutable local."""
    for observer, statement, origin in test.observations():
        if not include_logs and origin == "console.log":
            continue
        if statement.parent.id != start.parent.id or statement.start_byte < start.end_byte:
            continue
        for part in _ordinary_nodes(observer):
            member = part if part.type == "member_expression" else None
            if part.type == "identifier":
                value = test.initializer(part)
                if value is not None and start.end_byte < value.start_byte < statement.start_byte:
                    member = _field(value, "function") if value.type == "call_expression" else value
            if member is None or member.type != "member_expression":
                continue
            receiver = _field(member, "object")
            if receiver.type == "identifier" and test.key(receiver) == key:
                yield _field(member, "property").text.decode(), member, observer, origin
                break


def _program_orders(material, context, *, test=None, include_logs=False):
    """Index only direct statements in one real closed block."""
    if test is None:
        test = Program(material)
    if test.root.has_error:
        return [], []
    imports = _imports(test.raw, test.root, values_only=True)
    factory, invocation, members = defaultdict(list), defaultdict(list), defaultdict(list)
    for node in test.nodes:
        if node.type != "call_expression" or (statement := _statement(node)) is None:
            continue
        head = _field(node, "function")
        origin = _local_import(test, imports, context, head)
        if origin is not None:
            if node.parent.type == "variable_declarator":
                name = _field(node.parent, "name")
                if name.type == "identifier" and node.parent.parent.children[0].type == "const":
                    factory[statement.parent.id].append((node, statement, origin, test.key(name, declaration=True)))
            elif node.parent == statement:
                invocation[statement.parent.id].append((node, statement, origin))
        if node.parent == statement:
            member = _member(node)
            if member is not None and member[0].type == "identifier":
                family = test.key(member[0]), member[1]
                members[statement.parent.id].append((node, statement, family))
    observers, carriers = [], []
    for block, creations in factory.items():
        for create, declaration, (namespace, constructor), key in creations:
            for transition, action, (transition_namespace, operation) in invocation[block]:
                if transition_namespace != namespace or constructor == operation:
                    continue
                evidence = []
                if context is not None:
                    reads, _ = context.footprint(constructor)
                    _, writes = context.footprint(operation)
                    cells = reads.keys() & writes.keys()
                    if not cells:
                        continue
                    evidence = [{"cell": cell, "reads": reads[cell], "writes": writes[cell]} for cell in sorted(cells)]
                common = {
                    "source": material["source"], "constructor": constructor, "transition": operation,
                    "create_range": test.location(create), "transition_range": test.location(transition),
                    "context_cells": evidence,
                }
                if None in (common["create_range"], common["transition_range"]):
                    continue
                direct = [(node, statement, method) for node, statement, (binding, method) in members[block]
                          if binding == key]
                for call, statement, method in direct:
                    if statement.start_byte < max(action.end_byte, declaration.end_byte):
                        continue
                    mount_range = test.location(call)
                    if mount_range is None:
                        continue
                    site = {**common, "receiver_action": method, "receiver_action_range": mount_range}
                    if action.end_byte <= declaration.start_byte:
                        if any(action.end_byte <= later.start_byte < statement.start_byte
                               and later_origin == (transition_namespace, operation)
                               for _, later, later_origin in invocation[block]):
                            continue
                        values = _children(_field(transition, "arguments"))
                        if len(values) != 1 or values[0].type != "object" or not _children(values[0]):
                            continue
                        for field, read, assertion, origin in _observers(test, key, statement, include_logs=include_logs):
                            spans = {"read": test.location(read), "assertion": test.location(assertion)}
                            if field != method and None not in spans.values():
                                observers.append({**site, "field": field, **spans, "observation_origin": origin})
                    elif declaration.end_byte <= action.start_byte:
                        repeated = any(another_origin == (namespace, operation)
                                       and statement.end_byte <= another_stmt.start_byte < after_stmt.start_byte
                                       and after_method == method
                                       for _, another_stmt, another_origin in invocation[block]
                                       for _, after_stmt, after_method in direct)
                        if repeated and not any(declaration.end_byte <= earlier.start_byte < statement.start_byte
                                                for _, earlier, _ in direct):
                            carriers.append(site)
    return observers, carriers


def order_links(programs, pairs, sources, submitted):
    eligible = {index for pair in pairs for index in (pair["a"], pair["b"])}
    context = ModuleState(sources, submitted)
    profiles = {i: _program_orders(p, context) for i, p in enumerate(programs)
                if i in eligible and _grammar(p["path"]) in {".ts", ".tsx"}}
    result = defaultdict(list)
    fields = ("constructor", "transition", "receiver_action")
    for index, pair in enumerate(pairs):
        for a, b in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            for host in profiles.get(a, ((), ()))[0]:
                for donor in profiles.get(b, ((), ()))[1]:
                    if all(host[key] == donor[key] for key in fields):
                        result[index].append({"host_index": a, "donor_index": b, "host": host, "donor": donor})
    return dict(result)


def ranking_relations(programs, pairs, projection, links):
    """Credit the relation on the existing target of both transition or constructor occurrences."""
    result = defaultdict(dict)
    for index, rows in links.items():
        for link in rows:
            host, donor = link["host"], link["donor"]
            for role in ("transition", "create"):
                roots = []
                for side, evidence in (("host", host), ("donor", donor)):
                    endpoint = link[side + "_index"]
                    program = programs[endpoint]
                    by_target = {}
                    for name in pairs[index]["common"]:
                        for projected in projection["programs"][endpoint].get(name, ()):
                            if "invocation" not in {port for port, _ in projected["ports"]}:
                                continue
                            receipt = projected["receipt"]
                            for span in receipt["operation_ranges"]:
                                location = original_coordinates(program["ranges"], span)
                                if (location["status"] == "one_original_interval"
                                        and tuple(location["source_ranges"][0]) == evidence[role + "_range"]):
                                    by_target.update((t, receipt) for t in projected["targets"])
                    roots.append(by_target)
                atom = ("shared_state_wrapper_order", host["constructor"], host["transition"],
                        host["receiver_action"], host["field"])
                for target in sorted(roots[0].keys() & roots[1].keys(), key=repr):
                    result[index].setdefault((target, atom), {
                        "target": target, "port": "invocation", "atom": atom,
                        "receipt": {**link, "host_root": roots[0][target], "donor_root": roots[1][target]},
                    })
    return {i: list(rows.values()) for i, rows in result.items()}
