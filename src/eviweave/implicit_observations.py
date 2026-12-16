"""Keep the observation of a captured write when omitting an optional argument."""

from collections import defaultdict
from functools import cache

from .anchors import _nodes
from .behavior_paths import Contrast, Edit, position
from .consumption import Consumption, prior_uses
from .directed_index import _grammar
from .event_flow import _block
from .event_routes import _api
from .exit_windows import _next
from .joint_inputs import _shape
from .observation_search import JointConditions
from .program_bindings import JavaScriptBindings


def _capture(index, at, bindings):
    """Find a variable read after the action and written in a supplied closure.

    Follow local factory references from the receiver's preparation. A
    lexical capture is a possible effect only, not proof of callback entry.
    """
    label, _ = at
    locate = index.roots[label].named_descendant_for_byte_range
    node = locate(*index.calls[at]["range"])
    awaited = node.parent.type == "await_expression"
    stmt = node.parent.parent if awaited else node.parent
    if stmt.type != "expression_statement":
        return
    check = _next(stmt)
    if not check or check.type != "expression_statement":
        return
    # Only snapshot a scalar already passed to a local observer, never its check.
    block = stmt.parent
    receiver = (label, index.events[at]["receiver"])
    history = prior_uses(index, at, "receiver")
    if not history or any(
        _block(locate(*index.calls[p]["range"])) != block for p in (receiver, *history)
    ):
        return
    symbols = bindings(label)

    def key(n):
        return symbols.key(n.text.decode(), n)

    reads = {
        key(n): n
        for n in _nodes(check)
        if n.type == "identifier" and n.parent.type == "arguments"
    }
    if not reads:
        return
    local = {}
    for part in block.named_children:
        if part == stmt:
            break
        if part.type in {"lexical_declaration", "variable_declaration"}:
            for d in part.named_children:
                name = d.child_by_field_name("name")
                value = d.child_by_field_name("value")
                if name and name.type == "identifier" and value:
                    local[symbols.key(name.text.decode(), name, declaration=True)] = (
                        value
                    )
    pending = [locate(*index.calls[p]["range"]) for p in history]
    seen = set()
    while pending:
        root = pending.pop()
        if root in seen:
            continue
        seen.add(root)
        for n in _nodes(root):
            if n.type != "identifier":
                continue
            ref = key(n)
            if ref not in local:
                continue
            value = local[ref]
            if value.type in {"arrow_function", "function_expression"}:
                pending.append(value)
            if ref not in reads or value.type not in {
                "true",
                "false",
                "number",
                "string",
            }:
                continue
            if (
                n.parent.type
                not in {
                    "assignment_expression",
                    "augmented_assignment_expression",
                    "update_expression",
                }
                or n.parent.named_child(0) != n
            ):
                continue
            scope = n.parent
            while scope != block and scope.type not in {
                "arrow_function",
                "function_expression",
            }:
                scope = scope.parent
            if scope != block and (awaited or not scope.text.startswith(b"async")):
                return reads[ref], history, awaited


def implicit_observations(index, paths):
    """A procedure can affect an existing observation without returning it."""

    @cache
    def bindings(label):
        return JavaScriptBindings(index.raw[label], index.roots[label])

    peers = defaultdict(dict)
    explicit = {}
    targets = dict.fromkeys(path.calls[-1] for path in paths)
    # Both labels can supply a signature, only a client may host the action.
    js = {
        label
        for label in index.by_label
        if _grammar(index.uses[label]["path"]) in {".ts", ".tsx"}
    }
    for at in index.calls:
        label = at[0]
        if (
            label not in js
            or index.events[at]["receiver"] is None
            or index.events[at]["read"]
        ):
            continue
        factory = (label, index.events[at]["receiver"])
        key = (_api(index, factory), _api(index, at))
        call = index.roots[label].named_descendant_for_byte_range(
            *index.calls[at]["range"]
        )
        args = call.child_by_field_name("arguments")
        if not args or args.has_error:
            continue
        values = [a for a in args.named_children if a.type != "comment"]
        if not values:
            peers[key].setdefault(label, []).append(at)
        elif at in targets and len(values) == 1 and _shape(values[0]):
            explicit[at] = key, args

    @cache
    def setup(at):
        if not (point := _capture(index, at, bindings)):
            return
        observed, history, wait = point
        read = observed.text.decode()
        path = Consumption(
            (*history, at),
            ("receiver",) * len(history),
            ("state",) * len(history),
            observed.byte_range,
        )
        if not index.reverse.extend(path):
            return
        if any(index.calls[p]["api"] == index.calls[at]["api"] for p in history):
            return
        # Include the setup leading into the operation. Equal method names
        # alone cannot establish equal callback definitions.
        label = at[0]
        end = index.calls[at]["range"][0]
        stmt = index.roots[label].named_descendant_for_byte_range(
            *index.calls[at]["range"]
        )
        return (
            read,
            history,
            wait,
            index.raw[label][_block(stmt).start_byte : end].strip(),
            path,
        )

    cells = JointConditions(index)
    for key in dict.fromkeys(key for key, _ in explicit.values()):
        for uses in peers[key].values():
            for peer in uses:
                if known := setup(peer):
                    cells.cover(peer, (key, known[0], known[2], known[3]), None)
    for at, (key, args) in explicit.items():
        if peers[key] and (point := setup(at)):
            read, _, wait, context, _ = point
            cells.observe(
                at, (key, read, wait, context), index.call(at), (at, args, point)
            )

    def omissions(row):
        for uses in peers[row.fixed[0]].values():
            yield uses[0], None, uses[0]

    for (at, args, point), other in cells.gaps(omissions, first=True):
        label = at[0]
        read, history, wait, _, path = point
        start, stop = args.start_byte + 1, args.end_byte - 1
        left, right = index.calls[at]["range"]
        raw = index.raw[label]
        omitted = (raw[left:start] + raw[stop:right]).decode()
        yield Contrast(
            at,
            other,
            "arg0",
            f"Repeat {label}'s setup through {index.call(history[-1])} once in each fresh row. Retain all registered actions, their timing and the original receiver. Reset the captured {read} with the rest of the setup.",
            f"At {position(raw, left)} use {index.call(at)}.",
            f"Omit just that operand as in {other[0]}'s {index.call(other)}. Invoke {omitted} in the same position on the prepared receiver.",
            ("Await completion. " if wait else "")
            + f"Immediately snapshot the captured {read} before the next action or check. Record any exception.",
            window=(*history, at),
            observation=path,
            kind="binding",
            conditions=(("captured_write", read),),
            requirements=(("capture", read), ("argument_counts", [1, 0])),
            assumption="The caller's prepared callback runs during the operation.",
            delta=Edit(raw[start:stop].decode(), None, read, (start, stop)),
        )
