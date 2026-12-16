"""Combine independently observed members of one live collection.

A prior use establishes order, not mutation. Resolve the client constructor to
a class, then require an unconditional, accumulating update of a collection
on each instance. Look for either a direct read of that field or two clients
projecting their respective keys from the same result path. The latter is
evidence of a possible interaction, not an inferred expected value.
"""

import re
from collections import defaultdict
from functools import cache
from posixpath import dirname, join, normpath

from .anchors import _parser
from .behavior_paths import Contrast, Edit, position, unchanged_at
from .consumption import prior_uses
from .directed_index import _grammar
from .event_flow import _bindings, _block, _origin, _unwrap
from .input_bindings import _matches, _tokens
from .observation_frontier import enclosing_branch
from .observation_search import JointConditions
from .source_parameter_relations import _nodes

_MEMBERS = {"attribute", "member_expression"}
_PROJECTIONS = _MEMBERS | {"subscript", "subscript_expression"}
_EXITS = {
    "return_statement",
    "raise_statement",
    "throw_statement",
    "continue_statement",
    "break_statement",
}


def _classes(sources, issues):
    """Use unambiguous local imports. Do not equate identically named classes."""

    @cache
    def declarations(path, raw):
        root = _parser(_grammar(path)).parse(raw).root_node
        classes = defaultdict(list)
        if root.has_error:
            if issues is not None:
                issues.append({"path": path, "reason": "state_source_parse_error"})
            return classes
        for node in root.named_children:
            if node.type == "class_definition":
                item = node
            elif node.type == "export_statement":
                item = node.child_by_field_name("declaration")
                if not item or item.type != "class_declaration":
                    continue
            else:
                continue
            default = any(c.type == "default" for c in node.children)
            key = (
                "default" if default else item.child_by_field_name("name").text.decode()
            )
            classes[key].append(item.child_by_field_name("body"))
        return classes

    @cache
    def resolve(client, api):
        module, _, export = api.rpartition(".")
        if not module:
            return None
        if _grammar(client) == ".py":
            origin = tuple(module.split("."))
        elif module.startswith((".", "/")):
            origin = normpath(join(dirname(client), module))
        else:
            return None
        matches = [(path, raw) for path, raw in sources if _matches(path, origin)]
        if len(matches) == 1:
            path, raw = matches[0]
            found = declarations(path, raw)[export]
            if len(found) == 1:
                return path, found[0]

    return resolve


def _fresh(body, init, owner, field, op, py):
    """Confirm a per-instance collection, not an arbitrary same-named method."""
    creates = []
    for item in body.named_children:
        if (
            item.type != "public_field_definition"
            or item.child_by_field_name("name").text.decode() != field
        ):
            continue
        if any(c.type == "static" for c in item.children):
            return False
        creates.append(item.child_by_field_name("value"))
    for ctor in init:
        scope = ctor.child_by_field_name("body")
        for n in _nodes(scope):
            if n.type not in {"assignment", "assignment_expression"}:
                continue
            if n.child_by_field_name("left").text.decode() == owner + "." + field:
                if _block(n) != scope:
                    return False
                creates.append(n.child_by_field_name("right"))
    if len(creates) != 1 or not creates[0]:
        return False
    initial = creates[0]
    if op == ("append" if py else "push"):
        return initial.type in {"array", "list"} and not initial.named_child_count
    pattern = r"set\(\)" if py else r"new Set(?:<[^>]+>)?\(\)"
    return op == "add" and bool(re.fullmatch(pattern, initial.text.decode()))


def _readout(body, owner, field):
    """Distinguish a returned collection from a result delegated to another call."""
    statements = [s for s in body.named_children if s.type != "comment"]
    if not statements or statements[-1].type != "return_statement":
        return
    result = statements[-1].named_child(0)
    if not result or any(s.type in _EXITS for s in statements[:-1]):
        return
    bindings, _ = _bindings(body)

    def receiver(n):
        return _origin(n, bindings).text == owner

    def collection(n):
        n = _origin(n, bindings)
        return (
            n.type in _MEMBERS
            and n.named_child(1).text == field
            and receiver(n.named_child(0))
        )

    # A local copy may alias the mutable collection. A store or invocation
    # through either name can invalidate the proposed pair of live members.
    for n in _nodes(body):
        if n.type == "return_statement" and n != statements[-1]:
            return
        if n.type not in _MEMBERS | {"identifier"} or not collection(n):
            continue
        while n.parent.type in _PROJECTIONS:
            n = n.parent
        if (
            n.parent.child_by_field_name("left") == n
            or n.parent.child_by_field_name("function") == n
            or n.parent.type in {"delete_statement", "update_expression"}
        ):
            return

    value = _origin(result, bindings)
    if value.type == "call" and value.child_by_field_name("function").text in {
        b"tuple",
        b"list",
        b"set",
        b"sorted",
    }:
        args = value.child_by_field_name("arguments").named_children
        if len(args) == 1:
            value = args[0]
    direct = collection(value)
    # Follow result expressions back through local bindings. Conditional
    # assignments to a returned name only establish possible delegation.
    pending = [result]
    seen = set()
    while pending:
        n = pending.pop()
        if n in seen or n.type in {
            "function_definition",
            "function_expression",
            "arrow_function",
            "lambda",
        }:
            continue
        seen.add(n)
        if n.type == "identifier":
            for start, end, rhs in reversed(bindings[n.text]):
                if start >= n.start_byte:
                    continue
                if rhs is not None:
                    pending.append(rhs)
                if n.start_byte < end:
                    break
        else:
            pending.extend(n.named_children)
    delegated = False
    for n in _nodes(body):
        if n.type not in {"call", "call_expression"}:
            continue
        fn = n.child_by_field_name("function")
        args = n.child_by_field_name("arguments")
        if (fn.type in _MEMBERS and receiver(fn.named_child(0))) or any(
            receiver(arg) or collection(arg) for arg in args.named_children
        ):
            if n not in seen:
                return
            delegated = True
    if direct:
        return "collection"
    if delegated:
        return "delegated"


def _update(body, writer, reader):
    """One non-overwriting write of the supplied element to a fresh field."""
    methods = defaultdict(list)
    for member in body.named_children:
        if member.type in {"function_definition", "method_definition"} and not any(
            c.type in {"static", "async", "get", "set"} for c in member.children
        ):
            methods[member.child_by_field_name("name").text.decode()].append(member)
    if len(methods[writer]) != 1 or len(methods[reader]) != 1 or reader == writer:
        return
    method = methods[writer][0]
    py = method.type == "function_definition"
    statements = [
        s
        for s in method.child_by_field_name("body").named_children
        if s.type != "comment"
    ]
    if len(statements) != 1 or statements[0].type != "expression_statement":
        return
    args = method.child_by_field_name("parameters").named_children
    if len(args) != (2 if py else 1):
        return
    owner = args[0].text.decode() if py else "this"
    arg = args[-1].child_by_field_name("pattern") or args[-1]
    if arg.type == "typed_parameter":
        arg = arg.named_children[0]
    if arg.type not in {"identifier", "rest_pattern"}:
        return
    expr = statements[0].named_children[0]
    tokens = _tokens(expr)
    if len(tokens) < 8:
        return
    field, operation = tokens[2], tokens[4]
    mutation = (owner.encode(), b".", field, b".", operation)
    if tokens != (*mutation, b"(", *_tokens(arg), b")"):
        return
    field, op = field.decode(), operation.decode()
    init = methods["__init__" if py else "constructor"]
    if not _fresh(body, init, owner, field, op, py):
        return
    read = methods[reader][0].child_by_field_name("body")
    if mode := _readout(read, owner.encode(), field.encode()):
        return (
            field,
            expr.byte_range,
            mode == "collection",
            arg.type == "rest_pattern",
            op in {"append", "push"},
        )


def _unchanged(index, maker, updates, at):
    """Require a straight sequence of updates, even through local copies."""
    label = at[0]
    locate = index.roots[label].named_descendant_for_byte_range
    node = owner = locate(*index.calls[maker]["range"])
    end = locate(*index.calls[at]["range"])
    block = _block(end)
    if block is None or _block(owner) != block:
        return False
    writes = {tuple(index.calls[p]["range"]) for p in updates}
    while node.parent != block:
        node = node.parent
    if any(
        s.type in _EXITS and s.end_byte <= end.start_byte for s in block.named_children
    ):
        return False
    receiver = _unwrap(index.origin(at, "receiver")[0])
    while (node := node.next_named_sibling) and node.start_byte <= end.start_byte:
        if (
            node.type == "expression_statement"
            and node.named_children[0].byte_range in writes
        ):
            writes.remove(node.named_children[0].byte_range)
            continue
        for name in _nodes(node):
            if (
                name.type != "identifier"
                or name == receiver
                or name.start_byte >= end.end_byte
                or _origin(name, index.definitions[label]) != owner
            ):
                continue
            parent = name.parent
            # The enclosing method takes the reader's result. Its invocation
            # follows the reader, unlike preceding arguments in the same call.
            if (
                parent.type in _MEMBERS
                and parent.parent.child_by_field_name("function") == parent
                and parent.parent.end_byte > end.end_byte
            ):
                continue
            # A straight local copy is harmless. A later write through the
            # alias still resolves to the very same allocation.
            if parent.type in {"assignment", "variable_declarator"}:
                target = parent.child_by_field_name(
                    "left"
                ) or parent.child_by_field_name("name")
                if (
                    target.type == "identifier"
                    and parent.named_children[-1] == name
                    and target != name
                ):
                    continue
            return False
    return not writes


def _projected(index, end, read):
    """Only a projection of the actual terminal, never another call's result."""
    label = end[0]
    node = index.roots[label].named_descendant_for_byte_range(*read)
    while node.type in _PROJECTIONS:
        base = node.named_children[0]
        if _origin(base, index.definitions[label]).byte_range == tuple(
            index.calls[end]["range"]
        ):
            field = node.named_children[1]
            if field.type == "string":
                return field.text[1:-1].decode()
            if node.type in _MEMBERS:
                return field.text.decode()
            return None
        node = base


def _whole_read(index, path):
    """Only a whole collection can account for every member in one read."""
    _, reader, *tail = path.calls
    locate = index.roots[reader[0]].named_descendant_for_byte_range
    if tail:
        if len(tail) != 1 or not path.slots[-1].startswith("arg"):
            return False
        observer = locate(*index.calls[tail[0]]["range"])
        fn = observer.child_by_field_name("function")
        return fn is not None and fn.text in {
            b"print",
            b"builtins.print",
            b"console.log",
        }
    # An assertion may be reduced to the producing call by consumption_paths.
    # Inspect its operand, never its expected value or verdict.
    call = locate(*index.calls[reader]["range"])
    parent = call.parent
    return parent.type == "comparison_operator" and any(
        op.type in {"==", "!="} for op in parent.children
    )


def state_interactions(index, paths, *, sources=(), issues=None):
    """Search all clients for elements while reserving the host role for a U."""
    resolve = _classes(sources, issues)
    effect = cache(_update)
    groups = defaultdict(dict)
    cells = JointConditions(index)
    projected = defaultdict(set)

    @cache
    def members(maker, at):
        label = at[0]
        last = index.events[at]["versions"].get("receiver")
        if last is None or not index.events[at]["read"]:
            return
        writer, reader = index.calls[label, last]["api"], index.calls[at]["api"]
        if writer == reader:
            return
        cls = resolve(index.uses[label]["path"], index.calls[maker]["api"])
        if not cls or not (update := effect(cls[1], writer, reader)):
            return
        history = prior_uses(index, at, "receiver")
        if any(
            index.events[h]["receiver"] != maker[1] or index.calls[h]["api"] != writer
            for h in history
        ):
            return
        field, span, direct, variadic, ordered = update
        args = [
            [value for k, value in index.operands(h).items() if k != "receiver"]
            for h in history
        ]
        if any(not values or (not variadic and len(values) != 1) for values in args):
            return
        values = [v for group in args for v in group]
        if not all(v and re.fullmatch(r"""(['"])[\w$.-]+\1""", v) for v in values):
            return
        if not _unchanged(index, maker, history, at):
            return
        node = index.roots[label].named_descendant_for_byte_range(
            *index.calls[at]["range"]
        )
        conditional = False
        while branch := enclosing_branch(node):
            predicate, polarity = branch
            literal = _unwrap(predicate).type
            if literal not in {"true", "false"}:
                conditional = True
            elif literal != polarity:
                return
            node = predicate.parent
        # Constructor options and reader arguments may change the behavior
        # of precisely the same writer. A conditional occurrence does not
        # settle whether a joint setup has actually reached the observation.
        setup = tuple(
            tuple(
                (arg["slot"], _tokens(index.origin(p, arg["slot"])[1]))
                for arg in index.calls[p]["inputs"]
                if arg["slot"].startswith("arg")
            )
            for p in (maker, at)
        )
        return (
            (cls[0], span, field, reader, ordered),
            history[0],
            direct,
            values,
            setup,
            conditional,
        )

    # One shared receiver history can feed several projections.
    for path in paths:
        if (
            not path.slots
            or path.slots[0] != "receiver"
            or any(k != "direct" for k in path.kinds)
        ):
            continue
        maker, at, *tail = path.calls
        present = members(maker, at)
        if not present:
            continue
        key, change, direct, values, setup, conditional = present
        label = at[0]
        elements = tuple(v[1:-1] for v in values)
        if not direct:
            member = _projected(index, path.calls[-1], path.read)
            if member not in elements:
                continue
        # Never transplant an owner's suffix. All subsequent calls and reads
        # come from the host. Only the closed member itself crosses clients.
        route = (
            ()
            if direct
            else tuple(
                (index.calls[p]["api"], role)
                for p, role in zip(tail, path.slots[1:], strict=True)
            )
        )
        if len(values) > 1:
            # Distinct reads can jointly cover the keys only on this same
            # result. A length or one projected key cannot close the pair.
            locate = index.roots[label].named_descendant_for_byte_range
            end = at if direct else path.calls[-1]
            if (
                conditional
                or _block(locate(*path.read))
                != _block(locate(*index.calls[at]["range"]))
                or not unchanged_at(index, end, path.read[0])
            ):
                continue
            if direct:
                if not _whole_read(index, path):
                    continue
            else:
                projected[path.calls].add(member)
                if not projected[path.calls].issuperset(elements):
                    continue
            ordered = key[-1]
            cells.cover(
                at, (key, route, setup), elements if ordered else frozenset(elements)
            )
            continue
        value = values[0]
        item = maker, change, at, [] if direct else tail, value, direct
        groups[key, route].setdefault((label, value[1:-1], setup), item)
    donors = defaultdict(lambda: defaultdict(dict))
    for (key, route), entries in groups.items():
        for (label, value, setup), item in entries.items():
            _, change, at, _, literal, _ = item
            donors[key, route][value][label] = change, literal
            cells.observe(at, (key, route, setup), (value,), (key, setup, value, item))

    def extend(row):
        key, route, _ = row.fixed
        (original,) = row.value
        for extra, options in donors[key, route].items():
            if extra == original:
                continue
            pair = (original, extra) if key[-1] else frozenset((original, extra))
            for label, (source, other) in options.items():
                if label != row.at[0]:
                    yield source, pair, (extra, source, other)
                    break

    chosen = set()
    for (key, setup, original, item), (extra, source, other) in cells.gaps(extend):
        filename, span, field, reader, ordered = key
        maker, change, at, tail, literal, direct = item
        host = at[0]
        signature = (
            key,
            original,
            extra,
            setup,
            tuple(index.calls[p]["api"] for p in tail),
        )
        if signature in chosen:
            continue
        chosen.add(signature)
        receiver = index.operands(at)["receiver"]
        writer = index.calls[change]["api"]
        inserted = f"{receiver}.{writer}({other})"
        call = index.call(at)
        step = position(index.raw[host], index.calls[at]["range"][0])
        suffix = " then ".join(index.call(p) for p in tail)
        read = f"Immediately capture the complete result of {call} in both rows, including whether {literal} and {other} occur and their values, or record the exception."
        if ordered and direct:
            read += " Preserve the order and multiplicity of returned elements."
        if suffix:
            read += f" Keep that snapshot. Follow the original continuation {suffix} on the saved result, evaluating {reader} only once. Record both fields and their presence on the final output too."
        yield Contrast(
            at,
            source,
            "state." + field,
            f"Use {host}'s setup through {index.call(change)}. Preserve {index.call(maker)}, the same live {receiver} within each row, and all arguments of {call}.",
            f"At {step} execute {call} without another write.",
            f"Immediately before that same {call}, insert only {inserted}, using the element from {source[0]}'s {index.call(source)}. Retain the previous write.",
            read,
            window=(maker, change, at, *tail),
            delta=Edit(
                None,
                inserted,
                f"{reader} result with {literal}, {other}",
                tuple(index.calls[at]["range"]),
            ),
            proof=("accumulation", filename, span, field),
            kind="state",
            conditions=(("retained_member", original), ("added_member", extra)),
            requirements=(
                ("member_field", field),
                ("member_values", [[original], [original, extra]]),
                ("member_ordered", ordered),
            ),
            assumption=None
            if direct
            else f"The delegated {reader} result reflects the accumulated {field} members.",
            consumer=at,
        )
