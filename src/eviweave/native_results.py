"""Project Go and Rust local results onto observed fields, once per fragment."""

from collections import defaultdict

from .event_flow import Component, _origin

FIELDS = {"selector_expression", "field_expression", "index_expression"}


def _scope(node):
    while node.parent and node.type not in {
        "function_item",
        "function_declaration",
        "method_declaration",
        "func_literal",
        "closure_expression",
    }:
        node = node.parent
    return node


def _extract(call):
    """A successful Rust projection keeps the receiver as a separate producer."""
    if call.type == "try_expression":
        return call.named_child(0)
    if call.type != "call_expression":
        return
    fn = call.child_by_field_name("function")
    if fn.type == "field_expression":
        method = fn.child_by_field_name("field").text
        arity = call.child_by_field_name("arguments").named_child_count
        if (method, arity) in {
            (b"unwrap", 0),
            (b"expect", 1),
            (b"unwrap_err", 0),
            (b"expect_err", 1),
        }:
            return fn.child_by_field_name("value")


def _macro_argument(node):
    """Recognize a whole comma-delimited name or field in a Rust token tree."""
    tree = node.parent
    if tree.type != "token_tree" or tree.parent.type != "macro_invocation":
        return
    before = node.prev_sibling
    if not before or before.type not in {"(", "[", "{", ","}:
        return
    suffix = []
    token = node.next_sibling
    while token and token.type == ".":
        field = token.next_sibling
        if not field or field.type not in {"identifier", "integer_literal"}:
            return
        suffix.append("." + field.text.decode())
        token = field.next_sibling
    if token and token.type in {",", ")", "]", "}"}:
        return "".join(suffix)


def whole_result(index, at):
    """An entire single result reaches a first consumer's argument."""
    span = index.events[at]["read"]
    if not span:
        return False
    label = at[0]
    locate = index.roots[label].named_descendant_for_byte_range
    read = locate(*span)
    call = locate(*index.calls[at]["range"])
    if read.type == "macro_invocation":
        tokens = read.named_children[-1]
        args = (
            n
            for n in tokens.named_children
            if n.type == "identifier" and _macro_argument(n) == ""
        )
    elif read.type == "call_expression":
        args = read.child_by_field_name("arguments").named_children
    else:
        return False
    return any(_origin(arg, index.definitions[label]) == call for arg in args)


def _field(node):
    """Return a field suffix, or None on a write or opaque receiver action."""
    owner = node
    suffix = []
    while (
        owner.parent
        and owner.parent.type in FIELDS
        and owner.parent.start_byte == owner.start_byte
    ):
        owner = owner.parent
        if owner.type == "index_expression":
            index = owner.named_children[-1].text
            if not index.isdigit():
                return ""
            suffix.append(f"[{index.decode()}]")
        else:
            suffix.append("." + owner.child_by_field_name("field").text.decode())
    use = owner.parent
    if use.type == "expression_list":
        owner, use = use, use.parent
    if (
        use.type in {"inc_statement", "dec_statement"}
        or use.child_by_field_name("left") == owner
        and "assignment" in use.type
    ):
        return None
    if use.type == "call_expression" and use.child_by_field_name("function") == owner:
        return "" if _extract(use) else None
    return "".join(suffix)


def result_paths(index, label):
    """Follow local aliases. Never equate different components of one result."""
    definitions = index.definitions[label]
    parts = {
        value.target: value
        for group in definitions.values()
        for _, _, value in group
        if isinstance(value, Component)
    }
    paths = defaultdict(dict)
    stops = {}
    blocked = set()
    stack = [index.roots[label]]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "identifier":
            continue
        if node.parent.type == "token_tree":
            suffix = _macro_argument(node)
            if not suffix:
                continue
        elif node.parent.type in FIELDS and node.parent.start_byte == node.start_byte:
            suffix = _field(node)
        else:
            continue
        if suffix == "":
            continue
        value = _origin(node, definitions)
        part = parts.get(value)
        if part:
            value = _origin(part.source, definitions)
        while value and value.type in {"call_expression", "try_expression"}:
            if _scope(value) != _scope(node):
                break
            at = index.location.get((label, (value.start_byte, value.end_byte)))
            if at:
                key = at, part.position if part else None
                if key in blocked:
                    break
                if suffix is None:
                    blocked.add(key)
                    stops.setdefault(at, node.start_byte)
                else:
                    paths[at][node.text.decode() + suffix] = None
            receiver = _extract(value)
            value = _origin(receiver, definitions) if receiver else None
    return {at: (tuple(paths[at]), stops.get(at)) for at in index.by_label[label]}
