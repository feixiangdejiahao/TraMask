"""Static EventEmitter-style listener, trigger, and observation receipts."""

from collections import defaultdict
from pathlib import PurePosixPath

from eviweave.anchors import (
    _call_name,
    _js_registration_call,
    _parser,
    source_parse_errors,
)
from eviweave.directed_index import _aliases, _grammar
from eviweave.go_fixture_bindings import _children, _nodes, _span
from eviweave.material_behavior import original_coordinates
from eviweave.program_bindings import JavaScriptBindings
from eviweave.regions import _decode_literal

FUNCTIONS = JavaScriptBindings.FUNCTIONS
LISTENERS = {"on", "once", "addListener", "prependListener", "prependOnceListener"}
DETACH = {"off", "removeListener", "removeAllListeners"}
EMITTER_SETTINGS = {"eventNames", "getMaxListeners", "listenerCount", "listeners", "rawListeners", "setMaxListeners"}
BINDING_WRITES = {"assignment_expression", "augmented_assignment_expression", "update_expression"}
EXPRESSIONS = {"parenthesized_expression", "await_expression"}
STATEMENTS = {"expression_statement", "lexical_declaration", "variable_declaration"}
ASSERTIONS = {"assert", "node:assert", "assert/strict", "node:assert/strict", "chai.assert", "chai.expect",
              "chai.should", "vitest.expect", "@jest/globals.expect"}


def _field(node, name):
    return node.child_by_field_name(name)


def _member(call):
    callee = _field(call, "function")
    if callee.type != "member_expression":
        return None
    return _field(callee, "object"), _field(callee, "property").text.decode()


def _statement(node):
    """Find a direct statement without following nested arguments or branches."""
    while node.parent is not None:
        parent = node.parent
        if parent.type in {"program", "statement_block"}:
            return node if node.type in STATEMENTS else None
        if parent.type not in EXPRESSIONS | STATEMENTS | {"variable_declarator"}:
            break
        node = parent
    return None


def _value_read(node):
    while node.parent is not None:
        parent = node.parent
        if parent.type in {"member_expression", "subscript_expression"} and _field(parent, "object") == node:
            node = parent
        else:
            if (_field(parent, "function") == node or parent.type in BINDING_WRITES
                    and (_field(parent, "left") or _field(parent, "argument")) == node):
                return None
            return node
    return None


def _observed_values(observer, cell, binding):
    pending = [observer]
    while pending:
        node = pending.pop()
        if node.type in FUNCTIONS:
            continue
        if node.type == "identifier" and binding(node) == cell:
            read = _value_read(node)
            if read is not None:
                yield read
        pending.extend(reversed(node.named_children))


def _assertion_origin(raw, suffix, head, members, bindings, declarations, mutations, imports):
    name = head.text.decode()
    if not bindings.bound(name, head):
        origin = imports.get(name, name if name in {"assert", "expect"} else "")
        if origin == "expect":
            return "expect"
        if name == "console" and name not in imports and members == ["log"]:
            return "console.log"
        if origin in {"chai", "chai.default", "vitest", "@jest/globals"} and members:
            origin = f"{origin.removesuffix('.default')}.{members[0]}"
        return origin.removesuffix(".default") if origin.removesuffix(".default") in ASSERTIONS else None
    key = bindings.key(name, head)
    provider = declarations.get(key, ())
    if len(provider) != 1:
        return None
    declaration, = provider
    if (declaration.end_byte >= head.start_byte
            or any(declaration.end_byte <= node.start_byte < head.start_byte for node in mutations[key])):
        return None
    source = _field(declaration, "value")
    if source is None:
        return None
    if source.type == "member_expression":
        member = _field(source, "property").text.decode()
        source = _field(source, "object")
    else:
        member = members[0] if members else ""
    if source.type != "call_expression":
        return None
    callee = _field(source, "function")
    args = _children(_field(source, "arguments"))
    if callee.text != b"require" or bindings.bound("require", callee) or len(args) != 1 or args[0].type != "string":
        return None
    literal, _, _, reason = _decode_literal(raw, args[0], suffix)
    if reason is not None:
        return None
    module = literal.decode()
    origin = module if module in ASSERTIONS else f"{module}.{member}"
    return origin if origin in ASSERTIONS else None


def event_uses(program, *, root=None):
    """Use closed material ``path``, ``text`` and ``ranges``; return uses and unknowns.

    Supports local initialized receivers, literal event labels, inline listeners,
    captured array pushes and direct local assignments/updates. Observations are
    direct assertion or console.log statements in the same block as registration
    and trigger. A non-emit trigger establishes source order and receiver identity
    only. No callback execution, asynchronous delivery or expected value is inferred.
    Range fields are original half-open UTF-8 coordinates.
    """
    raw = program["text"].encode()
    suffix = PurePosixPath(program["path"]).suffix
    grammar = _grammar(program["path"])
    if grammar not in {".ts", ".tsx"}:
        return {"uses": [], "unresolved": [{"reason": "language_not_supported"}]}
    if root is None:
        root = _parser(grammar).parse(raw).root_node
    if root.has_error:
        return {"uses": [], "unresolved": [{"reason": "source_parse_error", "errors": source_parse_errors(root)}]}

    bindings = JavaScriptBindings(raw, root)
    nodes = list(_nodes(root))
    declarations, mutations, calls, observers = (defaultdict(list) for _ in range(4))
    imports = _aliases([node.text.decode() for node in nodes if node.type == "import_statement"])
    registrations, uses = [], []
    unresolved = {}

    def binding(node, *, declaration=None):
        return bindings.key(node.text.decode(), declaration or node, declaration=declaration is not None)

    def original(node):
        mapping = original_coordinates(program["ranges"], _span(node))
        if mapping["status"] == "one_original_interval":
            return mapping["source_ranges"][0]
        return None

    def blocked(node, reason):
        key = _span(node), reason
        if key not in unresolved:
            unresolved[key] = {"reason": reason, "range": original(node), "projection_range": _span(node)}

    for node in nodes:
        if node.type == "variable_declarator":
            name = _field(node, "name")
            if name.type == "identifier":
                declarations[binding(name, declaration=node)].append(node)
        elif node.type in BINDING_WRITES:
            target = _field(node, "left") or _field(node, "argument")
            for key in bindings.written_keys(target):
                mutations[key].append(node)
        elif node.type == "call_expression":
            member = _member(node)
            if member is None:
                continue
            receiver, method = member
            if method in LISTENERS:
                registrations.append((node, receiver, method))
            if receiver.type == "identifier":
                calls[binding(receiver)].append((node, method))

    if not registrations:
        return {"uses": [], "unresolved": []}

    for node in nodes:
        if node.type not in {"call_expression", "member_expression"}:
            continue
        statement = _statement(node)
        if statement is None:
            continue
        call = node
        while call.type == "member_expression":
            call = _field(call, "object")
        if call.type != "call_expression":
            continue
        head, members, _ = _js_registration_call(raw, call)
        if head.type != "identifier":
            continue
        origin = _assertion_origin(raw, suffix, head, members, bindings, declarations, mutations, imports)
        if origin is not None:
            observers[statement.parent.id].append((node, statement, origin))

    for registration, receiver, method in registrations:
        scope = _statement(registration)
        args = _children(_field(registration, "arguments"))
        if scope is None or receiver.type != "identifier":
            blocked(registration, "listener_receiver_or_statement_not_supported")
            continue
        if len(args) != 2 or args[1].type not in {"function_expression", "arrow_function"}:
            blocked(registration, "listener_must_be_an_inline_callback")
            continue
        event, callback = args
        if any(child.type == "async" for child in callback.children):
            blocked(callback, "async_listener_not_modeled")
            continue
        if event.type not in {"string", "template_string"}:
            blocked(event, "event_label_not_literal")
            continue
        label, _, _, reason = _decode_literal(raw, event, suffix)
        if reason is not None:
            blocked(event, reason)
            continue
        receiver_key = binding(receiver)
        setups = declarations.get(receiver_key, ())
        setup = _field(setups[0], "value") if len(setups) == 1 and setups[0].end_byte < scope.start_byte else None
        if setup is None or setup.type not in {"call_expression", "new_expression", "object"}:
            blocked(receiver, "receiver_initializer_not_supported")
            continue

        body = _field(callback, "body")
        writers = _children(body) if body.type == "statement_block" else [body]
        before = len(uses)
        supported_write, observed_cell = False, False
        for expression in writers:
            write = _children(expression)[0] if expression.type == "expression_statement" else expression
            mutation = _member(write) if write.type == "call_expression" else None
            if mutation is not None and mutation[1] == "push":
                target, write_kind = mutation[0], "array_push"
            elif write.type in BINDING_WRITES:
                target, write_kind = _field(write, "left") or _field(write, "argument"), write.type
            else:
                continue
            if target.type != "identifier":
                continue
            cell = binding(target)
            declared = declarations.get(cell, ())
            if len(declared) != 1 or declared[0].end_byte >= registration.start_byte:
                continue
            accumulator, = declared
            if write_kind == "array_push" and (
                _field(accumulator, "value") is None or _field(accumulator, "value").type != "array"
            ):
                blocked(write, "captured_array_initializer_not_supported")
                continue
            supported_write = True

            for observer, statement, origin in observers[scope.parent.id]:
                if statement.start_byte < scope.end_byte:
                    continue
                reads = list(_observed_values(observer, cell, binding))
                if not reads:
                    continue
                observed_cell = True
                if any(setup.end_byte <= n.start_byte < statement.start_byte for n in mutations[receiver_key]):
                    blocked(registration, "receiver_reassigned_after_initialization")
                    continue
                if any(scope.end_byte <= n.start_byte < statement.start_byte for n in mutations[cell]):
                    blocked(registration, "accumulator_reassigned_before_observation")
                    continue
                between = [(call, name) for call, name in calls[receiver_key]
                           if scope.end_byte <= call.start_byte < statement.start_byte]
                if any(name in DETACH for _, name in between):
                    blocked(registration, "listener_may_be_removed_before_observation")
                    continue
                triggers = []
                for call, name in between:
                    trigger_statement = _statement(call)
                    if (name in LISTENERS | EMITTER_SETTINGS or trigger_statement is None
                            or trigger_statement.parent != scope.parent):
                        continue
                    values = _children(_field(call, "arguments"))
                    if name == "emit":
                        if not values or values[0].type not in {"string", "template_string"}:
                            blocked(call, "trigger_event_not_literal")
                            continue
                        emitted, _, _, reason = _decode_literal(raw, values[0], suffix)
                        if reason is not None:
                            blocked(values[0], reason)
                            continue
                        if emitted != label:
                            continue
                    location = original(call)
                    arguments = [original(value) for value in values]
                    if location is None or None in arguments:
                        blocked(call, "source_range_crosses_material_join")
                        continue
                    triggers.append({"method": name, "range": location, "argument_ranges": arguments,
                                     "basis": "explicit_emit" if name == "emit" else "same_receiver_call"})
                if not triggers:
                    continue
                positions = {name: original(node) for name, node in (
                    ("receiver_setup_range", setup), ("registration_range", registration),
                    ("event_range", event), ("callback_range", callback), ("accumulator_range", accumulator),
                    ("write_range", write), ("observation_range", observer),
                )}
                read_ranges = [original(read) for read in reads]
                if None in positions.values() or None in read_ranges:
                    blocked(registration, "source_range_crosses_material_join")
                    continue
                uses.append({**positions, "receiver": receiver.text.decode(), "receiver_setup": _call_name(raw, setup),
                             "event": label.decode(), "registration": method, "accumulator": target.text.decode(),
                             "write_kind": write_kind, "observation": origin, "reads": read_ranges,
                             "triggers": triggers})
        if len(uses) == before and not any(span == _span(registration) for span, _ in unresolved):
            if not supported_write:
                reason = "no_supported_captured_accumulator_write"
            elif not observed_cell:
                reason = "no_later_accumulator_observation_in_block"
            else:
                reason = "no_later_same_receiver_trigger_in_block"
            blocked(registration, reason)
    return {"uses": uses, "unresolved": list(unresolved.values())}
