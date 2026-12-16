"""Local event dependencies over the call receipts of a validation fragment."""

import re
from collections import defaultdict
from dataclasses import dataclass

from .anchors import _parser
from .control_flow import live_children
from .directed_index import _grammar
from .port_edits import _receiver


def _unwrap(node):
    """Strip grouping and type-only syntax without collapsing tuples."""
    while node.type in {
        "parenthesized_expression",
        "expression_list",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "type_assertion",
    }:
        children = [c for c in node.named_children if c.type != "comment"]
        if not children or (
            node.type in {"parenthesized_expression", "expression_list"}
            and len(children) != 1
        ):
            break
        node = children[-1] if node.type == "type_assertion" else children[0]
    return node


@dataclass(frozen=True)
class Component:
    """One named return component. Its identity differs from the whole call."""

    target: object
    source: object
    position: int


def _parts(node, left, right):
    """Pair parallel RHSs by position, separating projections of a single RHS."""
    if node.type in {"var_spec", "const_spec"}:
        names = node.children_by_field_name("name")
    elif left.type in {"expression_list", "tuple_pattern", "tuple_struct_pattern"}:
        tag = left.child_by_field_name("type")
        names = [
            c
            for c in left.children
            if (c.is_named or c.type == "_") and c.type != "comment" and c != tag
        ]
    else:
        names = [left]
    if right and right.type == "expression_list":
        rhs = [c for c in right.named_children if c.type != "comment"]
    else:
        rhs = [right]
    for i, name in enumerate(names):
        value = None
        if (
            len(rhs) == 1
            and rhs[0]
            and (
                len(names) > 1 or left.type in {"tuple_pattern", "tuple_struct_pattern"}
            )
        ):
            value = Component(name, _unwrap(rhs[0]), i)
        elif len(rhs) == len(names) and rhs[i]:
            value = _unwrap(rhs[i])
        yield name, value


def _bindings(root, *, excluded=None, breaks=()):
    """Single-name copies only. A field of a result is not the result itself."""
    values = defaultdict(list)
    writes = []
    stack = [root]
    while stack:
        node = stack.pop()
        children = (
            node.named_children
            if excluded is None
            else live_children(node, excluded, breaks)
        )
        stack.extend(reversed(children))
        if node.type in {
            "variable_declarator",
            "var_spec",
            "const_spec",
            "let_declaration",
            "let_condition",
        }:
            left = node.child_by_field_name("name") or node.child_by_field_name(
                "pattern"
            )
            right = node.child_by_field_name("value")
        elif node.type in {
            "assignment",
            "assignment_expression",
            "short_var_declaration",
            "assignment_statement",
        }:
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            operator = node.child_by_field_name("operator")
            if operator and operator.text != b"=":
                right = None
        elif node.type in {
            "augmented_assignment",
            "augmented_assignment_expression",
            "update_expression",
            "inc_statement",
            "dec_statement",
            "delete_statement",
            "named_expression",
        } or (node.type == "unary_expression" and node.text.startswith(b"delete")):
            left = node.named_child(0)
            right = None
        else:
            continue
        block = _block(node)
        # An inner declaration shadows the outer name only inside its block.
        # A store through an existing name can outlive a conditional block.
        local = node.type in {
            "short_var_declaration",
            "var_spec",
            "const_spec",
            "let_declaration",
            "let_condition",
        } or (
            node.type == "variable_declarator"
            and node.parent.type == "lexical_declaration"
        )
        if root.type == "source_file" and left:
            # An initializer declaration in Go is local to the enclosing if.
            if node.parent.child_by_field_name("initializer") == node:
                block = node.parent
            if node.type == "let_condition":
                block = node.parent.child_by_field_name("consequence")
            end = block.end_byte if block else node.end_byte
            for name, value in _parts(node, left, right):
                if name.text == b"_":
                    continue
                for key in _targets(name):
                    writes.append((node.end_byte, key, end if local else root.end_byte))
                if name.type == "identifier":
                    if not local:
                        # Do not revive an old receiver after a conditional store.
                        values[name.text].append((node.end_byte, root.end_byte, None))
                    values[name.text].append((node.end_byte, end, value))
            continue
        end = block.end_byte if local and block is not None else root.end_byte
        for target in _targets(left):
            writes.append((node.end_byte, target, end))
        if left and (name := _unwrap(left)).type == "identifier":
            # A write without a copyable RHS ends the old definition. Keep
            # its position so copies taken before this store still resolve.
            value = _unwrap(right) if block is not None and right else None
            until = block.end_byte if block is not None else end
            values[name.text].append((node.end_byte, until, value))
    return values, writes


def _targets(target):
    """For a computed property store conservatively invalidate its base."""
    if target is None:
        return
    if target.type in {
        "identifier",
        "shorthand_property_identifier_pattern",
        "attribute",
        "member_expression",
        "field_expression",
        "selector_expression",
        "subscript",
        "subscript_expression",
        "index_expression",
    }:
        base = re.match(rb"[\w$]+(?:\.[\w$]+)*", target.text)
        if base:
            yield base[0]
    else:
        for child in target.named_children:
            yield from _targets(child)


def _origin(node, values):
    """Resolve a local variable to its last in-scope single-name origin."""
    node = _unwrap(node)
    while node.type == "identifier":
        value = next(
            (
                v
                for pos, end, v in reversed(values[node.text])
                if pos < node.start_byte < end
            ),
            None,
        )
        if value is None:
            break
        if isinstance(value, Component):
            return value.target
        node = value
    return node


def _references(node):
    """Names read inside an operand, keeping simple member paths together."""
    if (
        node.type in {"identifier", "shorthand_property_identifier", "this", "self"}
        or node.type
        in {
            "attribute",
            "member_expression",
            "field_expression",
            "selector_expression",
        }
        and re.fullmatch(rb"[\w$]+(?:\.[\w$]+)+", node.text)
    ):
        yield node.text
    else:
        for child in node.named_children:
            yield from _references(child)


def _rebound(before, after, writes, locate):
    """Compare operand evaluations, not just the two outer call positions.

    Reusing a previously computed value does not re-read its arguments.
    """
    for slot, current in after.items():
        previous = before[slot]
        if previous == current:
            continue
        changed = {
            target
            for pos, target, end in writes
            if previous[1] <= pos <= current[0] < end
        }
        if changed and any(
            target == name
            or name.startswith(target + b".")
            or (slot != "receiver" and target.startswith(name + b"."))
            for name in _references(locate(*current))
            for target in changed
        ):
            return True
    return False


def _block(node):
    """Bound a straight-line use. Branch-local stores cannot bind an outer read."""
    while (parent := node.parent) is not None:
        if parent.type in {
            "block",
            "statement_block",
            "program",
            "module",
            "source_file",
        }:
            return parent
        if parent.type in {
            "if_statement",
            "for_statement",
            "while_statement",
            "ternary_expression",
            "conditional_expression",
            "boolean_operator",
        }:
            return None
        if parent.type == "binary_expression":
            operator = parent.child_by_field_name("operator")
            if operator and operator.text in {b"&&", b"||", b"??"}:
                return None
        node = parent


def _reads(call, locate, values, parts):
    """Retain local projections on the actual result, including later ones.

    Profiles also include reads of transitive consumers' outputs. They can
    locate the first possible use, but cannot assign a field to its owner.
    """
    reads = []
    fields = set()
    for r in call["possible_reads"]:
        if r["scope"] != call["scope"] or r["kind"] == "historical_predicate":
            continue
        lo, hi = r["range"]
        if r["kind"] == "syntax" and locate(lo, hi).type != "return_statement":
            continue
        if r["kind"] == "field":
            node = locate(lo, hi)
            while (
                node.parent
                and node.parent.start_byte == lo
                and node.parent.type
                in {
                    "attribute",
                    "member_expression",
                    "selector_expression",
                    "field_expression",
                    "subscript",
                    "subscript_expression",
                    "index_expression",
                }
            ):
                node = node.parent
            hi = node.end_byte
            parent = node.parent
            if parent and (
                parent.child_by_field_name("function") == node
                or parent.child_by_field_name("left") == node
                and "assignment" in parent.type
                or parent.type in {"update_expression", "delete_statement"}
                or parent.type == "unary_expression"
                and parent.children[0].type == "delete"
            ):
                continue
            base = node
            while base.type in {
                "attribute",
                "member_expression",
                "selector_expression",
                "field_expression",
                "subscript",
                "subscript_expression",
                "index_expression",
            }:
                base = _unwrap(base.named_child(0))
            source = _origin(base, values)
            if source in parts:
                source = parts[source].source
            if (source.start_byte, source.end_byte) == tuple(call["range"]):
                fields.add((lo, hi))
        reads.append((hi, lo))
    return list(reversed(min(reads))) if reads else None, fields


def event_flow(
    program, sites, *, root=None, bindings=None, syntax_key=None, inactive=()
):
    """Return one record per call in operation_sites order, using zero-based IDs.

    Sources are the nearest known input producers per slot. Direct gives
    only whole-operand bindings. An unchanged external name can match a
    previous call but does not establish receiver identity or state flow.
    State lists possible intervening calls
    on a shared object between two matching uses in one block, not proven
    writes. Read is the first possible local use in UTF-8 byte coordinates.
    Reads also tracks further projections and whole-result consumers. Versions
    links an input to the previous use of the same value in this block. This
    is an ordering fact, not proof of mutation or execution. Original
    parse issues and unresolved inputs remain on the supplied sites object.
    """
    calls = sites["sites"]
    if not calls:
        return []
    raw = program["text"].encode()
    if root is None:
        root = _parser(_grammar(program["path"])).parse(raw).root_node
    locate = root.named_descendant_for_byte_range
    values, writes = _bindings(root) if bindings is None else bindings
    assigned = {
        v.source.id if isinstance(v, Component) else v.id
        for definitions in values.values()
        for _, _, v in definitions
        if v is not None
    }
    parts = (
        {
            value.target: value
            for definitions in values.values()
            for _, _, value in definitions
            if isinstance(value, Component)
        }
        if root.type == "source_file"
        else {}
    )
    # The original ordinal is part of each receipt. Filtering never renumbers
    # the remaining calls or allows skipped operations to supply live inputs.
    order = [i for i in range(len(calls)) if i not in inactive]
    index = {(calls[i]["api"], *calls[i]["range"]): i for i in order}
    native = root.type == "source_file"
    spans = {tuple(c["range"]): i for i, c in enumerate(calls)} if native else {}
    order.sort(key=lambda i: calls[i]["range"][1])
    ancestors = [set() for _ in calls]
    receivers = [set() for _ in calls]
    outputs = [None] * len(calls)
    last, actions = {}, defaultdict(list)
    latest = {}
    for i in order:
        call = calls[i]
        start, stop = call["range"]
        node = locate(start, stop)
        sources, direct, operands, evaluations = {}, {}, [], {}
        components = {}
        external = None
        for inp, provider in zip(call["inputs"], call["providers"], strict=True):
            slot = inp["slot"]
            supplied = {
                index[tuple(key)]
                for key in provider["operation_ranges"]
                if tuple(key) in index and key[2] < stop
            }
            part = None
            if native:
                # The profile may name both RHSs or omit a secondary return.
                # A resolved local assignment identifies exactly one producer.
                origin = _origin(locate(*inp["range"]), values)
                part = parts.get(origin)
                source = part.source if part else origin
                j = spans.get((source.start_byte, source.end_byte))
                if (
                    j is not None
                    and source.end_byte < stop
                    and calls[j]["scope"] == call["scope"]
                ):
                    supplied = {j}
                    if part:
                        components[slot] = [j, part.position]
            # Profile receipts include the entire transitive input recipe.
            # Retain its frontier, even if more than one definition remains.
            inherited = set().union(*(ancestors[j] for j in supplied))
            sources[slot] = sorted(supplied - inherited)
            ancestors[i].update(supplied, inherited)
            span = inp["range"]
            if slot == "receiver" and not provider["operation_ranges"] and not supplied:
                external = _receiver(raw, call)
            if len(sources[slot]) == 1 and not part:
                j = sources[slot][0]
                if not native:
                    origin = _origin(locate(*inp["range"]), values)
                if (origin.start_byte, origin.end_byte) == tuple(calls[j]["range"]):
                    direct[slot] = j
                    span = calls[j]["range"]
            evaluations[slot] = span
            value = syntax_key(locate(*span)) if syntax_key else raw[slice(*span)]
            operands.append((slot, value))

        # Follow the receiver's lineage, never arbitrary constructor inputs.
        # For a free function use direct argument producers as the subjects.
        receiver = direct.get("receiver")
        if receiver is not None:
            receivers[i] = {receiver} | receivers[receiver]
        if "receiver" in sources:
            subjects = {receiver} if receiver is not None else set()
        else:
            subjects = {j for slot, j in direct.items() if slot.startswith("arg")}
        previous, state = None, []
        if (subjects or external) and (block := _block(node)) is not None:
            key = (
                block,
                tuple(call["scope"]),
                call["api"],
                tuple(operands),
                frozenset(subjects),
            )
            previous, before = last.get(key, (None, None))
            if previous is not None and _rebound(before, evaluations, writes, locate):
                previous = None
            # Two objects allocated by identical constructors before the
            # first use remain distinct. A temporary introduced between
            # uses, by contrast, can represent a repeated inline operand.
            if previous is not None and any(
                calls[j]["range"][1] <= calls[previous]["range"][0]
                for j in ancestors[i] - ancestors[previous]
            ):
                previous = None
            if previous is not None and subjects:
                since = calls[previous]["range"][1]
                for j, touched in reversed(actions[block]):
                    left, right = calls[j]["range"]
                    if right <= since:
                        break
                    if (
                        since <= left
                        and right <= start
                        and j not in ancestors[i]
                        and calls[j]["api"] != call["api"]
                        and (
                            subjects & touched
                            or subjects & receivers[j]
                            or touched & receivers[i]
                        )
                    ):
                        state.append(j)
                state.reverse()
            last[key] = i, evaluations
            # Saving an unused return value does not change the receiver
            # action. Passing a value to a free function alone is a use.
            if receiver is not None and (
                node.parent
                and node.parent.type == "expression_statement"
                or node.id in assigned
                and not call["possible_reads"]
            ):
                actions[block].append((i, subjects))

        versions = {}
        if direct and (block := _block(node)) is not None:
            identities = {
                slot: (block, source)
                for slot, source in direct.items()
                if calls[source]["scope"] == call["scope"]
            }
            versions = {
                slot: latest[key] for slot, key in identities.items() if key in latest
            }
            # A call can consume the very same instance through two slots.
            # Update its version only after resolving both inputs.
            for key in identities.values():
                latest[key] = i
        first, fields = _reads(call, locate, values, parts)
        if first:
            fields.add(tuple(first))
        for slot, producers in sources.items():
            for j in producers:
                if calls[j]["scope"] != call["scope"]:
                    continue
                whole = direct.get(slot) == j
                outputs[j]["consumers"].append(
                    {"call": i, "slot": slot, "kind": "direct" if whole else "derived"}
                )
                if whole:
                    outputs[j]["reads"].add((start, stop))

        outputs[i] = {
            "receiver": receiver,
            "direct": direct,
            "sources": sources,
            "previous": previous,
            "state": state,
            "read": first,
            "reads": fields,
            "consumers": [],
            "versions": versions,
        }
        if components:
            outputs[i]["components"] = components
    for i in order:
        event = outputs[i]
        event["reads"] = [
            list(span)
            for span in sorted(event["reads"], key=lambda span: (span[1], span[0]))
        ]
    return outputs
