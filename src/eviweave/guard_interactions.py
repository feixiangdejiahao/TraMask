"""Cross an uncovered two-input entry guard using witnessed Python arguments.

The first branch precedes any writes to the formals. Its value says which
path could be exercised, never what the observable result should be.
"""

import ast
import operator
from bisect import bisect_left
from collections import defaultdict
from itertools import islice
from pathlib import PurePosixPath

from .behavior_paths import Contrast, Edit, position
from .observation_search import JointConditions
from .python_source_links import _bound_names, _called_imports, _import_bindings
from .reference_observations import _span_fn


def _entry(fn):
    """Only pure binary decisions over two distinct, directly bound names."""
    if fn.decorator_list or fn.args.vararg or fn.args.kwarg:
        return
    if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn)):
        return
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    if not body:
        return
    first = body[0]
    if isinstance(first, ast.Return):
        first = first.value
    if not isinstance(first, (ast.If, ast.IfExp)):
        return
    test = first.test
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left, right = test.left, test.comparators[0]
        compare = {
            ast.Lt: operator.lt,
            ast.LtE: operator.le,
            ast.Gt: operator.gt,
            ast.GtE: operator.ge,
            ast.Eq: operator.eq,
            ast.NotEq: operator.ne,
        }.get(type(test.ops[0]))
        scalar = int
    elif isinstance(test, ast.BoolOp) and len(test.values) == 2:
        left, right = test.values
        compare = operator.and_ if isinstance(test.op, ast.And) else operator.or_
        scalar = bool
    else:
        return
    if (
        compare
        and isinstance(left, ast.Name)
        and isinstance(right, ast.Name)
        and left.id != right.id
    ):
        return test, (left.id, right.id), compare, scalar


def _arguments(fn, names, scalar, call):
    """Keep the original keyword order and replace the value, not its label."""
    positional = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    signature = {*positional, *(a.arg for a in fn.args.kwonlyargs)}
    keys = [*positional[: len(call.args)], *(k.arg for k in call.keywords)]
    values = [*call.args, *(k.value for k in call.keywords)]
    if (
        not len(fn.args.posonlyargs) <= len(call.args) <= len(positional)
        or len(values) != len(signature)
        or set(keys) != signature
        or not set(names) <= signature
        or any(isinstance(v, ast.Starred) for v in values)
    ):
        return
    result = []
    for name in names:
        i = keys.index(name)
        node = values[i]
        literal = node
        if (
            scalar is int
            and isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
        ):
            literal = node.operand
        if not isinstance(literal, ast.Constant) or type(literal.value) is not scalar:
            return
        result.append((ast.literal_eval(node), "arg" + str(i), node))
    return result


def _clients(index, sources):
    """Resolve only explicit imports of unique submitted module functions."""
    modules = defaultdict(list)
    for path, raw in sources:
        if not path.endswith(".py"):
            continue
        parts = PurePosixPath(path).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        for i in range(len(parts)):
            modules[parts[i:]].append((path, raw))
    if not modules:
        return

    def imports(stmt):
        # An explicit relative import needs a package context which may
        # have been lost in a validation fragment. Mask that local name.
        if isinstance(stmt, ast.Import):
            return dict.fromkeys(_import_bindings(stmt), ("<module>",))
        if stmt.level:
            return _import_bindings(stmt, ("<relative>",))
        return _import_bindings(stmt)

    for label in index.by_label:
        program = index.programs[index.ids[label]]
        if (
            not program["path"].endswith(".py")
            or "from" not in program["text"]
            or not any(
                len(index.calls[at]["inputs"]) >= 2 for at in index.by_label[label]
            )
        ):
            continue
        tree = index.python_tree(label)
        if not tree:
            continue
        span = _span_fn(program["text"])
        for call, target in _called_imports(
            tree, imports, scope_names=index.python_scope_names
        ):
            if (
                not isinstance(call.func, ast.Name)
                or len(target) < 2
                or target[-1].startswith("_")
            ):
                continue
            matches = modules.get(target[:-1], ())
            if len(matches) != 1:
                continue
            at = index.location.get((label, tuple(span(call))))
            if at and index.events[at]["reads"]:
                yield matches[0], target[-1], at, call, span


def guard_interactions(index, paths, sources, *, issues):
    """Complete a missing guard outcome by moving one input to the same formal."""
    hosts = {p.calls[0] for p in paths}
    calls = defaultdict(lambda: defaultdict(list))
    for (path, raw), name, at, call, span in _clients(index, sources):
        calls[path, raw][name].append((at, call, span))

    for (path, raw), groups in calls.items():
        groups = {
            name: sites
            for name, sites in groups.items()
            if len({at[0] for at, _, _ in sites}) > 1
            and any(at in hosts for at, _, _ in sites)
        }
        if not groups:
            continue
        tree = index.python_source(path, raw, issues)
        if not tree or any(
            isinstance(stmt, ast.ImportFrom) and any(a.name == "*" for a in stmt.names)
            for stmt in tree.body
        ):
            continue
        definitions = defaultdict(list)
        for stmt in tree.body:
            for name in _bound_names(stmt) & groups.keys():
                definitions[name].append(stmt)
        for name, sites in groups.items():
            if len(definitions[name]) != 1:
                continue
            (fn,) = definitions[name]
            if not isinstance(fn, ast.FunctionDef) or not (guard := _entry(fn)):
                continue
            yield from _crossings(path, fn, guard, sites, hosts, index)


def _crossings(path, fn, guard, sites, hosts, index):
    name = fn.name
    test, names, compare, scalar = guard
    rows = {}
    for at, call, span in sites:
        if args := _arguments(fn, names, scalar, call):
            rows[at] = [(v, slot, tuple(span(n))) for v, slot, n in args]
    predicate = ast.unparse(test)
    # The coordinate is the truth of this declaration's entry guard. Other
    # observed calls can close it, including those with different operands.
    cells = JointConditions(index)
    for at, (left, right) in rows.items():
        outcome = compare(left[0], right[0])
        if at in hosts:
            cells.observe(at, (), outcome, at)
        else:
            cells.cover(at, (), outcome)

    for i, formal in enumerate(names):
        donors = defaultdict(dict)
        for peer, pair in rows.items():
            donors[pair[i][0]].setdefault(peer[0], peer)
        values = sorted(donors)

        def alternatives(row, i=i, donors=donors, values=values):
            at = row.at
            pair = rows[at]
            before = pair[i][0]
            other = pair[1 - i][0]
            # A pure binary test changes only at equality or on one
            # side of it. Inspect the adjacent witnessed operands.
            # Two distinct fragments suffice to exclude this host.
            j = bisect_left(values, other)
            options = (
                (abs(v - before), v, peer)
                for v in values[max(0, j - 1) : j + 1 + int(other in donors)]
                if (compare(other, v) if i else compare(v, other)) != row.value
                for peer in islice(donors[v].values(), 2)
                if peer[0] != at[0]
            )
            if nearest := min(options, default=None):
                _, after, donor = nearest
                yield donor, not row.value, (after, donor)

        for at, (after, donor) in cells.gaps(alternatives):
            before, slot, span = rows[at][i]
            other = rows[at][1 - i][0]
            host = at[0]
            lo, hi = span
            start, stop = index.calls[at]["range"]
            raw_client = index.raw[host]
            replacement = index.text(donor[0], rows[donor][i][2])
            changed = (
                raw_client[start:lo].decode()
                + replacement
                + raw_client[hi:stop].decode()
            )
            yield Contrast(
                at,
                donor,
                slot,
                f"Repeat {host}'s setup through {name} at {position(raw_client, start)}. Keep {names[1 - i]}={other!r} and all other arguments fixed.",
                f"Run {index.call(at)} once.",
                f"Use {donor[0]}'s {formal}={after!r} in {changed} to cross the entry condition {predicate} from {path} L{test.lineno}.",
                f"Immediately capture the actual {name} return value or exception in each row before any later use or check.",
                kind="condition",
                consumer=at,
                requirements=(
                    ("guard_function", name),
                    (
                        "guard_arguments",
                        [
                            {formal: value, names[1 - i]: other}
                            for value in (before, after)
                        ],
                    ),
                ),
                conditions=(
                    ("guard", path, test.lineno, predicate),
                    ("change", formal, before, after),
                ),
                delta=Edit(index.text(host, span), replacement, name + " result", span),
                proof=(path, test.lineno, at, donor),
            )
