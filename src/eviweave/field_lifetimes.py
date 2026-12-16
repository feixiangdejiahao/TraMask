"""Source witnesses for old-object observations across a field replacement.

A path describes the guards a public client would have to satisfy. Neither a
lexical call edge nor a successful process proves that those guards were taken.
"""

from collections import defaultdict
from heapq import heappop, heappush
from itertools import count
from pathlib import PurePosixPath

from .anchors import _parser
from .directed_index import _grammar
from .event_flow import _unwrap
from .observation_frontier import _nodes


def _members(node):
    if node.type in {"member_expression", "attribute"}:
        obj = node.child_by_field_name("object")
        name = node.child_by_field_name("property") or node.child_by_field_name(
            "attribute"
        )
        if obj and name:
            return (*_members(obj), name.text.decode())
    return (node.text.decode(),)


def _local_actions(body):
    # Only arrows inherit lexical this. A nested function or class can
    # introduce a different receiver with the same spelling.
    pending = [body]
    while pending:
        node = pending.pop()
        if node.type in {
            "function_expression",
            "function_declaration",
            "function_definition",
            "method_definition",
            "class_definition",
            "class_declaration",
            "class",
        }:
            continue
        yield node
        pending.extend(reversed(node.named_children))


def _classes(uses, sources, issues):
    edited = {p["path"] for p in uses if p["kind"] == "implementation_change"}
    for path, raw in sources:
        grammar = _grammar(path)
        if grammar not in {".ts", ".tsx", ".py"} or not any(
            PurePosixPath(path).match(f) for f in edited
        ):
            continue
        root = _parser(grammar).parse(raw).root_node
        if root.has_error:
            issues.append({"path": path, "reason": "parse error"})
            continue
        for cls in _nodes(root):
            if cls.type in {"class_declaration", "class_definition"}:
                yield path, cls


def _events(cls):
    methods = {}
    writes, clears, reads = (defaultdict(list) for _ in range(3))
    calls = defaultdict(list)
    for method in cls.child_by_field_name("body").named_children:
        if method.type not in {"function_definition", "method_definition"}:
            continue
        owner = method.child_by_field_name("name").text.decode()
        body = method.child_by_field_name("body")
        if not body or any(c.type == "static" for c in method.children):
            continue
        methods[owner] = method
        for node in _local_actions(body):
            if node.type in {"assignment", "assignment_expression"}:
                left = _members(node.child_by_field_name("left"))
                right = node.child_by_field_name("right")
                if len(left) != 2 or left[0] not in {"this", "self"} or right is None:
                    continue
                dst = (
                    clears
                    if _unwrap(right).text in {b"null", b"undefined", b"None"}
                    else writes
                )
                dst[left].append((owner, node))
            elif node.type in {"call", "call_expression"}:
                target = _members(node.child_by_field_name("function"))
                if len(target) == 2 and target[0] in {"this", "self"}:
                    calls[owner].append((target[1], node))
            elif node.type in {"member_expression", "attribute"}:
                target = _members(node)
                if len(target) != 3 or target[0] not in {"this", "self"}:
                    continue
                parent = node.parent
                if parent.child_by_field_name("left") == node and parent.type in {
                    "assignment",
                    "assignment_expression",
                }:
                    continue
                expr = (
                    parent if parent.child_by_field_name("function") == node else node
                )
                reads[target[:2]].append((owner, expr))
    return methods, writes, clears, reads, calls


def _ref(step):
    owner, node = step
    return f"{owner} L{node.start_point.row + 1} {node.text.decode()}"


def _triple(path, store, use, clear):
    return {
        "path": path,
        "install": _ref(store),
        "old_use": _ref(use),
        "clear": _ref(clear),
    }


def replacement_paths(uses, sources):
    """The original one-hop, unordered projection for the earlier experiment."""
    rows, issues = [], []
    for path, cls in _classes(uses, sources, issues):
        _, writes, clears, reads, calls = _events(cls)
        for field, stores in writes.items():
            for owner, store in stores:
                for via, use in reads[field]:
                    if use.type not in {"call", "call_expression"}:
                        continue
                    before = (
                        [use]
                        if via == owner
                        else [n for v, n in calls[owner] if v == via]
                    )
                    if not any(n.end_byte <= store.start_byte for n in before):
                        continue
                    for other, clear in clears[field]:
                        if other not in (owner, via):
                            rows.append(
                                _triple(
                                    path, (owner, store), (via, use), (other, clear)
                                )
                            )
    return rows, issues


def _enclosing(node):
    while node.parent.type not in {"method_definition", "function_definition"}:
        yield node.parent, node
        node = node.parent


def _guards(node):
    """Branches enclosing a site and direct early exits preceding it."""
    for parent, child in _enclosing(node):
        if parent.type in {"if_statement", "ternary_expression"}:
            arm = parent.child_by_field_name("consequence")
            if child in (arm, parent.child_by_field_name("alternative")):
                yield parent.child_by_field_name("condition"), child == arm
        if parent.type in {"statement_block", "block"}:
            for stmt in parent.named_children:
                if stmt == child:
                    break
                if stmt.type != "if_statement" or stmt.child_by_field_name(
                    "alternative"
                ):
                    continue
                then = stmt.child_by_field_name("consequence")
                if then.type in {"statement_block", "block"}:
                    then = next(
                        (
                            n
                            for n in reversed(then.named_children)
                            if n.type != "comment"
                        ),
                        None,
                    )
                if then and then.type in {
                    "return_statement",
                    "throw_statement",
                    "raise_statement",
                }:
                    yield stmt.child_by_field_name("condition"), False


def _callback(node):
    """Find the actual callback registration or local invocation, if any."""
    for parent, _ in _enclosing(node):
        if parent.type not in {"arrow_function", "lambda"}:
            continue
        outer = parent.parent
        if outer.type == "variable_declarator":
            name = outer.child_by_field_name("name").text
            block = outer.parent.parent
            for stmt in block.named_children:
                if stmt.start_byte < outer.end_byte:
                    continue
                for call in _local_actions(stmt):
                    if (
                        call.type == "call_expression"
                        and call.child_by_field_name("function").text == name
                    ):
                        return "local", call
        if outer.type in {"arguments", "argument_list"}:
            call = outer.parent
            fn = call.child_by_field_name("function")
            if fn:
                op = _members(fn)[-1]
                if op == "then":
                    return (
                        "fulfilled" if outer.named_children[0] == parent else "rejected"
                    ), call
                if op == "catch":
                    return "rejected", call
                return "callback", call
        return "unbound", parent
    return None, None


def _boundary(node, after):
    kind, via = _callback(node)
    if kind and kind != "local":
        if after is not None and via.start_byte < after.end_byte:
            return None, None
        return kind, via
    # Only an await in a preceding statement can precede this source event.
    for parent, child in _enclosing(via or node):
        if parent.type == "catch_clause":
            body = parent.parent.child_by_field_name("body")
            for part in _local_actions(body):
                if part.type == "await_expression" and (
                    after is None or part.start_byte >= after.end_byte
                ):
                    return "rejected", part
        if parent.type in {"statement_block", "block"}:
            for stmt in parent.named_children:
                if stmt == child:
                    break
                if stmt.type == "try_statement":
                    stmt = stmt.child_by_field_name("body")
                if stmt.type in {"if_statement", "while_statement"}:
                    continue
                for part in _local_actions(stmt):
                    if (
                        part.type in {"await_expression", "await"}
                        and (after is None or part.start_byte >= after.end_byte)
                        and _callback(part)[0] is None
                    ):
                        return "fulfilled", part
    return None, None


def _route(calls, start, dest, *, before=None, after=None):
    """Prefer routes without extra true guards or deferred callbacks."""
    sequence = count()
    queue = [(0, 0, next(sequence), start, [])]
    seen = set()
    while queue:
        guards, steps, _, method, chain = heappop(queue)
        if method == dest:
            return chain
        if method in seen:
            continue
        seen.add(method)
        for callee, call in calls[method]:
            if callee in seen:
                continue
            if before and (
                (not chain and call.end_byte > before.start_byte)
                or _callback(call)[0] not in {None, "local"}
            ):
                continue
            if after and not chain and call.start_byte < after.end_byte:
                continue
            branch = sum(required for _, required in _guards(call))
            deferred = _callback(call)[0] == "callback"
            heappush(
                queue,
                (
                    guards + branch,
                    steps + 1 + deferred,
                    next(sequence),
                    callee,
                    [*chain, (method, call)],
                ),
            )


def _read_before(calls, store, use, changes):
    owner, write = store
    via, read = use
    if _callback(read)[0] not in {None, "local"}:
        return
    route = _route(calls, owner, via, before=write)
    if route is None:
        return
    first = (route or [use])[0][1]
    if first.end_byte > write.start_byte:
        return
    if any(n == m and a != b for n, a in _guards(first) for m, b in _guards(write)):
        return
    # A field overwritten before the read no longer names the old object.
    for method, site in [*route, use]:
        if any(
            other == method
            and step.end_byte < site.start_byte
            and _callback(step)[0] is None
            for other, step in changes
        ):
            return
    return [*route, use]


def _step(role, where):
    owner, node = where
    return {
        "role": role,
        "method": owner,
        "line": node.start_point.row + 1,
        "span": [node.start_byte, node.end_byte],
        "text": node.text.decode(),
    }


def _public(method):
    return not method.child_by_field_name("name").text.startswith(
        (b"#", b"_")
    ) and not any(c.text in (b"private", b"protected") for c in method.children)


def _entry(methods, calls, owner):
    """A constructor can install an observer, but cannot itself be re-entered."""
    options = []
    for name, method in methods.items():
        if not _public(method):
            continue
        route = _route(calls, name, owner)
        if route is not None and (
            name != "constructor"
            or any(_callback(n)[0] == "callback" for _, n in route)
        ):
            options.append(route)
    if options:
        return min(options, key=len)
    # Direct construction and event-driven calls can coexist in one constructor.
    for method in ("constructor", "__init__"):
        for to, call in calls[method]:
            if _callback(call)[0] != "callback":
                continue
            tail = _route(calls, to, owner)
            if tail is not None:
                return [(method, call), *tail]


def _exposure(methods, store, chain):
    """Follow the installed local through arguments to a callback-visible read."""
    method, write = store
    rhs = _unwrap(write.child_by_field_name("right"))
    origin = _members(write.child_by_field_name("left"))
    alias = rhs.text.decode() if rhs.type == "identifier" else None
    begin = write.end_byte
    for caller, step in [*chain, (method, None)]:
        stop = step.end_byte if step else methods[method].end_byte
        for n in _local_actions(methods[method].child_by_field_name("body")):
            if (
                n.type not in {"member_expression", "attribute"}
                or not begin <= n.start_byte < stop
            ):
                continue
            ref = _members(n)
            if ref[:-1] not in (origin, (alias,)):
                continue
            if any(
                p.type in {"arguments", "argument_list", "return_statement"}
                for p, _ in _enclosing(n)
            ):
                return dict(_step("capture", (method, n)), property=ref[-1])
        if step is None:
            break
        args = step.child_by_field_name("arguments").named_children
        method = _members(step.child_by_field_name("function"))[-1]
        params = methods[method].child_by_field_name("parameters").named_children
        alias = next(
            (
                p.child_by_field_name("pattern") or p
                for a, p in zip(args, params)
                if a.text.decode() == alias
            ),
            None,
        )
        alias = alias.text.decode() if alias else None
        begin = methods[method].start_byte


def _checkpoints(method, clear):
    """Public stores in the same basic block are candidate completion witnesses."""
    block = clear.parent.parent
    if block.type not in {"statement_block", "block"}:
        return []
    evidence = []
    for statement in block.named_children:
        if statement.type != "expression_statement":
            continue
        item = statement.named_children[0]
        if item.type not in {"assignment", "assignment_expression"} or item == clear:
            continue
        dst = _members(item.child_by_field_name("left"))
        if (
            len(dst) == 2
            and dst[0] in {"this", "self"}
            and not dst[1].startswith(("#", "_"))
        ):
            evidence.append(dict(_step("transition", (method, item)), property=dst[1]))
    return evidence


def _project(cls, path, issues):
    methods, writes, clears, reads, calls = _events(cls)
    for field in sorted(writes.keys() & reads.keys() & clears.keys()):
        changes = writes[field] + clears[field]
        for store in writes[field]:
            owner, write = store
            if owner in {"constructor", "__init__"}:
                continue
            for use in reads[field]:
                before = _read_before(calls, store, use, changes)
                if not before:
                    continue
                entry = _entry(methods, calls, owner)
                for clear in clears[field]:
                    other, node = clear
                    if other == use[0] and other != owner:
                        continue
                    row = _triple(path, store, use, clear)

                    def reject(reason, row=row):
                        issues.append(dict(row, reason=reason))

                    if other in {"constructor", "__init__"}:
                        reject("initialization cannot intervene")
                        continue
                    if entry is None:
                        reject("no public re-entry route")
                        continue
                    chain = _route(calls, owner, other, after=write)
                    if chain is None:
                        if not _public(methods[other]):
                            reject("no local route from install to private clear")
                            continue
                        chain = []
                        kind, event, boundary_at = "public", node, node
                    else:
                        if other == owner and node.start_byte < write.end_byte:
                            continue
                        for caller, boundary_at in [*chain, clear]:
                            kind, event = _boundary(
                                boundary_at, write if caller == owner else None
                            )
                            if kind is not None:
                                break
                        if kind not in {"fulfilled", "rejected", "callback"}:
                            reject("no bound intervening event after install")
                            continue
                    groups = {
                        "entry": entry,
                        "old_use": before,
                        "install": [store],
                        "release": [*chain, clear],
                    }
                    guards = []
                    steps = []
                    for role, locations in groups.items():
                        for method, site in locations:
                            kind_cb, registration = _callback(site)
                            if registration:
                                steps.append(_step(kind_cb, (method, registration)))
                            if site == boundary_at and event not in (
                                site,
                                registration,
                            ):
                                steps.append(_step(kind, (method, event)))
                            steps.append(_step(role, (method, site)))
                            for guard, required in _guards(site):
                                guards.append(
                                    dict(
                                        _step(role, (method, guard)), required=required
                                    )
                                )
                    capture = _exposure(methods, store, chain)
                    yield dict(
                        row,
                        owner=cls.child_by_field_name("name").text.decode(),
                        field=".".join(field),
                        entry=owner,
                        source_steps=steps,
                        checkpoints=_checkpoints(other, node),
                        guards=guards,
                        capture=capture,
                        event=kind,
                        event_line=event.start_point.row + 1,
                        # This orders the replacement method under analysis.
                        # A constructor's first call can have a different order.
                        order={
                            "control": [
                                "install",
                                "capture",
                                "reenter_while_pending",
                                "observe_first",
                            ],
                            "variant": [
                                "install",
                                "capture",
                                "release",
                                "reenter",
                                "observe_first",
                            ],
                        },
                    )


def lifetime_paths(uses, sources):
    """Return ordered source witnesses and the unresolved alternatives separately."""
    issues = []
    rows = [
        r
        for path, cls in _classes(uses, sources, issues)
        for r in _project(cls, path, issues)
    ]
    rows.sort(
        key=lambda r: (
            r["capture"] is None,
            r["event"] != "fulfilled",
            len(r["source_steps"]),
            r["path"],
            r["install"],
            r["old_use"],
            r["clear"],
        )
    )
    return rows, issues


def reentry_question(material, facts):
    """Expose source locations without disclosing any target, expected value or trace label."""
    lines = [
        "FIELD USE BEFORE REPLACEMENT (possible source paths)",
        "A new invocation can first act on the previous handle. A different operation can clear the field in between. Check which of the following paths the two clients can really exercise.",
    ]
    for r in facts:
        lines.append(
            f"{r['path']} | install: {r['install']} | possible intervening clear: {r['clear']} | use on re-entry before new install: {r['old_use']}"
        )
    return material + "\n\n" + "\n".join(lines)


REENTRY = """Select one of the reported paths that can distinguish interpretations of a public requirement. Use A and B as actual validation evidence. Decide whether the contract depends on what happened between two uses of the same owner. Compare the smallest two public schedules that differ on that point. Make the next use real in both. Preserve a way for the client to see what happened to the earlier object even if the owner now refers to another one. A source location is a hypothesis; check reachability and legality. No expected values, assertions, private calls or test code.

Return JSON only {"target":"A call ID","source":"B call ID","keep":"shared objects, activation and legal concrete inputs","control":"ordered baseline actions","variant":"one change borrowed from the other use, with timing","read":"same public measurement, identity and checkpoint in both rows"}. Use actual occurrence IDs from SOURCE CALLS. The author will see A and B and this instruction. If unsupported return {"abstain":"reason"}."""
