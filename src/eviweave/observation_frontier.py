"""A compact view of observed paths and the other uses of their operations.

The unit is a slot along a path to a read. Alternative calls are leads for the
same operation, not assumed to be legal substitutions. A rendering budget
limits the evidence index, never the author's original fragments.
"""

from collections import defaultdict
from heapq import heapify, heappop, heappush

from .anchors import _nodes
from .consumption import before_read, prior_uses
from .observation_gaps import HOSTS
from .program_ranking import _terms


def rendered_reads(index, runs):
    """Group matched output lines by source use, retaining execution order.

    Do not send process output to a model. Different renderings of an argument
    list witness variation, not which of several operands was responsible.
    """
    evidence = defaultdict(dict)
    for i, history in runs.items():
        if i not in index.labels:
            continue
        label = index.labels[i]
        for run in history:
            for item in run["observations"]:
                key = (
                    label,
                    tuple(item["call_range"]),
                    item["source_line"],
                    item["expression"],
                    item["arguments"],
                )
                evidence[key].setdefault(run["ref"], []).append(
                    (item["output_line"], item["value_text"])
                )
    return [
        {
            "use": label,
            "line": line,
            "call_range": span,
            "arguments": count,
            "expression": expr,
            "observations": {
                ref: [n for n, _ in values] for ref, values in by_run.items()
            },
            "changes_within_run": any(
                len({v for _, v in vs}) > 1 for vs in by_run.values()
            ),
        }
        for (label, span, line, expr, count), by_run in evidence.items()
    ]


def enclosing_branch(call):
    """Describe the closest enclosing branch within this function."""
    return next(enclosing_branches(call), None)


def enclosing_branches(call):
    """The path condition in this scope, including excluded earlier arms."""
    node = call
    while (parent := node.parent) is not None:
        if parent.type in {
            "function_definition",
            "function_declaration",
            "arrow_function",
            "function_expression",
            "method_definition",
            "lambda",
            "func_literal",
        }:
            break
        if parent.type in {
            "if_statement",
            "ternary_expression",
            "conditional_expression",
            "elif_clause",
        }:
            condition = parent.child_by_field_name("condition")
            yes = parent.child_by_field_name("consequence")
            no = parent.child_by_field_name("alternative")
            if parent.type == "conditional_expression":
                parts = [c for c in parent.named_children if c.type != "comment"]
                if len(parts) == 3:
                    yes, condition, no = parts
            if parent.type == "if_statement" and node.type in {
                "elif_clause",
                "else_clause",
            }:
                for arm in parent.children_by_field_name("alternative"):
                    if arm == node:
                        break
                    if prior := arm.child_by_field_name("condition"):
                        yield prior, "false"
                no = node
            if condition and not condition.has_error and node in (yes, no):
                yield condition, "true" if node == yes else "false"
        node = parent


def _guard(call):
    if branch := enclosing_branch(call):
        condition, polarity = branch
        return f" [if {_compact(condition.text.decode())} is {polarity}]"
    return ""


def _conditions(node):
    """Only lexical conditions within the same function can constrain a read."""
    if guard := _guard(node):
        yield guard.strip()
    while (parent := node.parent) is not None:
        if parent.type in {
            "function_definition",
            "function_declaration",
            "arrow_function",
            "function_expression",
            "method_definition",
            "lambda",
            "func_literal",
        }:
            break
        if parent.type in {"except_clause", "catch_clause"}:
            yield "[exception handler]"
        if parent.type == "finally_clause":
            yield "[finally]"
        if (
            parent.type == "try_statement"
            and parent.child_by_field_name("body") == node
        ):
            yield "[protected operation, check both exits before recovery]"
        if (
            parent.type == "with_statement"
            and parent.child_by_field_name("body") == node
        ):
            yield "[inside resource scope]"
        node = parent


def delegation(index):
    """A host field, the expression consuming it, and another use of that callee.

    The field name and callee syntax locate hypotheses. They do not prove
    receiver identity or even equality of the two resolved functions.
    """
    from .anchors import _parser
    from .directed_index import _grammar

    fields, clients = defaultdict(list), defaultdict(dict)
    for at, site in index.calls.items():
        label = at[0]
        root = index.roots[label]
        call = root.named_descendant_for_byte_range(*site["range"])
        fn = call.child_by_field_name("function")
        if fn is not None and not call.has_error:
            args = call.child_by_field_name("arguments")
            if args:
                shape = tuple(a.type for a in args.named_children)
                clients[fn.text].setdefault(shape, at)
        if not label.startswith("U") or index.uses[label]["kind"] not in HOSTS:
            continue
        for slot in site["inputs"]:
            if not slot["slot"].startswith("arg"):
                continue
            arg = root.named_descendant_for_byte_range(*slot["range"])
            if arg.type not in {"object", "dictionary", "keyword_argument"}:
                continue
            for pair in [arg] if arg.type == "keyword_argument" else arg.named_children:
                if pair.type not in {"pair", "keyword_argument"} or pair.has_error:
                    continue
                key = pair.child_by_field_name("key") or pair.child_by_field_name(
                    "name"
                )
                if key:
                    name = key.text.strip(b"'\"").decode()
                    if _terms(name) & index.request:
                        fields[name].append(at)
    seen = set()
    for label, use in index.uses.items():
        if not label.startswith("D") or not (language := _grammar(use["path"])):
            continue
        root = _parser(language).parse(use["text"].encode()).root_node
        for c in _nodes(root):
            if c.type not in {"call", "call_expression"} or c.has_error:
                continue
            fn = c.child_by_field_name("function")
            args = c.child_by_field_name("arguments")
            if not fn or not args or fn.text not in clients:
                continue
            form = tuple(a.type for a in args.named_children)
            for arg in args.named_children:
                if arg.type not in {
                    "attribute",
                    "member_expression",
                    "selector_expression",
                }:
                    continue
                field = arg.named_children[-1].text.decode()
                if field not in fields:
                    continue
                at = min(fields[field], key=lambda p: len(index.call(p)))
                for shape, other in clients[fn.text].items():
                    guard = _guard(c)
                    key = field, fn.text, form, shape, guard
                    if other[0] == at[0] or form == shape or key in seen:
                        continue
                    seen.add(key)
                    yield (
                        f"{at[0]} {_compact(index.call(at))} | {label} {_compact(c.text.decode())}{guard} | "
                        f"alternative {other[0]} {_compact(index.call(other))}"
                    )


def _line(index, at):
    return 1 + index.raw[at[0]].count(b"\n", 0, index.calls[at]["range"][0])


def _compact(text, limit=130):
    # One-line display only. Binding uses the unmodified original bytes.
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _entry(index, path):
    label = path.calls[0][0]
    lines = [
        label,
        f"L{_line(index, path.calls[0])}",
        _compact(index.call(path.calls[0])),
    ]
    for at, slot, kind in zip(path.calls[1:], path.slots, path.kinds, strict=True):
        via = {"direct": "->", "derived": "~>", "state": "-state?>"}[kind]
        lines.append(f"{via} {index.calls[at]['api']}[{slot}]")
    read = index.text(label, path.read)
    lines.append("read " + _compact(read))
    return " ".join(lines)


def _spread(entries, limit, *, numbered=False, preferred=frozenset()):
    used = set()
    selected = []

    def priority(features):
        return -len(features & preferred), -len(features)

    # The old gain is an upper bound. Only re-score the best remaining
    # candidate until it still wins after discounting selected features.
    queue = [
        (priority(features), len(text), i) for i, (text, features) in entries.items()
    ]
    heapify(queue)
    while queue and limit > 0:
        bound, size, i = heappop(queue)
        size_with_id = size + (len(f"R{len(selected) + 1} ") if numbered else 0)
        if size_with_id + 1 > limit:
            continue
        _, features = entries[i]
        fresh = features - used
        if not fresh:
            continue
        gain = priority(fresh)
        if gain > bound:
            heappush(queue, (gain, size, i))
            continue
        selected.append(i)
        used.update(features)
        limit -= size_with_id + 1
    return selected


def frontier(index, observed, *, limit=10000):
    """Greedily expose independent slot edges linking public names to reads."""
    rendered = {(r["use"], r["call_range"]): r for r in observed}
    entries = {}
    for j, p in enumerate(index.routes):
        label = p.calls[0][0]
        if not label.startswith("U") or index.uses[label]["kind"] not in HOSTS:
            continue
        apis = [index.calls[at]["api"] for at in p.calls]
        symbols = [set(_terms(a.rsplit(".", 1)[-1])) & index.request for a in apis]
        read = index.text(label, p.read)
        public = set(_terms(read)) & index.request
        edges = {
            (apis[k], role, kind, apis[k + 1])
            for k, (role, kind) in enumerate(zip(p.slots, p.kinds, strict=True))
            if symbols[k] or symbols[k + 1]
        }
        effects = {(apis[-1], w) for w in public}
        if not (edges or effects):
            continue
        features = edges | effects
        text = _entry(index, p)
        for at in p.calls:
            span = tuple(index.calls[at]["range"])
            runtime = rendered.get((label, span))
            if runtime:
                features.add(("observed", label, span))
                change = ""
                if runtime["changes_within_run"]:
                    change = (
                        ", joint rendering varies"
                        if runtime["arguments"] > 1
                        else ", varies"
                    )
                text += f" [labelled output L{runtime['line']}{change}]"
        entries[j] = (text, features)
    return [entries[i][0] for i in _spread(entries, limit)]


def path_facts(index, anchors, *, limit=5000, routes=None):
    """Describe visible consumer chains, previous uses and competing inputs.

    Treat alternative uses as leads. Neither API spelling nor the presence
    of an exception handler proves that a particular branch was reached.
    """
    ids = {a.at: name for name, a in anchors.items() if a.at[1] is not None}
    targets = dict.fromkeys(
        label
        for label, _ in ids
        if label.startswith("U") and index.uses[label]["kind"] in HOSTS
    )
    peers = defaultdict(dict)
    operands = {}
    for at in ids:
        group = peers[index.calls[at]["api"]].setdefault(index.call(at), {})
        if len(group) < 2:
            group.setdefault(at[0], at)
        operands[at] = index.operands(at)
    public = {api: _terms(api) & index.request for api in peers}
    entries = {}
    paths = {}
    preferred = set()
    candidates = (path for label in targets for path in index.routes_by_label[label])
    for i, path in enumerate(candidates):
        if not all(at in ids for at in index.schedule(path)):
            continue
        label = path.calls[0][0]
        locate = index.roots[label].named_descendant_for_byte_range
        end = path.calls[-1]
        read = locate(*path.read)
        features = set()
        chain = [ids[path.calls[0]]]
        for prev, at, role, kind in zip(
            path.calls[:-1], path.calls[1:], path.slots, path.kinds, strict=True
        ):
            edge = f"{ids[at]}[{role}]"
            features.add(
                ("edge", index.calls[prev]["api"], role, kind, index.calls[at]["api"])
            )
            if kind == "direct":
                previous = prior_uses(index, at, role)
                if previous:
                    edge += " after " + ", ".join(ids[p] for p in previous)
                    features.add(("history", at, previous[-1]))
            else:
                edge += f" ({kind}?)"
            chain.append(edge)
        guards = dict.fromkeys(
            cond
            for node in [*(locate(*index.calls[p]["range"]) for p in path.calls), read]
            for cond in _conditions(node)
        )
        features.update(("guard", cond) for cond in guards)
        # A field access need not be a call. Track the subject through prior
        # actions even when there is no matching previous observer.
        if history := before_read(index, path):
            chain[-1] += " after " + ", ".join(ids[p] for p in history)
            features.add(("history", end, history[-1]))
        alternatives = []
        for at in path.calls:
            api = index.calls[at]["api"]
            features.update(("request", api, t) for t in public[api])
            features.update(
                ("source", api, kind, slot)
                for kind, slot, other in index.dependencies.get(at, ())
                if other in ids
            )
            for expr, group in peers[api].items():
                peer = next((p for label, p in group.items() if label != at[0]), None)
                if not peer or expr == index.call(at):
                    continue
                left, right = operands[at], operands[peer]
                diff = sorted(
                    k
                    for k in left.keys() | right.keys()
                    if k.startswith("arg") and left.get(k) != right.get(k)
                )
                if diff:
                    roles = ",".join(diff)
                    alternatives.append(f"{ids[at]} vs {ids[peer]} on {roles}")
                    features.add(("alternative", api, roles))
                    break
        # A contract can name a field without naming the factory or the
        # test helper that returns its owner. Visit each such field and
        # each producing call before repeating projections of that call.
        if read.type in {
            "attribute",
            "member_expression",
            "selector_expression",
            "field_expression",
        }:
            field = read.named_children[-1].text.decode()
            if _terms(field) & index.request:
                projection = {("field", field), ("producer", end)}
                preferred.update(projection)
                features.update(projection)
        if not features:
            continue
        # Replaying the same setup or reporting call in another test does
        # not add a new reading. Guards, flow and history remain separate.
        features.add(("read", index.calls[end]["api"], read.text))
        text = " → ".join(chain) + " read " + _compact(read.text.decode())
        if guards:
            text += " " + " ".join(guards)
        if alternatives:
            text += " | compare " + ", ".join(alternatives)
        entries[i] = text, features
        paths[i] = path
    visible = []
    for i in _spread(entries, limit, numbered=routes is not None, preferred=preferred):
        text = entries[i][0]
        if routes is not None:
            name = f"R{len(routes) + 1}"
            routes[name] = paths[i]
            text = f"{name} {text}"
        visible.append(text)
    return visible
