"""Bind unresolved combinations to concrete use occurrences, never to a verdict."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass

from .anchors import STRINGS, _nodes, _parser
from .behavior_paths import Contrast, Edit, position
from .directed_index import _grammar
from .event_flow import Component
from .observation_gaps import HOSTS
from .observation_search import projection_name
from .program_ranking import _terms
from .role_materials import Roles

CONTRACT = """Complete missing conditions on the supplied client paths. A programmer will run each comparison without assertions. Do not predict results.

Which public behavior is still ambiguous after the existing checks and assigned changes? Imagine two implementations consistent with those checks. Find one legal experiment that could distinguish them at a public read. Use the request for the contract. Treat source code and old assertions as evidence of possible inputs and paths only. Do not import patch-only helpers.

A combination gap occurs when conditions are checked separately but could meet at the same consumer, on the same object version or in one input. Look at the recorded path to the read. If a branch fixes one condition, can a second condition still affect the value reaching that branch? If a result is used later, which earlier state or action must survive until that use? Two independent checks in one script still leave the gap open.

Prefer a printed R path. Preserve its setup, identities, dependencies and order except for ONE stated change. Keep a fresh setup per comparison row. Supply the missing condition from another fragment. Explain in the variant which source fact permits it and give the exact new operand, action, ordering or projection. A minimal new input can combine parts of two examples. State what makes deferred work ready, what consumes it and the first informative public read. If the operation fails, observe the same owner before cleanup. Check that no earlier exit, pre-read or replacement object hides the interaction. A branch or dependency shown here does not prove execution.

If no R path captures the interaction, cite a visible client call and state exactly how it can reach the proposed read. Before selecting, check the exact cited lines. Distinguish what is already in the source from what you infer or add. Check all listed inputs and recorded fields, including loops over multiple examples. Skip an already shown input with the same reads, unsupported public entries and mere value swaps with no reason to distinguish behavior. Give one comparison per distinct public question in order of importance. You may return fewer than the budget or an empty list.

For role "read" the input, action and original fields stay identical. Name the new field and take it only in the changed row. For an input, condition or order change, read the same fields in both rows. Cite only occurrences from the target, source and optional support fragments. Include the essential joint condition in the change itself.

Write delta as source expressions, separate from the instructions. For an argument use its exact existing expression (or the unique member value inside it) as before, and the replacement as after. For an omission, after is null. For a new observation before is null. For a schedule use the two operation sequences. In observer give only the measured expression (or "API result"), without expected values. For several fields separate expressions with ", ". Cite an R path only when it is the intended consumption.

Return only {"selected":[{"delta":{"before":"original expression","after":"new expression","observer":"public expression"},"route":"R1","target":"U1.3","source":"X2.1","role":"arg0","keep":"shared setup and identities","control":"baseline actions","variant":"exact change from the source and how it reaches the effect","read":"existing and added fields, where and when in each row"}]}. Omit route when proposing a new connection.
target must identify the actual operation being changed in a runnable U client. For an input change avoid targeting the reporting call. Include "route":"R1" with its actual ID when using a printed route. The target must be in its chain or its "after" history. A comparison peer is outside that path. Set role to the actual target input (arg0, arg1, receiver, etc.), "condition" for a missing precondition, "order" for a different history, "read" for an added field on unchanged inputs or "exit_read" for a read on normal or exceptional exit before cleanup. Cite the source of the change. A third fragment may supply "support" with one printed ID. Use a different fragment per citation. Your programmer sees only the cited fragments and instructions. No verdicts, reasoning transcript or programs."""


@dataclass(frozen=True)
class Anchor:
    at: tuple
    span: tuple


def _card(index, label):
    """Each symbol points to one occurrence and its byte span in the actual use."""
    return _render(index, label, None)


def _render(index, label, rows):
    use = index.uses[label]
    lines = [f"{label} {use['path']} {use['name']}"]
    anchors = {}
    if not index.by_label.get(label):
        # Calls eliminated by static control flow cannot be cited as uncapped
        # source lines instead. Keep genuine declaration-only fragments.
        if label in index.ids and index.sites[index.ids[label]]["sites"]:
            return "", {}
        prefix = label + ("." if label.startswith("D") else ".L")
        offset = 0
        for i, line in enumerate(use["text"].splitlines(keepends=True)):
            if rows is None or i in rows:
                key = f"{prefix}{i + 1}"
                source = line.rstrip("\r\n")
                if source.strip():
                    hi = offset + len(source.encode())
                    anchors[key] = Anchor((label, None), (offset, hi))
                lines.append(f"{key} {source}")
            offset += len(line.encode())
        return "\n".join(lines), anchors

    source = use["text"].split("\n")
    starts = [0]
    for line in source:
        starts.append(starts[-1] + len(line.encode()) + 1)

    # An enclosing call spanning a cut cannot be cited, even if its first
    # line is present. Keep original occurrence numbers across all cuts.
    visible = {}
    for at in index.by_label[label]:
        start, end = index.calls[at]["range"]
        first = bisect_right(starts, start) - 1
        if rows is not None and not rows.issuperset(
            range(first, bisect_left(starts, end))
        ):
            continue
        visible[at[1]] = first
        anchors[f"{label}.{at[1] + 1}"] = Anchor(at, (start, end))
    edges = defaultdict(list)
    for i, first in visible.items():
        call = index.calls[label, i]
        event = index.events[label, i]
        links = [
            f"{slot}←{j + 1}" for slot, j in event["direct"].items() if j in visible
        ]
        if event["previous"] in visible:
            links.append(f"previous={event['previous'] + 1}")
            state = [str(j + 1) for j in event["state"] if j in visible]
            if state:
                links.append("between=" + ",".join(state))
        edges[first].append(
            f"{label}.{i + 1} "
            + call["api"].split(".")[-1]
            + (" " + ",".join(links) if links else "")
        )
    for n in range(len(source)) if rows is None else sorted(rows):
        if rows is not None and n - 1 not in rows:
            lines.append(f"… L{n + 1}")
        if n in edges:
            lines.append("  @ " + " | ".join(edges[n]))
        lines.append(source[n])
    return "\n".join(lines), anchors


def _earlier_exits(child, scanned):
    """Keep an earlier exiting branch on the way to a highlighted call."""
    parent = child.parent
    stop = scanned.get(parent, -1)
    if child.start_byte <= stop:
        return
    scanned[parent] = child.start_byte
    previous = child.prev_named_sibling
    while previous and previous.start_byte >= stop:
        branch, previous = previous, previous.prev_named_sibling
        if branch.type not in {"if_statement", "if_expression"}:
            continue
        test = branch.child_by_field_name("condition")
        body = branch.child_by_field_name("consequence")
        if not body or not test:
            continue
        statements = (
            body.named_children
            if body.type in {"block", "statement_block"}
            else (body,)
        )
        for action in statements:
            if action.type in {
                "return_statement",
                "raise_statement",
                "throw_statement",
                "break_statement",
                "continue_statement",
            }:
                yield test
                yield action
                break


def _excerpt(index, label, focus, read):
    """Retain calls with their local definitions and enclosing conditions."""
    source = index.uses[label]["text"].split("\n")
    rows = {
        n
        for n, line in enumerate(source)
        if line.lstrip().startswith(
            ("//go:build", "// +build", "#[cfg", "#![cfg", "#if")
        )
    }
    if not index.by_label.get(label):
        lines = [n for n, line in enumerate(source) if line.strip()]
        highlighted = max(lines, key=lambda n: len(_terms(source[n]) & index.request))
        if _terms(source[highlighted]) & index.request or not focus:
            rows.add(highlighted)
        if focus:
            rows.update(int(k.split(".")[1].lstrip("L")) - 1 for k in focus)
        return _render(index, label, rows)

    root = index.roots[label]
    definitions = index.definitions[label]
    spans = [a.span for a in focus.values()]
    if read:
        spans.append(read)
    else:
        for anchor in focus.values():
            first = index.events[anchor.at]["read"]
            if first and (label, tuple(first)) not in index.location:
                spans.append(first)
    pending = [root.named_descendant_for_byte_range(*s) for s in spans]
    seen = set()
    scanned = {}
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        rows.update(range(node.start_point.row, node.end_point.row + 1))
        child, parent = node, node.parent
        local = True
        while parent:
            if local and parent.type in {"block", "statement_block", "statement_list"}:
                pending.extend(_earlier_exits(child, scanned))
            if parent.type in {
                "function_definition",
                "function_declaration",
                "method_definition",
                "function_expression",
                "arrow_function",
                "lambda",
            }:
                local = False
            # The left-hand side of a destructuring assignment can start
            # several lines before its producing call.
            left = parent.child_by_field_name("left")
            if left and parent.type in {
                "assignment",
                "assignment_expression",
                "short_var_declaration",
            }:
                rows.update(range(left.start_point.row, left.end_point.row + 1))
            condition = parent.child_by_field_name("condition")
            if condition:
                pending.append(condition)
            if (
                parent.child_by_field_name("body")
                or condition
                or parent.type == "else_clause"
            ):
                rows.add(parent.start_point.row)
            child, parent = parent, parent.parent

        # Follow each copy, retaining the binding syntax as well as its value.
        stack = [node]
        while stack:
            child = stack.pop()
            stack.extend(child.named_children)
            if child.type not in ("identifier", "shorthand_property_identifier"):
                continue
            for pos, end, value in reversed(definitions.get(child.text, ())):
                if pos < child.start_byte < end:
                    if value is not None:
                        origin = value.source if isinstance(value, Component) else value
                        pending.append(origin)
                        rows.add(origin.parent.start_point.row)
                    break
    return _render(index, label, rows)


def _links(index, selected, anchors=None):
    if anchors is None:
        anchors = {
            k: a
            for label in index.uses
            if label in selected
            for k, a in _card(index, label)[1].items()
        }
    evidence = Roles(index, anchors)
    for host in evidence.hosts:
        yield evidence.describe(host)
    for at, key in evidence.ids.items():
        roles = defaultdict(list)
        for kind, slot, other in index.dependencies.get(at, ()):
            if other in evidence.ids:
                roles[kind, slot].append(evidence.ids[other])
            elif other[1] is None and other[0] in selected:
                roles[kind, slot].append(other[0] + " (fragment)")
        for (kind, slot), peers in roles.items():
            yield f"{key} {slot} {kind}: " + ", ".join(peers)
    for (a, b), diffs in index.differences.items():
        if a in selected and b in selected:
            shared = defaultdict(set)
            for producer, consumer, ports in diffs:
                shared[consumer].add(producer + "→" + "/".join(ports))
            for api, roles in shared.items():
                if any(at[0] in (a, b) for at in evidence.peers.get(api, ())):
                    yield f"{a} × {b} near {api}: " + ", ".join(sorted(roles))
    for (a, b), facts in index.relations.items():
        if a in selected and b in selected:
            for kind, api, slot in dict.fromkeys(facts):
                if any(at[0] in (a, b) for at in evidence.peers.get(api, ())):
                    yield f"{a} → {b}: {kind} {api} {slot}"


def _materials(index, limit):
    """Reserve a callable host, then recover roles at one read per host."""
    full = {label: _card(index, label) for label in index.uses}
    anchors = {k: a for _, keys in full.values() for k, a in keys.items()}
    evidence = Roles(index, anchors)
    terms = {
        label: _terms(u["name"] + " " + u["text"]) & index.request
        for label, u in index.uses.items()
        if full[label][1]
    }
    routes = {
        label: tuple(index.calls[p]["api"] for p in evidence.focus[label].calls)
        for label in evidence.hosts
    }
    # Share the display across distinct ways to reach a read. Otherwise a
    # large file with repeated examples crowds out the complementary roles.
    ceiling = limit
    if sum(len(t) for t, _ in full.values()) > limit:
        ceiling = limit // max(3, len(set(routes.values())))
    seen = set()
    shown = {}
    remaining = set(terms)

    def project(label, keys):
        text, ids = full[label]
        if len(text) <= min(limit, ceiling):
            return text, ids
        focus = {k: ids[k] for k in keys}
        read = None
        if label in evidence.focus:
            # A donor may both forward an argument and contain the branch
            # which consumes it. A matching API alone loses the latter.
            reading = evidence.focus[label]
            for p in reading.calls:
                key = evidence.ids[p]
                focus[key] = ids[key]
            read = reading.span
        excerpt, subset = _excerpt(index, label, focus, read)
        if subset and len(excerpt) < len(text):
            return excerpt, subset
        return text, ids

    def take(label, keys=()):
        nonlocal limit
        remaining.remove(label)
        text, ids = project(label, keys)
        if len(text) <= limit:
            limit -= len(text)
            shown.update(ids)
            seen.update(_terms(text) & index.request)
            yield label, text, ids

    def priority(label):
        return (
            -len(terms[label] - seen),
            -len(terms[label]),
            len(full[label][0]),
            label[0],
            int(label[1:]),
        )

    # Visit distinct read paths before repeating the same operation chain.
    # A single large validation fragment can otherwise strand all other
    # sources. Prefer hosts with room left for at least one complete card.
    spare = min((len(full[k][0]) for k in remaining), default=0)
    while routes and limit > 0:
        host = min(
            routes,
            key=lambda k: (
                not shown and len(full[k][0]) + spare > limit,
                not any(
                    p in index.joins or p in index.dependencies
                    for p in evidence.focus[k].calls
                ),
                evidence.focus[k].span is None,
                priority(k),
            ),
        )
        route = routes.pop(host)
        if host in remaining:
            yield from take(host)
        if not all(evidence.ids[p] in shown for p in evidence.focus[host].calls):
            continue
        routes = {k: r for k, r in routes.items() if r != route}
        offers = evidence.offers(host)
        covered = {
            kind
            for role in offers.values()
            for kind, key in role.items()
            if key in shown
        }
        for _ in range(2):
            needed = {k: offers[k].keys() - covered for k in offers.keys() & remaining}
            choices = [k for k, roles in needed.items() if roles]
            if not choices:
                break
            donor = min(
                choices,
                key=lambda k: (
                    not ({"flow", "dependency"} & needed[k]),
                    "pair" not in needed[k],
                    -len(needed[k] - {"example"}),
                    priority(k),
                ),
            )
            yield from take(donor, offers[donor].values())
            covered.update(kind for kind, key in offers[donor].items() if key in shown)
    for label in sorted(remaining, key=priority):
        if limit <= 0:
            break
        yield from take(label)


def cards(index, issue, locked, limit=46000):
    anchors = {}
    selected = {}
    for label, text, keys in _materials(index, limit):
        selected[label] = text
        anchors.update(keys)
    if len(selected) < 2 or not any(
        a.at[1] is not None
        and a.at[0].startswith("U")
        and index.uses[a.at[0]]["kind"] in HOSTS
        for a in anchors.values()
    ):
        return
    links = "\n".join(dict.fromkeys(_links(index, selected, anchors)))
    solved = "\n".join(
        f"{r['host']} + {r['donor']} [{r['path']['slot']}] {r['variant']} Read {r['path']['decision']['observer']}"
        for r in locked
    )
    text = "\n\n".join(
        [
            "PUBLIC REQUEST\n" + issue,
            "POSSIBLE JOINS FROM STATIC ANALYSIS\n" + links,
            "ALREADY ASSIGNED CHANGES\n" + solved,
            "CLIENT SLICES AND SOURCE LINES\n@ identifies calls on the next line. argN←j and receiver←j refer to local occurrence j. previous/between are earlier operations, not execution receipts. D and .L IDs identify source lines usable only as evidence.",
            *selected.values(),
            f"At most {10 - len(locked)} additional independent contrasts.",
        ]
    )
    return text, anchors


def _operand_key(node):
    """Compare copied syntax, preserving literal bytes and statement boundaries."""
    if node.type in STRINGS or not node.child_count:
        return node.type, node.text
    children = node.children
    # A final separator after an element is optional. Keep array holes,
    # singleton tuple commas and arbitrary token sequences in macros.
    if (
        node.type
        in {
            "arguments",
            "argument_list",
            "formal_parameters",
            "parameter_list",
            "tuple",
            "tuple_expression",
            "array",
            "array_expression",
            "list",
            "object",
            "dictionary",
            "set",
            "literal_value",
            "field_initializer_list",
        }
        and (
            node.type not in {"tuple", "tuple_expression"} or node.named_child_count > 1
        )
        and len(children) >= 4
        and children[-2].type == ","
        and children[-3].is_named
        and not children[-3].is_extra
    ):
        children = children[:-2] + children[-1:]
    return node.type, tuple(_operand_key(child) for child in children)


def _copied_operand(grammar, text):
    # Argument context disambiguates object literals from statement blocks.
    # A copied final argument can include the call’s own separator.
    raw = text.removesuffix(",").rstrip().encode()
    root = _parser(grammar).parse(b"f(" + raw + b");\n").root_node
    span = (2, 2 + len(raw))
    node = root.named_descendant_for_byte_range(*span)
    if not root.has_error and not node.is_extra and node.byte_range == span:
        return _operand_key(node)


def _bind_operand(index, label, span, before, after):
    """Recover one source expression within the cited input, in UTF-8 bytes."""
    grammar = _grammar(index.uses[label]["path"])
    operand = index.text(label, span)
    node = index.roots[label].named_descendant_for_byte_range(*span)
    if before != operand:
        key = _copied_operand(grammar, before)
        matches = [
            part
            for part in _nodes(node)
            if key
            and part.type == key[0]
            and span[0] <= part.start_byte
            and part.end_byte <= span[1]
            and not part.has_error
            and _operand_key(part) == key
        ]
        if not matches and before in operand:
            return "not a complete operand"
        if len(matches) != 1:
            return "ambiguous or missing original operand"
        node = matches[0]
        span = node.byte_range
    if after is not None and (
        after == index.text(label, span)
        or (
            node.byte_range == span
            and _copied_operand(grammar, after) == _operand_key(node)
        )
    ):
        return "identical operand or action"
    return span


def resolve(index, anchors, row, *, routes=None):
    if not isinstance(row, dict):
        return "expected an object"
    keys = ["target", "source"]
    if "support" in row:
        keys.append("support")
    fields = ("keep", "control", "variant", "read")
    required = set(keys).union(fields, {"role"})
    if "route" in row:
        required.add("route")
    if set(row) != required | {"delta"} or not all(
        isinstance(row[k], str) and row[k].strip() for k in required
    ):
        return "expected concrete actions and occurrence IDs"
    if any(row[k] not in anchors for k in keys):
        return "unknown source occurrence"
    host, other, *support = [anchors[row[k]] for k in keys]
    a = host.at[0]
    if (
        host.at[1] is None
        or not a.startswith("U")
        or index.uses[a]["kind"] not in HOSTS
    ):
        return "target is not a validation host"
    if len({anchors[row[k]].at[0] for k in keys}) != len(keys):
        return "expected different evidence fragments"
    keep, control, variant, read = (row[k].strip() for k in fields)
    if control == variant:
        return "identical control and change"
    role = row["role"]
    ports = {arg["slot"]: tuple(arg["range"]) for arg in index.calls[host.at]["inputs"]}
    kinds = {
        "condition": "condition",
        "order": "order",
        "read": "observation",
        "exit_read": "exit",
    }
    if role not in kinds and role not in ports:
        return "unknown role at target"
    delta = row["delta"]
    if not isinstance(delta, dict) or set(delta) != {"before", "after", "observer"}:
        return "expected a change and an observation"
    before, after, observer = (delta[k] for k in ("before", "after", "observer"))
    if (
        not isinstance(observer, str)
        or not observer.strip()
        or any(
            expr is not None and (not isinstance(expr, str) or not expr.strip())
            for expr in (before, after)
        )
    ):
        return "invalid expression in delta"
    before = before.strip() if before else None
    after = after.strip() if after else None
    if before == after:
        return "identical operand or action"
    span = ports.get(role, host.span)
    if role in ports:
        if before is None:
            return "missing original operand"
        span = _bind_operand(index, a, span, before, after)
        if isinstance(span, str):
            return span
        before = index.text(a, span)
    window = ()
    consumer = None
    info = {"hypothesis": {"role": role, "status": "unverified", "binding": "client"}}
    observer = ", ".join(projection_name(part) for part in observer.split(", "))
    path = None
    if "route" in row:
        path = routes.get(row["route"]) if routes else None
        if not path:
            return "target outside supplied route"
    elif role in ports:
        path = index.reverse.recover(host.at, observer.strip())
    if path:
        window = index.schedule(path)
        if host.at not in window:
            return "target outside supplied route"
        # For a field read after an action the chain can end at the object
        # constructor. It cannot have consumed a later change.
        endpoint = index.reverse.endpoint(path, observer)
        if path.calls[-1] == window[-1]:
            consumer = endpoint or path.calls[-1]
            if consumer != path.calls[-1]:
                window = window[:-1]
                if host.at not in window:
                    return "target beyond the proposed read"
        info["hypothesis"]["binding"] = "route"
        info["route"] = {
            "id": row.get("route"),
            "calls": path.calls,
            "slots": path.slots,
            "kinds": path.kinds,
            "read": path.read,
        }
        # The writer receives the original fragments without the question's
        # local call IDs. Pin the actual sites and the original read in them.
        chain = " → ".join(
            f"{index.calls[at]['api']} at {position(index.raw[a], index.calls[at]['range'][0])}"
            for at in window
        )
        reading = position(index.raw[a], path.read[0])
        keep = (
            f"Preserve {a}'s object identities and client dependencies through {chain} "
            f"(original read at {reading}), except for the stated {role} change. "
            + keep
        )
    edit = Contrast(
        host.at,
        other.at,
        role,
        keep,
        control,
        variant,
        read,
        support=tuple(p.at for p in support),
        window=window,
        delta=Edit(before, after, observer.strip(), span),
        kind=kinds.get(role, "input"),
        consumer=consumer,
        observation=path if path and endpoint and host.at in path.calls else None,
    )
    if index.reverse.covered(edit, edit.observation):
        return "input and observation already covered"
    return edit, {
        **info,
        "citations": {k: anchors[row[k]].span for k in keys},
        "occurrences": {k: row[k] for k in keys},
    }


def _branch(index, at):
    """Nearest lexical branch in this function, with a local predicate producer."""
    from .event_flow import _origin
    from .observation_frontier import enclosing_branch

    label, _ = at
    site = index.calls[at]

    node = index.roots[label].named_descendant_for_byte_range(*site["range"])
    if branch := enclosing_branch(node):
        cond, truth = branch
        origin = _origin(cond, index.definitions[label])
        test = index.location.get((label, (origin.start_byte, origin.end_byte)))
        if test and index.calls[test]["scope"] == site["scope"]:
            return truth, test


def intersections(index, anchors):
    """Expose joins filtered out of the direct-operand rendering. Preserve card IDs."""
    facts = []
    for citation, anchor in anchors.items():
        at = anchor.at
        label, j = at
        if j is None:
            continue
        flow = index.events[at]
        branch = _branch(index, at)
        if branch and f"{label}.{branch[1][1] + 1}" not in anchors:
            branch = None
        sources = {
            slot: [
                i
                for i in deps
                if f"{label}.{i + 1}" in anchors
                and index.calls[label, i]["scope"] == index.calls[at]["scope"]
            ]
            for slot, deps in flow["sources"].items()
        }
        contributing = {i for deps in sources.values() for i in deps}
        if branch:
            contributing.add(branch[1][1])
        if len(contributing) < 2 or (
            not branch and sum(map(bool, sources.values())) < 2
        ):
            continue
        parts = []
        if branch:
            truth, (_, guard) = branch
            parts.append(f"branch({guard + 1})={truth}")
        for slot, deps in sources.items():
            if deps and slot not in flow["direct"]:
                parts.append(f"{slot} via " + ",".join(str(i + 1) for i in deps))
        if parts:
            facts.append(citation + " " + " | ".join(parts))
    targets = list(
        dict.fromkeys(
            a.at[0]
            for a in anchors.values()
            if a.at[1] is not None
            and a.at[0].startswith("U")
            and index.uses[a.at[0]]["kind"] in HOSTS
        )
    )
    roles = (
        "ONLY these fragments are runnable targets: "
        + ", ".join(targets)
        + ". Other U fragments may supply evidence but cannot be the target. "
        "Choose a target call in an actual client, even if the condition is inside another fragment. "
        "Each cited occurrence needs a different fragment prefix. Cite just one line per fragment. "
        "Read nearby lines in that fragment as context. Use the full ID including the dot and number."
    )
    if not facts:
        return roles
    return (
        roles
        + "\n\n"
        + """Possible joins at the SAME call. Numbers here refer to local occurrences. A branch is a necessary enclosing condition. 'via' is a possible derived operand, not necessarily evaluated.
When a contract distinguishes two routes, check what can still flow into the output while the route is fixed. Vary a second producer on that route. Try an input that forces the branch AND makes the other producer observable together. Verify that no earlier exit intercepts it. A test of one condition and a separate test of the other do not witness their interaction. Give one change per rank. Avoid spending several ranks on equivalent examples from the same path.
"""
        + "\n".join(facts)
    )


def request(index, issue, locked, limit=46000, *, routes=None):
    """Keep the paths against which the reply will be resolved in this request."""
    from .observation_frontier import path_facts

    if items := cards(index, issue, locked, limit):
        prompt, anchors = items
        parts = [prompt, intersections(index, anchors)]
        if facts := path_facts(index, anchors, routes=routes):
            parts.append(
                "CLIENT PATHS TO READS. Edges are local data dependencies. "
                "Derived or state edges require verification. 'after' is an earlier use. "
                "Keep the original subject through the named consumer.\n"
                + "\n".join(facts)
            )
        return "\n\n".join(parts), anchors
