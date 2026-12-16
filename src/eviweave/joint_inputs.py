"""Complete an unobserved cell at a consumer of a constructed value and data."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cache

from tree_sitter import Node

from .behavior_paths import (
    Contrast,
    Edit,
    _context,
    position,
    source_position,
    unchanged_at,
)
from .consumption import before_read, prior_uses
from .directed_index import _grammar
from .event_flow import _block, _origin
from .event_routes import _api, _sources
from .interventions import form, subject
from .observation_frontier import enclosing_branch
from .observation_gaps import HOSTS
from .observation_search import JointConditions
from .port_edits import _LITERAL


def _shape(node):
    """A closed data literal is portable. Keep field names and collection occupancy."""
    if node.has_error:
        return
    if _LITERAL.fullmatch(node.text) and b"${" not in node.text:
        return ("scalar", node.type)
    if node.type in {"array", "list", "tuple"}:
        if any(
            c.type == ","
            and (c.prev_sibling is None or c.prev_sibling.type in {",", "["})
            for c in node.children
        ):
            return
        shapes = {_shape(c) for c in node.named_children if c.type != "comment"}
        if None not in shapes:
            return (node.type, tuple(sorted(shapes)))
    if node.type in {"object", "dictionary"}:
        members = {}
        for pair in node.named_children:
            if pair.type == "comment":
                continue
            if pair.type != "pair":
                return
            key = pair.child_by_field_name("key")
            if (
                key.type not in {"property_identifier", "string", "number"}
                or key.text in members
            ):
                return
            child = _shape(pair.child_by_field_name("value"))
            if child is None:
                return
            members[key.text] = child
        return (node.type, tuple(sorted(members.items())))


def _children(node):
    if node.type in {"object", "dictionary"}:
        return {
            p.child_by_field_name("key").text: p.child_by_field_name("value")
            for p in node.named_children
            if p.type == "pair"
        }
    return dict(enumerate(c for c in node.named_children if c.type != "comment"))


def _graft(before, after):
    """Change exactly one switch or one empty collection. Preserve all siblings."""
    if {before.type, after.type} == {"true", "false"}:
        return after.text
    if before.type != after.type:
        return
    left, right = _children(before), _children(after)
    if before.type in {"list", "array", "tuple"} and not left and right:
        return after.text
    if not left or left.keys() != right.keys():
        return
    variants = [k for k in left if _shape(left[k]) != _shape(right[k])]
    if len(variants) != 1:
        return
    key = variants[0]
    child = left[key]
    if part := _graft(child, right[key]):
        return (
            before.text[: child.start_byte - before.start_byte]
            + part
            + before.text[child.end_byte - before.start_byte :]
        )


@dataclass(frozen=True)
class Use:
    at: tuple
    factory: tuple | None
    history: tuple
    context: tuple
    shape: tuple
    operand: tuple
    node: Node


def _closed_value(index, at, operand, origin):
    """Only inline a literal through a single-use chain of local aliases.

    Any other intervening reference could write to or expose a mutable value.
    Such a value can still be shown as evidence, without claiming its shape.
    """
    if operand == origin:
        return True
    if operand.type != "identifier" or _block(origin) != _block(operand):
        return False
    # Walk backwards across direct alias assignments. A copy keeps the
    # original alive, so check uses of every earlier name through the call.
    label, _ = at
    end = index.calls[at]["range"][1]
    node = operand
    while node != origin:
        if node.type != "identifier":
            return False
        rhs = next(
            (
                v
                for start, stop, v in reversed(index.definitions[label][node.text])
                if start < node.start_byte < stop
            ),
            None,
        )
        if not isinstance(rhs, Node) or _block(rhs) != _block(operand):
            return False
        # Chained assignment creates another live name before the literal.
        if (
            rhs.parent.type == "assignment"
            and rhs.parent.parent.type != "expression_statement"
        ) or rhs.parent.type == "assignment_expression":
            return False
        for start, stop in ((rhs.end_byte, node.start_byte), (node.end_byte, end)):
            if start >= stop or index.raw[label].find(node.text, start, stop) == -1:
                continue
            stack = [index.roots[label].named_descendant_for_byte_range(start, stop)]
            while stack:
                n = stack.pop()
                if (
                    n.type in {"identifier", "shorthand_property_identifier"}
                    and start <= n.start_byte
                    and n.end_byte <= stop
                    and n.text == node.text
                    and not (
                        n.parent.type == "keyword_argument"
                        and n.parent.child_by_field_name("name") == n
                    )
                ):
                    return False
                stack.extend(
                    c
                    for c in n.named_children
                    if c.end_byte > start and c.start_byte < stop
                )
        node = rhs
    return True


def _inputs(index, at):
    """Closed values on argument ports, preserving Python keyword identity."""
    for inp in index.calls[at]["inputs"]:
        slot = inp["slot"]
        if not slot.startswith("arg") or slot in index.events[at]["direct"]:
            continue
        operand, node = index.origin(at, slot)
        if operand.type == "keyword_argument":
            slot += "." + operand.child_by_field_name("name").text.decode()
            operand = operand.child_by_field_name("value")
            node = _origin(operand, index.definitions[at[0]])
        if (
            node.type
            in {
                "object",
                "dictionary",
                "list",
                "array",
                "tuple",
                "true",
                "false",
            }
            and _closed_value(index, at, operand, node)
            and (shape := _shape(node))
        ):
            yield slot, shape, (operand.start_byte, operand.end_byte), node


def _observations(index, targets):
    """Trace a read back to its possible joint inputs. Compare coverage at the
    same continuation and projection, not merely at a matching constructor.
    """

    @cache
    def step(at, role):
        # An omitted default observed with a different sibling operand does
        # not cover this continuation. Ignore the local name of the result.
        fixed = tuple(
            (slot, index.origin(at, slot)[1].text)
            for slot in index.operands(at)
            if slot != role
        )
        return _api(index, at), role, fixed, _context(index, at)

    routes = defaultdict(dict)
    for at, path, i in index.reverse.upstream(targets):
        # Earlier calls may mutate a result even when it is a free argument.
        if before_read(index, path):
            continue
        end = path.calls[-1]
        label = end[0]
        locate = index.roots[label].named_descendant_for_byte_range
        read = locate(*path.read)
        if (
            not index.events[at]["reads"]
            or "derived" in path.kinds[i:]
            or "state" in path.kinds[i:]
        ):
            continue
        node = locate(*index.calls[at]["range"])
        block = _block(node)
        if not block or _block(read) != block:
            continue
        # Only the first use of each successive result can be replayed
        # directly. A later use may require an intermediate state.
        steps = path.calls[i + 1 :]
        if any(
            _block(locate(*index.calls[p]["range"])) != block
            or role in index.events[p]["versions"]
            or not unchanged_at(index, source, index.calls[p]["range"][0])
            for source, p, role in zip(
                path.calls[i:-1], steps, path.slots[i:], strict=True
            )
        ):
            continue
        if not unchanged_at(index, end, read.start_byte):
            continue
        # A terminal call without an observed output consumes the result.
        # Observe its input there, before any external effects.
        if steps and not index.events[end]["reads"]:
            if not path.slots[-1].startswith("arg"):
                continue
            steps = steps[:-1]
        last = steps[-1] if steps else at
        observer = index.calls[last]["api"] + " result"
        projection = ""
        if read.type in {
            "attribute",
            "member_expression",
            "field_expression",
            "selector_expression",
            "index_expression",
            "subscript",
            "subscript_expression",
        }:
            base = read
            while base.type in {
                "attribute",
                "member_expression",
                "field_expression",
                "selector_expression",
                "index_expression",
                "subscript",
                "subscript_expression",
            }:
                base = base.named_child(0)
            projection = index.raw[label][base.end_byte : read.end_byte].decode()
            observer = read.text.decode()
        key = (
            _context(index, at),
            tuple(step(p, role) for p, role in zip(steps, path.slots[i:])),
            projection,
        )
        routes[at].setdefault(key, (steps, observer))
    return routes


def _donors(index, records, linked):
    """Collapse repeated copies only when both edit and ranking evidence agree.

    Keep the earliest occurrence in source order and one independent label
    for hosts that own it. Every original occurrence still counts as observed.
    """
    groups = defaultdict(list)
    for u in records:
        if u.at[0] in linked:
            groups[u.at].append(u)
            continue
        key = (
            u.context,
            u.node.text,
            index.calls[u.at]["api"],
            index.call(u.at),
            _context(index, u.at),
            form(index, subject(index, u.at)),
        )
        groups[key].append(u)
    for group in groups.values():
        if len(group) > 1:
            group.sort(key=lambda u: source_position(index, u.at))
        first = group[0]
        other = next((u for u in group if u.at[0] != first.at[0]), None)
        yield first, other


def joint_inputs(index, bindings=()):
    """Cross a data shape or switch with an independently witnessed condition.

    The fixed factor can be another input, an earlier use of this very object,
    or the recipe that built it. Only change the argument at the consumer.
    """

    @cache
    def recipe(factory):
        stages = _sources(index, factory) | {factory}
        operators = frozenset(_api(index, p) for p in stages)
        settings = frozenset(
            (_api(index, p), name, shape)
            for p in stages
            for name, shape, _, _ in _inputs(index, p)
        )
        return operators, settings

    groups = defaultdict(list)
    for at, event in index.events.items():
        label = at[0]
        if index.uses[label]["kind"] not in HOSTS:
            continue
        inputs = list(_inputs(index, at))
        if not inputs:
            continue
        locate = index.roots[label].named_descendant_for_byte_range
        node = locate(*index.calls[at]["range"])
        block = _block(node)
        if not block or node.has_error:
            continue
        roles = {}
        for slot, j in event["direct"].items():
            factory = label, j
            if _block(locate(*index.calls[factory]["range"])) != block:
                continue
            history = prior_uses(index, at, slot)
            predecessors = set(history)
            # A use inside another block might have advanced this object. Do
            # not turn a conditional action into a compulsory part of setup.
            if any(
                edge["kind"] == "direct"
                and (label, edge["call"]) not in predecessors
                and index.calls[label, edge["call"]]["range"][1] <= node.start_byte
                for edge in index.events[factory]["consumers"]
            ):
                continue
            order = tuple(
                (
                    _api(index, p),
                    tuple(
                        (k, v)
                        for k, v in index.operands(p).items()
                        if event["direct"][slot] != index.events[p]["direct"].get(k)
                    ),
                )
                for p in history
            )
            roles[slot] = factory, history, order, recipe(factory)
        if not event["direct"] and len(inputs) > 1:
            roles[None] = None, (), (), (frozenset(), frozenset())
        for role, (factory, history, order, (operators, settings)) in roles.items():
            for port, shape, span, value in inputs:
                fixed = tuple((k, s) for k, s, _, _ in inputs if k != port)
                context = operators, settings, order, fixed
                key = (
                    _grammar(index.uses[label]["path"]),
                    _api(index, at),
                    port,
                    role,
                    _api(index, factory) if factory else None,
                )
                groups[key].append(
                    Use(at, factory, history, context, shape, span, value)
                )
    groups = {
        key: rows
        for key, rows in groups.items()
        if len({r.shape for r in rows}) > 1 and len({r.context for r in rows}) > 1
    }
    targets = dict.fromkeys(u.at for rows in groups.values() for u in rows)
    # A missing field can also have a known value at the same boundary.
    # The other client licenses omission. Only transfer it when the host
    # actually consumes the result in a way missing from the omitted form.
    defaults = []

    @cache
    def omission(at):
        api = _api(index, at)
        # Unqualified local forwarders can belong to unrelated modules.
        if isinstance(api, str) and "." not in api:
            return at
        return api, tuple(
            (slot, index.origin(at, slot)[1].text) for slot in index.operands(at)
        )

    for row in bindings:
        if "default" not in row or not row["host"].startswith("U"):
            continue
        default = row["default"]
        if {row["explicit"].lower(), default["value"].lower()} != {"true", "false"}:
            continue
        host = row["host"], row["call"]
        donor = row["witness"]["label"], row["witness"]["call"]
        targets[host] = targets[donor] = None
        defaults.append((row, host, donor))
    # The first witness licenses the omission. A second use of the same
    # omitted form may already have exercised the host's entire continuation.
    omitted = {omission(d): [] for _, _, d in defaults}
    for api in dict.fromkeys(index.calls[d]["api"] for _, _, d in defaults):
        for at in index.by_api[api]:
            if (key := omission(at)) in omitted:
                omitted[key].append(at)
                targets[at] = None
    routes = _observations(index, targets)
    omissions = JointConditions(index)
    for key, uses in omitted.items():
        for at in uses:
            for route in routes[at]:
                omissions.cover(at, (key, route), None)
    for row, host, donor in defaults:
        for route, (steps, observer) in routes[host].items():
            if steps:
                omissions.observe(
                    host,
                    (omission(donor), route),
                    row["explicit"],
                    (row, host, donor, steps, observer),
                )

    def omit(cell):
        yield cell.evidence[2], None, None

    for (row, host, donor, steps, observer), _ in omissions.gaps(omit):
        default = row["default"]
        span = tuple(row["field_range"])
        setting = index.text(host[0], span)
        yield Contrast(
            host,
            donor,
            row["field"],
            f"Keep {host[0]}'s setup and real result passing through "
            + " then ".join(index.call(at) for at in steps)
            + ". Preserve the same objects and all other inputs.",
            f"Run {index.call(host)} including {setting}.",
            f"Omit only {setting} at {position(index.raw[host[0]], span[0])} as in {donor[0]}'s {index.call(donor)}. Leave the binding to the declared default.",
            f"Immediately capture {observer} after {index.call(steps[-1])} or the exact exit and stage.",
            kind="binding",
            consumer=steps[-1],
            window=(host, *steps),
            conditions=(("default", row["field"], default["value"]),),
            proof=(default["path"], default["line"], default["api"]),
            delta=Edit(setting, None, observer, span),
        )

    # A specific donor can carry a stronger execution, context flow or
    # source receipt. Keep these occurrences independent of their spelling.
    linked = set(index.observed)
    linked.update(b for _, b in index.relations)
    linked.update(label for pair in index.differences for label in pair)
    linked.update(p[0] for edges in index.dependencies.values() for _, _, p in edges)
    for (_, _, port, role, _), records in groups.items():
        donors = tuple(_donors(index, records, linked))
        cells = JointConditions(index)
        for use in records:
            for route, (following, observer) in routes[use.at].items():
                cells.observe(
                    use.at,
                    (
                        use.context,
                        index.reverse.held(use.at, port.partition(".")[0]),
                        route,
                    ),
                    use.shape,
                    (use, following, observer),
                )

        def changes(row, options=donors):
            host = row.evidence[0]
            a = host.at[0]
            for first, other_label in options:
                donor = first if first.at[0] != a else other_label
                if donor is None:
                    continue
                if host.context == donor.context or host.shape == donor.shape:
                    continue
                ops, _, order, fixed = host.context
                other, _, earlier, siblings = donor.context
                if not other <= ops or order[: len(earlier)] != earlier:
                    continue
                if tuple(k for k, _ in fixed) != tuple(k for k, _ in siblings):
                    continue
                value = _graft(host.node, donor.node)
                if value is None:
                    continue
                yield donor.at, donor.shape, (donor, value)

        for (host, following, observer), (donor, value) in cells.gaps(changes):
            a, b = host.at[0], donor.at[0]
            site = index.calls[host.at]
            op = site["api"]
            steps = (host.factory, *host.history) if host.factory else ()
            keep = f"Use {a}'s fresh setup per row. Preserve all other operands and binding identities."
            if host.factory:
                keep += f" Keep {index.call(host.factory)} as {role} of {op}."
            if host.history:
                keep += (
                    " On that same instance first preserve "
                    + " then ".join(index.call(p) for p in host.history)
                    + "."
                )
            node = index.roots[a].named_descendant_for_byte_range(*site["range"])
            if branch := enclosing_branch(node):
                cond, truth = branch
                keep += f" Preserve the branch where {cond.text.decode()} is {truth}."
            before, after = host.node.text.decode(), value.decode()
            where = position(index.raw[a], host.operand[0])
            continuation = ""
            if following:
                continuation = (
                    " Pass each actual result on through "
                    + " then ".join(index.call(p) for p in following)
                    + "."
                )
            yield Contrast(
                host.at,
                donor.at,
                port,
                keep,
                f"Call {index.call(host.at)} with {port} = {before} at {where}.",
                f"At that same input use {after} from {b}, preserving the other conditions in {a}.",
                f"Execute each step once.{continuation} Immediately capture {observer} and the complete public return, including nested data, or the exact exception and stage before recovery.",
                kind="joint",
                consumer=following[-1] if following else host.at,
                window=(*steps, host.at, *following),
                delta=Edit(before, after, observer, host.operand),
            )
