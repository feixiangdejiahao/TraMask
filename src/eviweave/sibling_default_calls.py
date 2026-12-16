"""Find an omitted default across sibling factories consumed on identical data."""

from collections import defaultdict

from .anchors import _parser
from .directed_index import _grammar


def _constant(node):
    if node.type in {"string", "number", "true", "false", "null"}:
        return (node.type, node.text.decode())
    if node.type not in {"array", "object"}:
        return None
    children = []
    for item in node.named_children:
        if item.type == "comment":
            continue
        if node.type == "object":
            if (
                item.type != "pair"
                or item.child_by_field_name("key").type != "property_identifier"
            ):
                return None
            key = item.child_by_field_name("key").text.decode()
            val = _constant(item.child_by_field_name("value"))
        else:
            key, val = len(children), _constant(item)
        if val is None:
            return None
        children.append((key, val))
    return node.type, tuple(children)


def default_crossings(link, sources, roots):
    def source_node(sid, bounds):
        if sid not in roots:
            src = sources[sid]
            roots[sid] = (
                _parser(_grammar(src["path"])).parse(src["text"].encode()).root_node
            )
        return roots[sid].descendant_for_byte_range(bounds[0], bounds[1] - 1)

    defaults = {}
    for method in link["receiver_method_roots"]:
        decl = source_node(method["source"], method["range"])
        params = decl.child_by_field_name("parameters")
        if params is not None and len(params.named_children) == 1:
            arg = params.named_children[0]
            if (
                arg.type == "optional_parameter"
                or arg.child_by_field_name("value") is not None
            ):
                defaults[method["name"]] = method
    rows = defaultdict(set)
    for call in link["calls"]:
        inner = source_node(link["source"], call["range"])
        parent = inner.parent
        if (
            parent.type != "member_expression"
            or parent.child_by_field_name("object") != inner
            or parent.parent.type != "call_expression"
            or parent.parent.child_by_field_name("function") != parent
        ):
            continue
        args = inner.child_by_field_name("arguments").named_children
        policy = tuple(_constant(n) for n in args)
        if any(c is None for c in policy):
            continue
        inputs = tuple(
            _constant(n)
            for n in parent.parent.child_by_field_name("arguments").named_children
        )
        if not inputs or any(x is None for x in inputs):
            continue
        observer = parent.child_by_field_name("property").text.decode()
        rows[(observer, inputs)].add((call["method"], policy))
    for (observer, inputs), cells in rows.items():
        for method, policy in sorted(cells):
            if method not in defaults or not policy or (method, ()) in cells:
                continue
            for sibling, mode in sorted(cells):
                if sibling != method and not mode:
                    yield {
                        "A": link["A"],
                        "method": method,
                        "policy": policy,
                        "sibling": sibling,
                        "observer": observer,
                        "input": inputs,
                        "default_source": defaults[method],
                    }
