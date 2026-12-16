"""Transfer a field observation across an existing progress boundary.

The host checks the same state marker before and after making progress.
Another use with the same setup operation and event prefix checks a
second field only later. Measure that field at the earlier checkpoint.
"""

from collections import defaultdict
from dataclasses import dataclass

from .behavior_paths import Contrast, Edit, position
from .consumption import Consumption
from .event_flow import _block
from .exit_windows import _next, _reads
from .observation_gaps import HOSTS
from .observation_search import JointConditions
from .program_ranking import _terms


@dataclass
class _Trace:
    setup: tuple
    start: tuple
    subject: str
    steps: list
    reads: dict


def step_name(expr, *, on_owner):
    """Name a progress statement independently of its local receiver binding.

    Distinguish successive waits on the same clock with different literal
    delays. Other arguments can be locally bound in the new test.
    """
    wait = expr.type in {"await", "await_expression"}
    call = expr.named_child(0) if wait else expr
    fn = call.child_by_field_name("function")
    if on_owner:
        fn = fn.child_by_field_name("attribute") or fn.child_by_field_name("property")
    args = call.child_by_field_name("arguments")
    values = [
        arg.text.decode()
        if arg.type in {"number", "integer", "float", "string"}
        else "_"
        for arg in args.named_children
        if arg.type != "comment"
    ]
    return (
        ("await " if wait else "")
        + ("<owner>." if on_owner else "")
        + fn.text.decode()
        + "("
        + ", ".join(values)
        + ")"
    )


def _steps(index, trace):
    for _, statement, ref in trace.steps:
        same = ref and index.events[ref]["receiver"] == trace.setup[1]
        yield step_name(statement.named_child(0), on_owner=same)


def _traces(index):
    seen = set()
    for at, event in index.events.items():
        label = at[0]
        if event["receiver"] is None or index.uses[label]["kind"] not in HOSTS:
            continue
        setup = label, event["receiver"]
        if setup in seen:
            continue
        root = index.roots[label]
        created = root.named_descendant_for_byte_range(*index.calls[setup]["range"])
        action = root.named_descendant_for_byte_range(*index.calls[at]["range"])
        statement = action.parent
        awaited = statement.type in {"await", "await_expression"}
        if awaited:
            statement = statement.parent
        if statement.type != "expression_statement" or statement.parent != _block(
            created
        ):
            continue
        # Only the first direct action on the live object starts a timeline.
        seen.add(setup)
        receiver = index.operands(at)["receiver"]
        steps = []
        reads = defaultdict(dict)
        while (statement := _next(statement)) and statement.type in {
            "expression_statement",
            "assert_statement",
        }:
            expr = statement.named_child(0)
            wait = expr.type in {"await", "await_expression"}
            if wait:
                expr = expr.named_child(0)
            if expr.type in {"call_expression", "call"}:
                ref = index.location.get((label, (expr.start_byte, expr.end_byte)))
                same = ref and index.events[ref]["receiver"] == setup[1]
                if wait or same:
                    callee = expr.child_by_field_name("function").text
                    # Framework clock advances need not have an API receipt.
                    steps.append(
                        (
                            (wait, index.calls[ref]["api"] if same else callee),
                            statement,
                            ref,
                        )
                    )
                    continue
            fields = list(_reads(statement, created, index.definitions[label]))
            if not fields or None in fields:
                break
            for field in fields:
                if not field.startswith(("_", "#")):
                    reads[len(steps)].setdefault(field, statement.start_byte)
        if reads and (late := max(reads)):
            # Initial action and progress into the last state must match.
            key = (
                index.calls[setup]["api"],
                index.calls[at]["api"],
                awaited,
                steps[late - 1][0],
            )
            yield key, _Trace(setup, at, receiver, steps[:late], dict(reads))


def _missing(host, peer):
    """Locate the last shared checkpoint before the donor field is read."""
    late, stop = len(host.steps), len(peer.steps)
    prefix = 0
    for x, y in zip(host.steps, peer.steps):
        if x[0] != y[0]:
            break
        prefix += 1
    common = host.reads[late].keys() & peer.reads[stop].keys()
    for early in reversed(host.reads):
        if early >= prefix:
            continue
        marker = next((f for f in host.reads[early] if f in common), None)
        if marker is None:
            continue
        for field, source in peer.reads[stop].items():
            if any(field in snapshot for snapshot in host.reads.values()):
                continue
            if any(
                field in snapshot for t, snapshot in peer.reads.items() if t <= early
            ):
                continue
            yield marker, early, field, source
        return


def _schedule(index, trace):
    """Compare the actual calls, allowing a different local receiver name."""

    def arguments(at):
        return tuple(
            (slot, index.origin(at, slot)[1].text)
            for slot in index.operands(at)
            if slot != "receiver"
        )

    return (
        index.call(trace.setup),
        arguments(trace.setup),
        arguments(trace.start),
        *(
            (event, arguments(ref) if ref else statement.text)
            for event, statement, ref in trace.steps
        ),
    )


def windows(index):
    groups = defaultdict(list)
    for key, trace in _traces(index):
        groups[key].append(trace)
    cells = JointConditions(index)
    for key, group in groups.items():
        for trace in group:
            # A field must survive the same prefix and be present at both
            # checkpoints. Never combine two different prior histories.
            late = len(trace.steps)
            schedule = _schedule(index, trace)
            for early, readings in trace.reads.items():
                if early >= late:
                    continue
                fixed = key, schedule, early
                joint = frozenset(readings.keys() & trace.reads[late].keys())
                for marker in sorted(joint):
                    cells.observe(
                        trace.start,
                        fixed,
                        marker,
                        (trace, marker, early),
                        joint,
                        required=frozenset({marker}),
                    )

    def additions(row):
        host, marker, early = row.evidence
        for peer in groups[row.fixed[0]]:
            if peer.start[0] == row.at[0]:
                continue
            for shared, boundary, field, location in _missing(host, peer):
                if (
                    marker == shared
                    and early == boundary
                    and _terms(field) & index.request
                ):
                    yield peer.start, field, (peer, field, location)

    for (host, marker, early), (peer, field, source) in cells.gaps(additions):
        label, donor = host.start[0], peer.start[0]
        late = len(host.steps)
        start = host.reads[early][marker]
        where = position(index.raw[label], start)
        end = position(index.raw[label], host.reads[late][marker])
        there = position(index.raw[donor], source)
        advance = host.steps[early][1].text.decode()
        name = host.subject + "." + field
        snapshot = host.subject + "." + marker
        yield Contrast(
            host.start,
            peer.start,
            "observe " + field,
            f"Keep {label}'s exact setup, inputs, {index.call(host.start)} and full schedule. Preserve the same {host.subject} within each row and the original waits and readings.",
            f"At the later {snapshot} check ({end}) also snapshot {name}, using {donor}'s {peer.subject}.{field} read at {there}.",
            f"Keep that late check. Also snapshot {name} at the earlier {snapshot} check ({where}), immediately before progressing to {advance}",
            f"Record {name} with the live {snapshot} at each indicated point. Save actual values, missing fields or read errors immediately. Never repeat an action to obtain a snapshot.",
            window=(host.setup, *(r for _, _, r in host.steps if r)),
            delta=Edit(None, name, name, (start, start)),
            kind="observation",
            requirements=(
                (
                    "checkpoint",
                    {
                        "marker": marker,
                        "field": field,
                        "early": early,
                        "steps": list(_steps(index, host)),
                    },
                ),
            ),
        )


def _publications(index):
    """Map a registered callback to literal notifications in its own scope."""
    for label, sites in index.by_label.items():
        if index.uses[label]["kind"] != "production_callback":
            continue
        root = index.roots[label]
        for at in sites:
            node = root.named_descendant_for_byte_range(*index.calls[at]["range"])
            if node.type != "call_expression":
                continue
            args = node.child_by_field_name("arguments")
            sink = node.child_by_field_name("function")
            first = args.named_child(0) if args.named_child_count else None
            if sink.type != "identifier" or not first or first.type != "string":
                continue
            callback = node.parent
            while callback and callback.type not in {
                "function_expression",
                "arrow_function",
                "function_declaration",
            }:
                callback = callback.parent
            if not callback or callback.parent.type != "arguments":
                continue
            owner = callback.parent.parent.child_by_field_name("function")
            if not owner or owner.type != "member_expression":
                continue
            obj = owner.child_by_field_name("object")
            prop = owner.child_by_field_name("property")
            if obj.type == "identifier":
                scope = _block(callback.parent.parent)
                yield (
                    (label, scope, obj.text, sink.text),
                    prop.text,
                    first.text[1:-1],
                    at,
                )


def _mentions(index, label, node, name):
    stack = [node]
    while stack:
        cur = stack.pop()
        if (
            cur.type in {"identifier", "property_identifier"}
            and cur.text == name
            and index.live_range(label, cur.byte_range)
        ):
            return True
        if cur.type != "comment":
            stack.extend(cur.named_children)
    return False


def _notification_reads(index, host, sites, sinks):
    """Walk each statement list backwards from its final observed notifications.

    A test assertion may have no operation-site receipt. Keep the read's exact
    byte interval and link only adjacent actions on one dispatcher in its block.
    """
    blocks = defaultdict(dict)
    root = index.roots[host]
    for at in sites:
        call = root.named_descendant_for_byte_range(*index.calls[at]["range"])
        if call.type != "call_expression" or call.parent.type != "expression_statement":
            continue
        fn = call.child_by_field_name("function")
        if fn and fn.type == "member_expression" and not fn.has_error:
            blocks[call.parent.parent][call.parent] = (
                at,
                fn.child_by_field_name("object").text,
                fn.child_by_field_name("property").text,
            )
    for block, actions in blocks.items():
        if len(actions) < 2:
            continue
        reads = {}
        for stmt in reversed(block.named_children):
            if stmt.type != "expression_statement":
                continue
            expr = stmt.named_child(0)
            if (
                expr.type != "call_expression"
                or expr.has_error
                or not index.live_range(host, expr.byte_range)
            ):
                continue
            if reads and stmt in actions and (next_action := actions.get(_next(stmt))):
                early, receiver, start = actions[stmt]
                late, other, end = next_action
                if receiver == other and start != end:
                    yield early, late, start, end, reads
            for arg in expr.child_by_field_name("arguments").named_children:
                if arg.type == "string":
                    value = arg.text[1:-1]
                    for sink in sinks.get(value, ()):
                        if _mentions(index, host, expr, sink):
                            reads[sink, value] = expr.byte_range


def _publication_paths(index):
    """Resolve a later read to a registered publisher and preceding callback."""
    routes = defaultdict(lambda: defaultdict(dict))
    for key, method, value, at in _publications(index):
        routes[key][method].setdefault(value, at)
    by_end = defaultdict(list)
    sinks = defaultdict(set)
    for (_, _, namespace, sink), methods in routes.items():
        if len(methods) > 1:
            for name, messages in methods.items():
                by_end[name].append((namespace, sink, methods, messages))
                for value in messages:
                    if value:
                        sinks[value].add(sink)
    if not sinks:
        return
    for host, sites in index.by_label.items():
        if not host.startswith("U") or index.uses[host]["kind"] not in HOSTS:
            continue
        for early, late, start, end, reads in _notification_reads(
            index, host, sites, sinks
        ):
            for namespace, sink, methods, messages in by_end.get(end, ()):
                if start not in methods or not _mentions(
                    index, host, index.roots[host], namespace
                ):
                    continue
                for value, source in messages.items():
                    span = reads.get((sink, value))
                    if not span or value in methods[start]:
                        continue
                    path = Consumption(
                        (early, late), ("publication",), ("event",), span
                    )
                    if index.reverse.extend(path):
                        yield path, source, start, sink.decode(), value.decode()


def callback_windows(index):
    """A later callback can mask an earlier missing publication to the same sink."""
    anchors = tuple(_publication_paths(index))
    for observation, source, start, sink, value in anchors:
        observer = f"{sink}({value!r})"
        early, late = observation.calls
        host, label = early[0], source[0]
        before, after = index.call(early), index.call(late)
        boundary = index.calls[early]["range"][1]
        later = index.roots[host].named_descendant_for_byte_range(
            *index.calls[late]["range"]
        )
        yield Contrast(
            early,
            source,
            "observe " + observer,
            f"Keep {host}'s full setup, state changes and callback arguments. The adjacent callbacks use the same dispatcher. In {label} they publish via {sink}. Keep the original order and number of calls.",
            f"Run the full sequence including {before} then {after}. Take the original final observation.",
            f"Repeat on fresh state. Also take that same observation immediately after {before}, before the first {after}.",
            f"Snapshot the number and order of actual {observer} notifications at each indicated point before cleanup. Do not call the publisher to obtain a reading.",
            window=(early, late),
            observation=observation,
            kind="observation",
            requirements=(
                ("method", start.decode()),
                (
                    "checkpoint",
                    {
                        "marker": None,
                        "field": None,
                        "early": 0,
                        "steps": [step_name(later, on_owner=True)],
                    },
                ),
            ),
            delta=Edit(None, observer, observer, (boundary, boundary)),
        )
