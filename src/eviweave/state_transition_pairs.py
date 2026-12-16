"""Find complementary tests that change a shared object's state before observing it."""

from collections import defaultdict
from functools import lru_cache
from pathlib import PurePosixPath

from .anchors import _parser
from .local_edits import apply_edits
from .go_fixture_bindings import _nodes


def _text(n):
    return n.text.decode()


def _f(n, name):
    return n.child_by_field_name(name)


def _inside(n, owner):
    return owner.start_byte <= n.start_byte and n.end_byte <= owner.end_byte


def _assigned(n):
    """The variable assigned just this call in a direct declaration."""
    parent = n.parent
    if (
        parent.type == "expression_list"
        and parent.parent.type == "short_var_declaration"
    ):
        lhs = _f(parent.parent, "left").named_children
        return _text(lhs[0]) if len(lhs) == 1 and lhs[0].type == "identifier" else None
    if parent.type == "variable_declarator" and _f(parent, "value") == n:
        name = _f(parent, "name")
        return _text(name) if name.type == "identifier" else None
    return None


def _method(n):
    if n.type != "call_expression":
        return None
    fn = _f(n, "function")
    if fn.type not in {"selector_expression", "member_expression"}:
        return None
    obj = _f(fn, "operand") or _f(fn, "object")
    field = _f(fn, "field") or _f(fn, "property")
    if obj.type != "identifier":
        return None
    return _text(obj), _text(field)


def _go_events(body):
    # Direct lexical targets only. Lexical owners below the test body are checked
    # where a callback write or counted loop, specifically, is required.
    nodes = list(_nodes(body))
    calls = [n for n in nodes if n.type == "call_expression"]
    methods = [
        (c, *m, _f(c, "arguments").named_children) for c in calls if (m := _method(c))
    ]
    origins = {}
    roots = {}
    for c in calls:
        name = _assigned(c)
        if name:
            if _f(c, "function").type == "identifier":
                roots[name] = _text(_f(c, "function"))
            if m := _method(c):
                origins[name] = m
    rows = []
    for obj, factory in roots.items():
        for loop in (n for n in nodes if n.type == "for_statement"):
            clause = next(
                (n for n in loop.named_children if n.type == "for_clause"), None
            )
            if clause is None:
                continue
            condition = _f(clause, "condition")
            if condition is None or condition.type != "binary_expression":
                continue
            limit = _f(condition, "right")
            index = _f(condition, "left")
            if index.type != "identifier" or not any(
                n.type == "identifier" for n in _nodes(limit)
            ):
                continue
            writes = [
                (m, _text(c))
                for c, o, m, args in methods
                if o == obj
                and _inside(c, loop)
                and any(
                    any(
                        n.type == "identifier" and n.text == index.text
                        for n in _nodes(v)
                    )
                    for v in args
                )
            ]
            for c, o, m, args in methods:
                if (
                    o == obj
                    and c.start_byte > loop.end_byte
                    and len(args) == 1
                    and args[0].type == "int_literal"
                    and writes
                ):
                    rows.append(
                        (
                            "bounded",
                            (factory, m),
                            {
                                "bound": _text(condition),
                                "writes": writes,
                                "probe": _text(c),
                            },
                        )
                    )
        # A callback installed during creation writes a projection of its argument to a local cell.
        creation = next(
            c
            for c in calls
            if _assigned(c) == obj and _f(c, "function").type == "identifier"
        )
        for cb in (n for n in _nodes(creation) if n.type == "func_literal"):
            params = {
                _text(name)
                for decl in _f(cb, "parameters").named_children
                for name in decl.children_by_field_name("name")
            }
            for write, cell, _, written in methods:
                if not _inside(write, cb) or not any(
                    n.type == "selector_expression"
                    and _text(_f(n, "operand")) in params
                    for arg in written
                    for n in _nodes(arg)
                ):
                    continue
                for c, o, m, args in methods:
                    if o != obj or c.start_byte <= creation.end_byte or len(args) != 1:
                        continue
                    if any(
                        recv == cell and not arg and _inside(read, args[0])
                        for read, recv, _, arg in methods
                    ):
                        rows.append(
                            (
                                "callback_key",
                                (factory, m),
                                {"write": _text(write), "probe": _text(c)},
                            )
                        )

    for child, (obj, make) in origins.items():
        if obj not in roots:
            continue
        for commit, receiver, apply, args in methods:
            if receiver != obj or not any(
                a.type == "identifier" and _text(a) == child for a in args
            ):
                continue
            effects = defaultdict(list)
            for c, o, m, arguments in methods:
                if o == child and arguments and c.end_byte < commit.start_byte:
                    effects[m].append(_text(c))
            for getter, gobj, read, read_args in methods:
                var = _assigned(getter)
                if not (
                    gobj == child
                    and not read_args
                    and var
                    and getter.start_byte > commit.end_byte
                ):
                    continue
                for c, o, m, arguments in methods:
                    if (
                        o != obj
                        or c.start_byte <= getter.end_byte
                        or len(arguments) != 1
                    ):
                        continue
                    arg = arguments[0]
                    if (
                        arg.type == "binary_expression"
                        and _f(arg, "left").text.decode() == var
                        and _f(arg, "operator").text in {b"+", b"-"}
                    ):
                        mode = "offset"
                    elif (
                        arg.type == "identifier"
                        and _text(arg) == var
                        and (sub := _assigned(c))
                        and any(
                            n.type == "unary_expression"
                            and n.start_byte > c.end_byte
                            and _f(n, "operator").text == b"<-"
                            and _text(_f(n, "operand")) == sub
                            for n in nodes
                        )
                    ):
                        mode = "subscription"
                    else:
                        continue
                    for mutation, writes in effects.items():
                        rows.append(
                            (
                                mode,
                                (roots[obj], make, mutation, apply, read),
                                {
                                    "changes": writes,
                                    "apply": _text(commit),
                                    "read": _text(getter),
                                    "use": _text(c),
                                },
                            )
                        )
    return rows


def _js_events(body, imports):
    nodes = list(_nodes(body))
    variables = {
        _text(_f(n, "name")): _f(n, "value")
        for n in nodes
        if n.type == "variable_declarator"
        and _f(n, "name").type == "identifier"
        and _f(n, "value") is not None
    }
    rows = []
    for obj, ctor in variables.items():
        if (
            ctor.type != "new_expression"
            or _f(ctor, "constructor").type != "identifier"
        ):
            continue
        constructor = _text(_f(ctor, "constructor"))
        if constructor not in imports:
            continue
        args = _f(ctor, "arguments")
        if args is None:
            continue
        for index, options in enumerate(args.named_children):
            if options.type != "object":
                continue
            for prop in options.named_children:
                if prop.type != "pair":
                    continue
                ref = _f(prop, "value")
                if (
                    ref.type != "identifier"
                    or (cb := variables.get(_text(ref))) is None
                    or cb.type != "arrow_function"
                ):
                    continue
                port = (
                    imports[constructor],
                    constructor,
                    index,
                    _text(_f(prop, "key")),
                )
                params = (
                    {
                        _text(_f(p, "pattern"))
                        for p in _f(cb, "parameters").named_children
                        if _f(p, "pattern") is not None
                    }
                    if _f(cb, "parameters")
                    else set()
                )
                use_body = _f(cb, "body")
                # Track the specific local assigned a real parameter field by this callback.
                for assign in (
                    n for n in _nodes(use_body) if n.type == "assignment_expression"
                ):
                    left, right = _f(assign, "left"), _f(assign, "right")
                    if (
                        left.type != "identifier"
                        or right.type != "member_expression"
                        or _text(_f(right, "object")) not in params
                    ):
                        continue
                    for read in nodes:
                        if (
                            read.type == "member_expression"
                            and read.start_byte > ctor.end_byte
                            and _f(read, "object").text == left.text
                        ):
                            rows.append(
                                (
                                    "retained",
                                    port,
                                    {"store": _text(assign), "read": _text(read)},
                                )
                            )
                # An async callback directly returns a concrete value or expression without waiting
                # on an unresolved promise; require a later interaction after a resolved result was observed.
                if not any(n.type == "async" for n in cb.children):
                    continue
                returns = (
                    [
                        n.named_children[0]
                        for n in _nodes(use_body)
                        if n.type == "return_statement" and n.named_children
                    ]
                    if use_body.type == "statement_block"
                    else [use_body]
                )
                if not returns or any(
                    v.type in {"new_expression", "await_expression"} for v in returns
                ):
                    continue
                reads = [
                    n
                    for n in nodes
                    if n.type == "member_expression"
                    and _text(_f(n, "object")) == obj
                    and n.parent.type == "arguments"
                    and n.parent.parent.type == "call_expression"
                    and n.parent.parent.parent.type == "member_expression"
                ]
                calls = [
                    (n, m)
                    for n in nodes
                    if (m := _method(n))
                    and _f(n, "arguments").named_children
                    and any(
                        _text(a) == m[0]
                        for a in options.named_children
                        if a.type == "shorthand_property_identifier"
                    )
                ]
                waits = [
                    n
                    for n in nodes
                    if n.type == "await_expression" and n.start_byte > ctor.end_byte
                ]
                for observed in reads:
                    comparison = observed.parent.parent.parent.parent
                    if comparison.type != "call_expression":
                        continue
                    expected = _f(comparison, "arguments").named_children
                    same = next(
                        (
                            v
                            for v in returns
                            if any(
                                v.type == x.type and v.text == x.text for x in expected
                            )
                        ),
                        None,
                    )
                    if same is None:
                        continue
                    if not any(w.end_byte < observed.start_byte for w in waits):
                        continue
                    prior = {m for n, m in calls if n.end_byte < observed.start_byte}
                    later = next(
                        (
                            n
                            for n, m in calls
                            if m in prior and n.start_byte > observed.end_byte
                        ),
                        None,
                    )
                    if later:
                        rows.append(
                            (
                                "completed",
                                port,
                                {
                                    "result": _text(same),
                                    "read": _text(observed),
                                    "next": _text(later),
                                },
                            )
                        )
    return rows


@lru_cache(maxsize=128)
def _events(path, text, start, stop):
    suffix = PurePosixPath(path).suffix
    tree = _parser(suffix).parse(text.encode()).root_node
    node = tree.descendant_for_byte_range(start, stop - 1)
    if node.has_error:
        return [], "unparsed_test_body"
    if suffix == ".go":
        return _go_events(node), None
    # The public constructor name is meaningful within its actual imported module.
    imports = {}
    for n in tree.named_children:
        if n.type == "import_statement":
            module = _text(_f(n, "source"))
            for spec in _nodes(n):
                if spec.type == "import_specifier":
                    imports[_text(_f(spec, "alias") or _f(spec, "name"))] = module
                if spec.type == "identifier" and spec.parent.type == "import_clause":
                    imports[_text(spec)] = module
    return _js_events(node, imports), None


def state_transition_pairs(agents):
    """Rank three observable state transitions by the smallest complete program pair."""
    domain = defaultdict(lambda: defaultdict(list))
    sizes = {}
    issues = []
    for p in agents:
        suffix = PurePosixPath(p["path"]).suffix
        if p["kind"] != "formal_test" or suffix not in {
            ".go",
            ".js",
            ".ts",
            ".tsx",
            ".jsx",
        }:
            continue
        source = p["text"]
        if suffix != ".go" and not ("new " in source and "=>" in source):
            continue
        offset = 0
        for a, b in p["ranges"]:
            lo, hi = p["body_range"]
            if a <= lo < hi <= b:
                rows, issue = _events(
                    p["path"], source, lo - a + offset, hi - a + offset
                )
                if issue:
                    issues.append((p["id"], issue))
                for role, port, evidence in rows:
                    domain[(str(PurePosixPath(p["path"]).parent), port)][role].append(
                        (p["id"], evidence)
                    )
                break
            offset += b - a + 1
        sizes[p["id"]] = len(source.encode()) + sum(
            sum(b - a + 1 for a, b in part["ranges"]) - 1 for part in p["parts"]
        )
    offers = []
    for left, right in [
        ("bounded", "callback_key"),
        ("offset", "subscription"),
        ("retained", "completed"),
    ]:
        pairs = []
        for port, roles in domain.items():
            for a, ea in roles[left]:
                for b, eb in roles[right]:
                    if a != b:
                        pairs.append((sizes[a] + sizes[b], a, b, port, ea, eb))
        if pairs:
            _, a, b, port, ea, eb = min(pairs, key=lambda q: q[:3])
            offers.append(
                {
                    "kind": left + "_" + right,
                    "A": a,
                    "B": b,
                    "port": port,
                    "left": ea,
                    "right": eb,
                    "pairs": len({(a, b) for _, a, b, *_ in pairs}),
                }
            )
    return offers, issues
