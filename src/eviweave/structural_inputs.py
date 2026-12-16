"""Change one positional component of a literal sequence in a named input.

Retain the original enclosing call. A sibling expression is evidence about
the context, not a licence to interpret the embedded language.
"""

import re
from collections import defaultdict

from .behavior_paths import Contrast, Edit, position
from .directed_index import _grammar
from .observation_search import JointConditions
from .program_ranking import _terms

_ATOM = re.compile(r"(?:[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[\w-]+|%)?|[a-zA-Z_][\w-]*)")


def _components(text):
    """Split a flat sequence while keeping balanced subexpressions intact."""
    stack = []
    close = {"(": ")", "[": "]", "{": "}"}
    start = None
    terms = []
    for j, ch in enumerate(text):
        if ch in "'\"`\\&" or ch in "\r\n":
            return ()
        if not stack and ch.isspace():
            if start is not None:
                terms.append((start, text[start:j]))
                start = None
            continue
        if start is None:
            start = j
        if ch in close:
            stack.append(close[ch])
        elif ch in ")]}":
            if not stack or stack.pop() != ch:
                return ()
        elif not stack and ch in ",;":
            return ()
    if stack:
        return ()
    if start is not None:
        terms.append((start, text[start:]))
    if any(not _ATOM.fullmatch(t) and not any(c in t for c in "([{") for _, t in terms):
        return ()
    return terms


def _fields(node, path):
    """Follow explicit field names only. Spreads can replace earlier values."""
    if node.type == "string" and path:
        yield path, node
        return
    if node.type in {"jsx_element", "jsx_self_closing_element"}:
        opening = node.child_by_field_name("open_tag") or node
        tag = opening.child_by_field_name("name")
        if tag is None:
            return
        path = (*path, tag.text.decode())
        pairs = opening.children_by_field_name("attribute")
    elif node.type in {"object", "dictionary"}:
        pairs = node.named_children
    else:
        return
    fields = {}
    for pair in pairs:
        if pair.type == "comment":
            continue
        if pair.type not in {"pair", "jsx_attribute"}:
            return
        name = pair.named_children[0]
        if name.type not in {"property_identifier", "string"}:
            return
        key = name.text.decode().strip("'\"")
        if key in fields:
            return
        if len(pair.named_children) != 2:
            return
        fields[key] = pair.named_children[1]
    for key, value in fields.items():
        yield from _fields(value, (*path, key))


def structural_inputs(index):
    """An aligned alternative may form a new joint shape with the fixed siblings."""
    groups = defaultdict(list)
    for at in index.reverse.paths:
        site = index.calls[at]
        label = at[0]
        if not index.events[at]["read"]:
            continue
        for arg in site["inputs"]:
            lo, hi = arg["range"]
            first = index.raw[label][lo : lo + 1]
            if not arg["slot"].startswith("arg") or first not in (b"<", b"{"):
                continue
            node = index.roots[label].named_descendant_for_byte_range(lo, hi)
            # JSX children are operands too. Align two components only when
            # they receive the same payload, including order and multiplicity.
            children = (
                tuple(c.text for c in node.named_children[1:-1])
                if node.type == "jsx_element"
                else ()
            )
            for path, value in _fields(node, ()):
                if not _terms(path[-1]) & index.request:
                    continue
                source = value.text.decode()
                if source[0] not in "'\"" or source[-1] != source[0]:
                    continue
                text = source[1:-1]
                parts = _components(text)
                if len(parts) < 2 or not any(c.isdigit() or c in "([{" for c in text):
                    continue
                shape = tuple(re.sub(r"\d+(?:\.\d+)?", "#", term) for _, term in parts)
                language = _grammar(index.uses[label]["path"])
                key = language, site["api"], arg["slot"], path, len(parts), children
                groups[key].append((at, value.start_byte + 1, text, parts, shape))

    for (_, api, slot, path, _, _), rows in groups.items():
        field = ".".join(path)
        for j in range(len(rows[0][-1])):
            table = JointConditions(index)
            for at, offset, text, parts, shape in rows:
                start, old = parts[j]
                table.observe(
                    at,
                    (shape[:j], shape[j + 1 :]),
                    shape[j],
                    (at, offset, text, start, old),
                )

            def changes(row, records=rows, position=j):
                if not _ATOM.fullmatch(row.evidence[-1]):
                    return
                for donor, _, original, values, other in records:
                    incoming = values[position][1]
                    if _ATOM.fullmatch(incoming):
                        yield donor, other[position], (donor, original, incoming)

            for (at, offset, text, start, old), (
                donor,
                original,
                incoming,
            ) in table.gaps(changes, first=True):
                label = at[0]
                left = text[:start]
                changed = left + incoming + text[start + len(old) :]
                lo = offset + len(left.encode())
                where = position(index.raw[label], lo)
                yield Contrast(
                    at,
                    donor,
                    f"{slot}.{field}[{j}]",
                    f"Use {label}'s {api} call unchanged except for one component of {field}. Preserve its surrounding inputs, children, and all other settings. Retain the original runtime imports.",
                    f"Use {field}={text!r} as written.",
                    f"At {where} replace only item {j + 1} ({old!r}) with {incoming!r} from item {j + 1} of {donor[0]}'s {field}={original!r}. The resulting input is {changed!r}.",
                    f"Capture the complete return from {api} immediately in each row, including exact whitespace and positions of distinct elements in textual output, or the exception.",
                    delta=Edit(
                        old, incoming, api + " return", (lo, lo + len(old.encode()))
                    ),
                )
