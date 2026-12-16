"""Move an observer's creation across preparation of the state it reads.

The host samples the same expression around a witnessed action. Another
trace can demonstrate an earlier registration order without having the
host's baseline sample. Move only that independent declaration.
"""

from collections import defaultdict
from posixpath import dirname, join, normpath, splitext

from .behavior_paths import Contrast, Edit, position
from .event_flow import _block
from .observation_gaps import HOSTS
from .role_alignment import alignment


def _sources(index, at):
    """Exact operand producers, including the producer of a local callable."""
    found = set()
    stack = [at]
    while stack:
        step = stack.pop()
        for j in index.events[step]["direct"].values():
            producer = at[0], j
            if producer not in found:
                found.add(producer)
                stack.append(producer)
    return found


def _api(index, at):
    """Compare relative and absolute references to the same module entry."""
    api = index.calls[at]["api"]
    module, _, name = api.rpartition(".")
    if module.startswith(("./", "../", "/")):
        path = normpath(join(dirname(index.uses[at[0]]["path"]), module))
        stem, ext = splitext(path)
        if ext in {".js", ".ts", ".tsx", ".jsx"}:
            path = stem
        return path.removesuffix("/index"), name
    return api


def _declaration(index, at):
    call = index.roots[at[0]].named_descendant_for_byte_range(*index.calls[at]["range"])
    parent = call.parent
    if not parent or parent.type not in {"variable_declarator", "assignment"}:
        return
    name = parent.child_by_field_name("name") or parent.child_by_field_name("left")
    stmt = parent.parent
    if (
        not call.has_error
        and name.type == "identifier"
        and (parent.child_by_field_name("value") or parent.child_by_field_name("right"))
        == call
        and stmt.type in {"lexical_declaration", "expression_statement"}
        and stmt.named_child_count == 1
    ):
        return stmt


def _same(index, at, expected, mapping):
    if mapping is None:
        return index.call(at) == index.call(expected)
    return at == mapping[expected]


def _earlier(index, matches, last, factory, anchor, align):
    """Find the same observer already available before state preparation."""
    receiver = last[0], index.events[last]["receiver"]
    donor = None
    for peer in matches:
        if peer[0] == last[0]:
            continue
        event = index.events[peer]
        if _api(index, (peer[0], event["receiver"])) != _api(index, receiver):
            continue
        mapping = align(last, peer) if align else None
        if align and not mapping:
            continue
        deps = _sources(index, peer)
        early = [
            p
            for p in deps
            if _same(index, p, factory, mapping)
            and _api(index, p) == _api(index, factory)
        ]
        steps = [
            p
            for p in deps
            if index.events[p]["receiver"] == event["receiver"]
            and _same(index, p, anchor, mapping)
        ]
        if len(early) != 1 or len(steps) != 1:
            continue
        source = _declaration(index, early[0])
        before = _declaration(index, steps[0])
        if (
            not source
            or not before
            or source.parent != before.parent
            or source.end_byte > before.start_byte
        ):
            continue
        # An order-only witness can license moving the factory, but cannot
        # displace an aligned action or prove the whole interval redundant.
        if align and not align(last, peer, interval=True):
            if donor is None:
                donor = peer
            continue
        if event["previous"] is not None and event["state"]:
            # This trace already combines the earlier order with two samples.
            return
        donor = peer
    return donor


def event_routes(index, *, align=None):
    compare = alignment(index, _api, align) if align is not None else None

    def read_key(at):
        if index.syntax_key is None:
            return index.call(at)
        root = index.roots[at[0]]
        return index.syntax_key(
            root.named_descendant_for_byte_range(*index.calls[at]["range"])
        )

    reads = defaultdict(list)
    peers = defaultdict(list)
    for at in index.reverse.paths:
        event = index.events[at]
        if (
            event["read"]
            and event["receiver"] is not None
            and index.uses[at[0]]["kind"] in HOSTS
        ):
            reads[read_key(at)].append(at)
            if compare:
                peers[_api(index, at)].append(at)

    for key, matches in reads.items():
        if len(matches) < (2 if compare else 3):
            continue
        for last in matches:
            label = last[0]
            event = index.events[last]
            if (
                not label.startswith("U")
                or event["previous"] is None
                or not event["state"]
            ):
                continue
            first = label, event["previous"]
            if not index.events[first]["read"] or read_key(first) != key:
                continue
            expr = index.call(last)
            # Find the state preparation that also supplies an operand of
            # the observer. Do not move the state, its owner, or its inputs.
            actions = [(label, i) for i in event["state"]]
            state = set().union(*(_sources(index, p) for p in actions))
            shared = _sources(index, first) & _sources(index, last)
            prep = sorted(
                (
                    p
                    for p in shared & state
                    if index.events[p]["receiver"] == event["receiver"]
                ),
                key=lambda p: index.calls[p]["range"][0],
            )
            if not prep or not (start := _declaration(index, prep[0])):
                continue
            block = _block(start)
            if (
                block is None
                or _block(
                    index.roots[label].named_descendant_for_byte_range(
                        *index.calls[first]["range"]
                    )
                )
                != block
            ):
                continue
            for factory in sorted(shared - state):
                if index.operands(factory) or not (
                    stmt := _declaration(index, factory)
                ):
                    continue
                if (
                    stmt.parent != block
                    or start.end_byte >= stmt.start_byte
                    or stmt.end_byte > index.calls[first]["range"][0]
                ):
                    continue
                # Restrict the crossed region to the existing state recipe.
                crossed = {node for p in state if (node := _declaration(index, p))}
                between = [
                    s
                    for s in block.named_children
                    if start.start_byte <= s.start_byte < stmt.start_byte
                    and s.type != "comment"
                ]
                if not between or any(s not in crossed for s in between):
                    continue
                group = peers[_api(index, last)] if compare else matches
                donor = _earlier(index, group, last, factory, prep[0], compare)
                if donor is None:
                    continue
                declaration = stmt.text.decode()
                step = start.text.decode()
                change = ", then ".join(index.call(p) for p in actions)
                where = position(index.raw[label], start.start_byte)
                yield Contrast(
                    last,
                    donor,
                    "creation order",
                    f"Keep {label}'s setup and all inputs on fresh objects per row. Preserve the first {expr}, then {change}, then {expr} again, using the same instances within each row.",
                    f"Keep {declaration} in its original position after {between[-1].text.decode()}",
                    f"Move only {declaration} immediately before {step} ({where}), borrowing the earlier construction order from {donor[0]}. Keep both observations.",
                    f"Record the complete result of {expr} immediately before and after {change}. For collections record actual membership and identities at each point. Do not defer or repeat the reads.",
                    kind="order",
                    window=(*prep, factory, first, *actions, last),
                    delta=Edit(
                        declaration,
                        "before " + step,
                        expr,
                        (stmt.start_byte, stmt.end_byte),
                    ),
                )


def first_reads(index):
    """Move an independent producer across a same-owner state installation.

    The consumer uses the producer's result and the state installation shares
    an input with that consumer. A second trace witnesses the reverse ordering.
    Only move adjacent, independent declarations before the first observation.
    """
    orders = defaultdict(list)
    for read in index.reverse.paths:
        event = index.events[read]
        if event["previous"] is not None or event["receiver"] is None:
            continue
        label = read[0]
        node = index.roots[label].named_descendant_for_byte_range(
            *index.calls[read]["range"]
        )
        block = _block(node)
        if not block:
            continue
        deps = _sources(index, read)
        for observed in deps:
            creator = index.events[observed]["direct"].get("callable")
            if creator is None:
                continue
            factory = label, creator
            declaration = _declaration(index, factory)
            if not declaration or declaration.parent != block:
                continue
            # A preparation must be on the reader's receiver, before the read.
            for setup in index.by_label[label]:
                if (
                    index.events[setup]["receiver"] != event["receiver"]
                    or setup in deps
                ):
                    continue
                call = index.calls[setup]
                if call["range"][1] > node.start_byte:
                    continue
                stmt = _declaration(index, setup)
                if (
                    not stmt
                    or stmt.parent != block
                    or factory in _sources(index, setup)
                    or setup in _sources(index, factory)
                ):
                    continue
                key = (
                    _api(index, (label, event["receiver"])),
                    _api(index, read),
                    _api(index, factory),
                    _api(index, setup),
                )
                orders[key].append((read, setup, factory, stmt, declaration, deps))
    for rows in orders.values():
        early = [r for r in rows if r[4].end_byte <= r[3].start_byte]
        if not early:
            continue
        for read, setup, factory, stmt, declaration, deps in rows:
            label = read[0]
            if not label.startswith("U") or not index.events[read]["read"]:
                continue
            if stmt.next_named_sibling != declaration or index.calls[factory]["inputs"]:
                continue
            shared = (_sources(index, setup) & deps) - {
                (label, index.events[read]["receiver"])
            }
            if not shared:
                continue
            donor = next((r for r in early if r[0][0] != label), None)
            if donor is None or any(
                index.call(r[1]) == index.call(setup)
                and index.call(r[0]) == index.call(read)
                for r in early
            ):
                continue
            make = declaration.text.decode()
            install = stmt.text.decode()
            observe = index.call(read)
            yield Contrast(
                read,
                donor[0],
                "creation order",
                f"Use {label}'s fresh setup and the same values for both declarations. Keep the original receiver and the installed state alive up to {observe}. No preliminary call to that consumer.",
                f"Execute {install} then {make} as written.",
                f"Borrow {donor[0][0]}'s earlier producer order. Execute {make} immediately before {install} with the full original operands. Do not split the installation into later updates.",
                f"Immediately execute {observe} for the first time. Save the complete result including actual identities and membership of the installed value, or the thrown error before any further calls.",
                kind="order",
                window=(setup, factory, read),
                delta=Edit(
                    install + " " + make,
                    make + " " + install,
                    observe,
                    (stmt.start_byte, declaration.end_byte),
                ),
            )
