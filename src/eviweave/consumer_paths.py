"""Find alternative bindings at an observation boundary.

An input can be supplied by an enclosing scope, a previous write, or the
operands of another consumer. Never conflate two objects solely by name.
"""

import ast
from collections import defaultdict
from hashlib import sha256
from itertools import combinations
from posixpath import dirname, join, normpath

from .behavior_paths import Contrast, Edit, position
from .consumption import Consumption
from .directed_index import _grammar
from .js_public_identity import _imports
from .material_behavior import original_coordinates
from .port_edits import _objects, _ports
from .program_ranking import _terms
from .python_environment import _captures, _module_imports
from .reference_observations import _span_fn
from .role_alignment import syntax_key
from .semantic_selection.context_order import ModuleState, _observers, _program_orders
from .semantic_selection.event_handoff import Program, _statement


def scoped_inputs(index, bindings):
    """A local input and its enclosing namesake always coincide. Substitute
    an independent instance into the same hole, then let the context supply it.
    """
    for r in bindings:
        if (
            "outer" not in r
            or not r["payload"]
            or "witness" not in r
            or r["outer"]["value"] != r["explicit"]
        ):
            continue
        w = r["witness"]
        at = host, _j = w["label"], w["call"]
        donor = r["host"]
        if not host.startswith("U") or not index.events[at]["read"]:
            continue
        outer = r["outer"]["field_range"]
        loc = position(index.raw[donor], index.calls[donor, r["call"]]["range"][0])
        enclosing = index.text(donor, outer)
        local = index.text(host, w["field_range"])
        yield Contrast(
            at,
            (donor, r["call"]),
            r["field"],
            f"Use {donor}'s entire enclosing input with {enclosing} at {position(index.raw[donor], outer[0])} and its original call at {loc}. Preserve parent settings, siblings, and all other arguments for that same row.",
            f"Replace only the nested value at {position(index.raw[donor], r['owner_range'][0])} with the complete standalone {r['slot']} of {host} at {position(index.raw[host], w['owner_range'][0])}, including its contents and {local}.",
            f"In that transplanted value omit only {local}. Keep the surrounding {enclosing} and all contents unchanged.",
            f"Immediately on completion of {r['api'].rsplit('.', 1)[-1]} in each row, capture its full result using {host}'s observation. Preserve exact positions and spacing in textual results.",
            kind="binding",
            delta=Edit(
                local,
                None,
                r["api"] + " return",
                tuple(w["field_range"]),
                tuple(r["owner_range"]),
            ),
        )


def lexical_inputs(index):
    """Names read by a language-level consumer are implicit input ports."""
    imports = defaultdict(list)
    for (name, module), label, statement in _module_imports(index):
        imports[name].append((module, label, statement))
    for host, i in index.ids.items():
        p = index.programs[i]
        if not host.startswith("U") or not p["path"].endswith(".py"):
            continue
        if any(
            r["kind"] == "program_projection_parse_error"
            for r in index.sites[i]["issues"]
        ):
            continue
        span = _span_fn(p["text"])
        for consumer, source, definition, _, check in _captures(
            index, host, (index.calls[at] for at in index.by_label.get(host, ()))
        ):
            name, api = source.func.id, consumer.func.id
            at = index.location[host, tuple(span(consumer))]
            for module, donor, statement in imports[name]:
                if donor == host or module != ".".join(definition[:-1]):
                    continue
                yield Contrast(
                    at,
                    (donor, None),
                    name,
                    f"Use {host}'s setup before {ast.unparse(consumer)} at L{consumer.lineno} including {ast.unparse(source)}. Compute {ast.unparse(consumer.args[0])} once. Copy the full original globals and locals into two independent namespaces.",
                    f"Run {api} on that saved input with {name} bound to {'.'.join(definition)} as in {host}.",
                    f"Only in the second consumer's namespace, replace {name} with the module from {donor}'s `{statement}`. Run {api} on the identical saved input, keeping all other bindings.",
                    f"Immediately record each {api} outcome, including any exception type and message. "
                    + (
                        f"On success record {check} using that result, without asserting."
                        if check
                        else "On success record completion and the type of the returned value."
                    ),
                    kind="binding",
                    window=(index.location[host, tuple(span(source))],),
                    delta=Edit(
                        ".".join(definition),
                        module,
                        check or api + " result",
                        tuple(span(consumer)),
                    ),
                )


def _observation(program, sites, span, root):
    """Extend a witnessed member to the actual read, without adding actions."""
    offset = 0
    for lo, hi in program["ranges"]:
        if lo <= span[0] < span[1] <= hi:
            start, end = offset + span[0] - lo, offset + span[1] - lo
            limit = offset + hi - lo
            break
        offset += hi - lo + 1
    else:
        return None
    node = root.named_descendant_for_byte_range(start, end)
    if node.type != "member_expression" or node.byte_range != (start, end):
        return None
    parent = node.parent
    if (
        parent.type == "call_expression"
        and parent.child_by_field_name("function") == node
    ):
        if not any(tuple(site["range"]) == parent.byte_range for site in sites):
            return None
        node = parent
    while parent := node.parent:
        if parent.type in {"parenthesized_expression", "non_null_expression"}:
            node = parent
            continue
        if parent.child_by_field_name("object") != node:
            break
        if parent.type == "subscript_expression":
            if parent.child_by_field_name("index").type not in {"number", "string"}:
                return None
        elif parent.type != "member_expression":
            return None
        node = parent
    if parent and parent.child_by_field_name("function") == node:
        return None
    if offset <= node.start_byte and node.end_byte <= limit and not node.has_error:
        return node


def _option_calls(index):
    """Join complete records by the imported module and export, respecting shadowing.

    Two imports may spell the same export differently. Only the closed object
    travels to another client. Its function binding stays in the original scope.
    """
    tests, records = {}, defaultdict(dict)
    for label, calls in index.by_label.items():
        if not calls:
            continue
        root = index.roots[label]
        p = index.programs[index.ids[label]]
        if _grammar(p["path"]) not in {".ts", ".tsx"} or root.has_error:
            continue
        raw = index.raw[label]
        imports = _imports(raw, root, values_only=True)
        if not imports:
            continue
        for at in index.by_label[label]:
            site = index.calls[at]
            if len(site["inputs"]) != 1:
                continue
            for _, fields, arg in _objects(raw, site):
                node = root.named_descendant_for_byte_range(*site["range"])
                head = node.child_by_field_name("function")
                if (
                    not head
                    or head.type != "identifier"
                    or head.text.decode() not in imports
                ):
                    continue
                module, names = imports[head.text.decode()]
                if not module.startswith(".") or len(names) != 1:
                    continue
                if label not in tests:
                    tests[label] = Program(p, root=root)
                test = tests[label]
                if (
                    test.key(head)[:-1] != test.bindings.file
                    or test.location(node) is None
                ):
                    continue
                key = normpath(join(dirname(p["path"]), module)), names[0]
                values = {p.span: p.value for p in _ports(raw, site)}
                record = {name: values[span] for name, span in fields.items()}
                records[key][at] = record, raw[slice(*arg)].decode()
    return tests, records


def _client_windows(index, tests):
    """Join two closed client lifetimes even if their pair missed the prior.

    The donor has to perform the transition and first action twice on the
    same immutable object. This proves a client schedule, not a source edge.
    """

    def key(row):
        return row["constructor"], row["transition"], row["receiver_action"]

    hosts, carriers = [], defaultdict(list)
    for label, calls in index.by_label.items():
        if not calls:
            continue
        root = index.roots[label]
        test = tests.get(label)
        if not test:
            p = index.programs[index.ids[label]]
            if _grammar(p["path"]) not in {".ts", ".tsx"} or root.has_error:
                continue
            # A carrier repeats a write and a method call on the same receiver.
            if not any(
                index.events[at]["receiver"] is not None for at in index.by_label[label]
            ):
                continue
            test = Program(p, root=root)
        readers, schedules = _program_orders(
            test.material, None, test=test, include_logs=True
        )
        if label.startswith("U") and label in tests:
            hosts.extend((label, row) for row in readers)
        for row in schedules:
            carriers[key(row)].append((label, row))
    for a, host in hosts:
        for b, donor in carriers[key(host)]:
            if a != b:
                proof = (
                    "client_receiver_order",
                    *key(host),
                    donor["create_range"],
                    donor["receiver_action_range"],
                )
                yield a, host, proof, (b, donor)


def _windows(index, tests, sources):
    """A second use can witness an actual order. Independently, source
    read/write conflicts justify testing an order that no client tried.
    """
    for a, b, link in index.orders:
        receipt = link["receipt"]
        if a.startswith("U") and a in tests:
            proof = (link["atom"][0], link["target"], link["port"])
            yield a, receipt["host"], proof, (b, receipt["donor"])

    if not tests:
        return
    yield from _client_windows(index, tests)
    if not sources:
        return
    files = {
        path: {"path": path, "text": raw.decode(), "sha256": sha256(raw).hexdigest()}
        for path, raw in sources
        if _grammar(path) in {".ts", ".tsx"}
    }
    context = ModuleState(files, {p: src["sha256"] for p, src in files.items()})
    for a, test in tests.items():
        if not a.startswith("U"):
            continue
        hosts, _ = _program_orders(test.material, context, test=test, include_logs=True)
        for host in hosts:
            proof = (
                "module_state_dependency",
                host["transition"],
                host["constructor"],
                host["context_cells"],
            )
            yield a, host, proof, None


def _already_crossed(index, tests, records, create, first, field, final):
    """Reject a recorded allocation, same intervening write, first action
    and asserted member on that instance. Separate instances prove no order.
    """

    def node(at):
        return index.roots[at[0]].named_descendant_for_byte_range(
            *index.calls[at]["range"]
        )

    for write, (record, _) in records.items():
        if record != final:
            continue
        label = write[0]
        test = tests[label]
        transition = node(write)
        if transition.parent.type != "expression_statement":
            continue
        for call in index.by_label[label]:
            receiver = index.events[call]["receiver"]
            if (
                receiver is None
                or index.calls[call]["api"] != index.calls[first]["api"]
            ):
                continue
            init = node((label, receiver))
            action = node(call)
            if (
                action.type != "call_expression"
                or not init.end_byte < transition.start_byte < action.start_byte
            ):
                continue
            statements = [_statement(n) for n in (init, transition, action)]
            if not all(statements) or len({s.parent.id for s in statements}) != 1:
                continue
            if syntax_key(init) != syntax_key(node(create)):
                continue
            receiver = action.child_by_field_name("function").child_by_field_name(
                "object"
            )
            if (
                receiver
                and receiver.type == "identifier"
                and any(
                    name == field and index.live_range(label, member.byte_range)
                    for name, member, _, _ in _observers(
                        test, test.key(receiver), statements[-1], include_logs=True
                    )
                )
            ):
                return True
    return False


def _configuration_reads(index, sites, tests, peers, sources):
    """Resolve the observed field back to the first action, allocation and write."""
    positions = {}

    def locate(label, span):
        if label not in positions:
            positions[label] = {}
            ranges = index.programs[index.ids[label]]["ranges"]
            for at in index.by_label[label]:
                point = original_coordinates(ranges, index.calls[at]["range"])
                if point["status"] == "one_original_interval":
                    positions[label][tuple(point["source_ranges"][0])] = at
        return positions[label].get(tuple(span))

    for a, host, proof, witness in _windows(index, tests, sources):
        i = index.ids[a]
        point = _observation(
            index.programs[i], sites[i]["sites"], host["read"], index.roots[a]
        )
        if point is None:
            continue
        first = locate(a, host["receiver_action_range"])
        create = locate(a, host["create_range"])
        at = locate(a, host["transition_range"])
        if (
            at not in peers
            or not create
            or not first
            or index.events[first]["receiver"] != create[1]
            or index.calls[first]["range"][1] > point.start_byte
            or any(
                index.events[p]["receiver"] == create[1]
                and index.calls[p]["range"][0] < index.calls[first]["range"][0]
                for p in index.by_label[a]
            )
        ):
            continue
        other = None
        if witness:
            b, schedule = witness
            other = locate(b, schedule["transition_range"])
            init = locate(b, schedule["create_range"])
            use = locate(b, schedule["receiver_action_range"])
            if (
                not other
                or not init
                or not use
                or index.events[use]["receiver"] != init[1]
            ):
                continue
        path = Consumption(
            (at, create, first),
            ("configuration", "receiver"),
            ("state", "direct"),
            point.byte_range,
        )
        if index.reverse.extend(path) and at in index.reverse.hosts:
            yield path, host, proof, other


def ordered_inputs(index, sites, *, sources=()):
    """Keep one receiver, final setting and read fixed while crossing creation."""
    tests, groups = _option_calls(index)
    peers = {at: key for key, group in groups.items() for at in group}
    # Register implicit state edges even if no option later proves transferable.
    anchors = tuple(_configuration_reads(index, sites, tests, peers, sources))
    emitted, paths = set(), {}
    for observation, host, proof, other in anchors:
        at, create, first = observation.calls
        a = at[0]
        read = index.text(a, observation.read)
        records = groups[peers[at]]
        baseline, _ = records[at]
        # Prefer local values. A third fragment need not donate an execution
        # order or a receiver to contribute an independently witnessed value.
        for donor in sorted(records, key=lambda p: p[0] != a):
            alternate, arg = records[donor]
            if donor[0] == a and not other:
                continue
            if donor[0] != a and not baseline.keys() & alternate.keys():
                continue
            delta = [
                k
                for k in baseline.keys() | alternate.keys()
                if baseline.get(k) != alternate.get(k)
            ]
            if len(delta) != 1:
                continue
            (field,) = delta
            setup = index.call(at)
            start, end = index.calls[at]["inputs"][0]["range"]
            lo, hi = index.calls[at]["range"]
            target = index.text(a, (lo, start)) + arg + index.text(a, (end, hi))
            key = (at, create, first, read, field, target)
            if key in emitted:
                continue
            emitted.add(key)
            origin = other or donor
            support = (donor,) if donor[0] not in {a, origin[0]} else ()
            source = (
                f"Borrow {origin[0]}'s order"
                if other
                else "The write and factory access the same module state. Test this unobserved order"
            )
            # Exchange the two settings as well. A retained value can matter
            # only on one side of the transition, which need not be known.
            for initial, final, start_record, record in (
                (setup, target, baseline, alternate),
                (target, setup, alternate, baseline),
            ):
                if _already_crossed(
                    index, tests, records, create, first, host["field"], record
                ):
                    continue
                before = f"{initial}, then {final}, then {index.call(create)}"
                after = f"{initial}, then {index.call(create)}, then {final}"
                # An order hypothesis belongs to the same imported operation,
                # setting change and consumer member. Repeated fixtures with
                # longer projections do not provide independent order evidence.
                route = (
                    peers[at],
                    tuple(host["constructor"][:2]),
                    host["receiver_action"],
                    host["field"],
                    field,
                    frozenset(baseline.items()) | frozenset(alternate.items()),
                    frozenset(record.items()),
                )
                cost = (
                    host.get("observation_origin") == "console.log",
                    bool(support),
                    read != f"{index.call(first).split('.')[0]}.{host['field']}",
                )
                if route in paths and paths[route][0] <= cost:
                    continue
                paths[route] = (
                    cost,
                    Contrast(
                        at,
                        origin,
                        field,
                        f"Use {a}'s setup and the option records from {' and '.join(dict.fromkeys((a, donor[0])))}. In each fresh row keep the last setting of {field} identical at first use. Save the one receiver created by {index.call(create)}. Do not recreate it.",
                        f"Run in this order: {before}.",
                        f"{source} and move the same write across creation: {after}.",
                        f"In both rows call {index.call(first)} once on the original receiver. Immediately evaluate {read} exactly once before cleanup or further actions. Capture the member type at access, preserving the receiver for any call. Record the type and value of the saved result, or the exception type and message.",
                        support=support,
                        kind="order",
                        consumer=first,
                        observation=observation,
                        window=(create, first),
                        proof=proof,
                        requirements=(
                            (
                                "creation_order",
                                {
                                    "write": index.calls[at]["api"].split(".")[-1],
                                    "factory": index.calls[create]["api"].split(".")[
                                        -1
                                    ],
                                    "field": field,
                                    "settings": [
                                        {
                                            name: list(value)
                                            if value[0] != "opaque_string"
                                            else ["opaque_string"]
                                            for name, value in options.items()
                                        }
                                        for options in (start_record, record)
                                    ],
                                },
                            ),
                        ),
                        delta=Edit(
                            before, after, read, tuple(index.calls[at]["range"])
                        ),
                    ),
                )
    for _, edit in paths.values():
        yield edit


def _operand(index, at, slot):
    """Normalize producer spellings only for matching, never for execution."""
    sources = index.events[at]["direct"]
    text = index.operands(at)[slot]
    if slot not in sources:
        return text, None
    src = at[0], sources[slot]
    if text == index.call(src) or text.isidentifier():
        return index.call(src), index.calls[src]["api"]
    return text, None


def shared_inputs(index):
    """Find reads around a common action on the same receiver. A different
    call supplies the grouping of arguments, not its unrelated state.
    """
    for api, calls in index.by_api.items():
        windows = defaultdict(list)
        forms = []
        for at in calls:
            event = index.events[at]
            slots = [s for s in event["sources"] if s.startswith("arg")]
            if len(slots) > 1:
                forms.append((at, [_operand(index, at, s) for s in slots]))
            if (
                at[0].startswith("U")
                and len(slots) == 1
                and event["state"]
                and event["read"]
            ):
                operand, producer = _operand(index, at, slots[0])
                if producer:
                    key = at[0], event["receiver"], tuple(event["state"]), producer
                    windows[key].append((at, operand))
        for (label, receiver, state, producer), group in windows.items():
            if receiver is None:
                continue
            for (a, x), (b, y) in combinations(group, 2):
                if x == y or not _terms(x + " " + y + " " + api) & index.request:
                    continue
                donor = None
                for other, args in forms:
                    if len(args) != 2 or other[0] == label:
                        continue
                    # A method with the same spelling on an unrelated receiver
                    # or a trailing options object is not an arity witness.
                    source_receiver = index.events[other]["receiver"]
                    if source_receiver is None:
                        continue
                    if (
                        index.calls[label, receiver]["api"]
                        != index.calls[other[0], source_receiver]["api"]
                    ):
                        continue
                    operand, origin = index.origin(other, "arg1")
                    if args[1][1] != producer and not (
                        operand.type == "identifier"
                        and (origin.type == "identifier" or args[1][1] is not None)
                    ):
                        continue
                    for first, second in ((x, y), (y, x)):
                        if args[0][0] != first:
                            continue
                        if args[1][0] == second:
                            continue
                        donor = other
                        break
                    if donor:
                        break
                if not donor:
                    continue
                # The producer identifies a role. Its saved local value may
                # carry identity or state which re-evaluating a factory loses.
                after = (a, b) if first == x else (b, a)
                before = [(label, index.events[k]["previous"]) for k in after]
                action = tuple((label, j) for j in state)
                head = index.call(a).split("(")[0]
                if any(index.call(k).split("(")[0] != head for k in (*before, *after)):
                    continue
                operands = [index.operands(k)["arg0"] for k in after]
                if operands != [index.operands(k)["arg0"] for k in before]:
                    continue
                combined = f"{head}({', '.join(operands)})"
                before.sort(key=lambda k: index.calls[k]["range"][0])
                prior = before[0]
                # A saved argument first defined between the separate calls
                # is unavailable at the joint insertion point.
                if any(
                    index.operands(k)["arg0"].isidentifier()
                    and index.origin(k, "arg0")[1].end_byte
                    > index.calls[prior]["range"][0]
                    for k in before
                ):
                    continue
                if any(
                    index.events[k]["receiver"] == receiver
                    and {
                        _operand(index, k, role)[0]
                        for role in index.operands(k)
                        if role.startswith("arg")
                    }
                    == {x, y}
                    for k in index.by_label[label]
                    if index.calls[k]["api"] == api
                ):
                    continue
                interval = "\n".join(index.call(p) for p in action)
                yield Contrast(
                    a,
                    donor,
                    "operands",
                    f"Preserve {label}'s setup scopes and receiver. Share the suite-level objects across rows. Repeat local setup in each row stopping immediately before {index.call(prior)}. Reuse each saved argument without repeating its producer. Keep the intervening operations exactly once per row:\n{interval}",
                    f"Before the interval call {index.call(before[0])} then {index.call(before[1])}. After it call {index.call(a)} then {index.call(b)}.",
                    f"Borrow the argument grouping of {donor[0]}'s {index.call(donor)}. On the same live receiver insert {combined} immediately before each group of separate calls.",
                    "Record the separate results in both rows and the joint result in the changed row. Snapshot each return before the next call, both before and immediately after the interval. Record sizes, ordered contents and identities including duplicate elements.",
                    kind="joint",
                    window=(*before, *action, a, b),
                    delta=Edit(
                        None,
                        combined,
                        api + " results across interval",
                        tuple(index.calls[a]["range"]),
                    ),
                )
