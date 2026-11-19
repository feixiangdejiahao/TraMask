"""Recover declaration evidence for fields read by JavaScript or TypeScript tests."""

import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from .anchors import _parser
from .bound_region_grafts import span, walk
from .directed_index import _grammar
from .pre_slice import merge_ranges
from .program_bindings import JavaScriptBindings

RECOVER_DECLARATIONS = Path(__file__).with_suffix(".cjs")
_WRAPPED = {
    "as_expression",
    "await_expression",
    "non_null_expression",
    "parenthesized_expression",
    "satisfies_expression",
}


def _unwrap(node):
    while node.type in _WRAPPED:
        node = node.named_children[0]
    return node


def _fields_read(source, link):
    root = source.root
    bindings = JavaScriptBindings(source.raw, root)
    calls = {tuple(call["range"]) for call in link["calls"]}
    start, end = link["range"]
    nodes = list(walk(root.descendant_for_byte_range(start, end - 1)))
    aliases = set()
    for node in nodes:
        if node.type != "variable_declarator":
            continue
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if (
            name.type == "identifier"
            and value is not None
            and span(_unwrap(value)) in calls
        ):
            aliases.add(bindings.key(name.text.decode(), name, declaration=True))

    start, end = link["local_binding"]
    declaration = root.descendant_for_byte_range(start, end - 1)
    while declaration is not None and declaration.type != "variable_declarator":
        declaration = declaration.parent
    assert declaration is not None
    name = declaration.child_by_field_name("name")
    receiver = bindings.key(name.text.decode(), name, declaration=True)

    fields = defaultdict(set)
    for node in nodes:
        if node.type != "member_expression":
            continue
        parent = node.parent
        if (
            parent.type == "call_expression"
            and parent.child_by_field_name("function") == node
        ):
            continue
        if (
            parent.type == "assignment_expression"
            and parent.child_by_field_name("left") == node
        ):
            continue
        base = node
        while base.type == "member_expression":
            base = _unwrap(base.child_by_field_name("object"))
        prop = node.child_by_field_name("property")
        if prop is None:
            continue
        field = prop.text.decode()
        if base.type == "identifier":
            key = bindings.key(base.text.decode(), base)
            if key == receiver:
                fields["receiver"].add(field)
            elif key in aliases:
                fields["result"].add(field)
        elif span(base) in calls:
            fields["result"].add(field)
    return fields


def _reachable(starts, graph):
    visited = set()
    pending = list(starts)
    while pending:
        node = pending.pop()
        if node not in visited:
            visited.add(node)
            pending.extend(graph.get(node, ()))
    return visited


class _Source:
    def __init__(self, entry):
        self.raw = entry["text"].encode()
        self.root = _parser(_grammar(entry["path"])).parse(self.raw).root_node
        # The TypeScript compiler reports UTF-16 positions. Recorded evidence
        # ranges and the tree-sitter parser use UTF-8 byte positions.
        self.utf16 = {0: 0}
        byte = unit = 0
        for char in entry["text"]:
            byte += len(char.encode())
            unit += 2 if ord(char) > 0xFFFF else 1
            self.utf16[byte] = unit


def focused_declarations(link, closure, sources, parsed):
    """Keep reached member roots, observed field writes and their dependencies."""

    def tree(source_id):
        if source_id not in parsed:
            parsed[source_id] = _Source(sources[source_id])
        return parsed[source_id]

    fields = _fields_read(tree(link["source"]), link)
    if not fields:
        return []
    outgoing, incoming = defaultdict(set), defaultdict(set)
    for edge in closure["edges_utf16"]:
        caller, callee = tuple(edge["from"]), tuple(edge["to"])
        outgoing[caller].add(callee)
        incoming[callee].add(caller)

    pieces = {}
    for piece in closure["pieces"]:
        source = tree(piece["source"])
        start, end = piece["ranges"][0][0], piece["ranges"][-1][1]
        pieces[piece["path"], source.utf16[start], source.utf16[end]] = piece

    methods = {
        (row["source"], tuple(row["range"])) for row in link["receiver_method_roots"]
    }
    roots, writes, suppliers = set(), set(), set()
    for key, piece in pieces.items():
        source = tree(piece["source"])
        start, end = piece["ranges"][0][0], piece["ranges"][-1][1]
        owns_receiver = piece["source"] == link["owner_source"]
        if (piece["source"], (start, end)) in methods or (
            owns_receiver
            and (piece["name"] == link["owner"] or piece["kind"] == "Constructor")
        ):
            roots.add(key)
        if len(piece["ranges"]) > 1:
            continue
        declaration = source.root.descendant_for_byte_range(start, end - 1)
        for node in walk(declaration):
            if (
                node.type != "assignment_expression"
                or node.start_byte < start
                or node.end_byte > end
            ):
                continue
            left = node.child_by_field_name("left")
            if left.type != "member_expression":
                continue
            prop = left.child_by_field_name("property")
            if prop is None:
                continue
            field = prop.text.decode()
            receiver_write = (
                owns_receiver and left.child_by_field_name("object").type == "this"
            )
            if field not in fields["result"] and not (
                receiver_write and field in fields["receiver"]
            ):
                continue
            writes.add(key)
            for value in walk(node.child_by_field_name("right")):
                if value.type != "call_expression":
                    continue
                callee = value.child_by_field_name("function")
                if callee.type != "identifier":
                    continue
                name = callee.text.decode()
                matches = [
                    target for target in outgoing[key] if pieces[target]["name"] == name
                ]
                if len(matches) == 1:
                    suppliers.add(matches[0])

    if not writes:
        return []
    retained = roots | (_reachable(roots, outgoing) & _reachable(writes, incoming))
    retained.update(_reachable(suppliers, outgoing))
    return [pieces[key] for key in sorted(retained)]


def declaration_material(
    pieces, owner_source, owner, sources, kind="receiver_declaration_material"
):
    """Assemble original UTF-8 spans and preserve their source identities."""
    grouped = defaultdict(list)
    for piece in pieces:
        grouped[piece["source"]].extend(piece["ranges"])
    parts = [
        {
            "source": source,
            "path": sources[source]["path"],
            "sha256": sources[source]["sha256"],
            "ranges": merge_ranges(grouped[source]),
        }
        for source in sorted(
            grouped, key=lambda source: (source != owner_source, source)
        )
    ]
    primary, *attachments = parts
    raw = sources[primary["source"]]["text"].encode()
    return {
        **primary,
        "name": owner,
        "kind": kind,
        "text": b"\n".join(raw[start:end] for start, end in primary["ranges"]).decode(),
        "parts": attachments,
        "agent_eligible": False,
        "id": sha256(
            json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }
