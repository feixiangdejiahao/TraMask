"""Follow a test-local factory's returned object and preserve distinct exit contexts."""

import ast
from collections import defaultdict

from eviweave import receiver_exits
from eviweave.anchors import changed_lines
from eviweave.material_connection_search import material_roles
from eviweave.material_io import material_bytes
from eviweave.python_source_links import (
    PythonSourceIndex,
    _bound_names,
    _called_imports,
)


def arguments(parameters, call):
    positional = [*parameters.posonlyargs, *parameters.args]
    if (len(call.args) > len(positional) or any(isinstance(x, ast.Starred) for x in call.args)
            or any(kw.arg is None for kw in call.keywords)):
        return None
    values = dict(zip((arg.arg for arg in reversed(positional)), reversed(parameters.defaults), strict=False))
    values.update((arg.arg, value) for arg, value in
                  zip(parameters.kwonlyargs, parameters.kw_defaults, strict=True) if value is not None)
    values.update((arg.arg, value) for arg, value in zip(positional, call.args, strict=False))
    known = {arg.arg for arg in [*parameters.args, *parameters.kwonlyargs]}
    seen = {arg.arg for arg in positional[:len(call.args)]}
    for item in call.keywords:
        if item.arg in seen or item.arg not in known:
            return None
        seen.add(item.arg)
        values[item.arg] = item.value
    return values


def branch_value(test, arguments):
    if isinstance(test, ast.Name):
        node = arguments.get(test.id)
        return bool(node.value) if isinstance(node, ast.Constant) else None
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        value = branch_value(test.operand, arguments)
        return None if value is None else not value
    if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name)
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None):
        argument = arguments.get(test.left.id)
        if isinstance(argument, ast.Constant):
            if isinstance(test.ops[0], ast.Is):
                return argument.value is None
            if isinstance(test.ops[0], ast.IsNot):
                return argument.value is not None
    return None


def returned_calls(function, call):
    """Recover feasible returns. An unbound branch keeps both source alternatives."""
    if not isinstance(function, ast.FunctionDef) or function.decorator_list:
        return None
    bound = arguments(function.args, call)
    if bound is None:
        return None
    pending = [(list(reversed(function.body)), bound)]
    results = set()
    while pending:
        steps, bound = pending.pop()
        while steps:
            node = steps.pop()
            if isinstance(node, ast.Return):
                if not isinstance(node.value, ast.Call):
                    return None
                results.add(node.value)
                break
            if isinstance(node, ast.If):
                selected = branch_value(node.test, bound)
                if selected is None:
                    pending.append(([*steps, *reversed(node.orelse)], dict(bound)))
                steps.extend(reversed(node.body if selected is not False else node.orelse))
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.Expr, ast.FunctionDef)):
                for name in _bound_names(node):
                    bound.pop(name, None)
            else:
                return None
        else:
            return None
    return tuple(sorted(results, key=lambda node: (node.lineno, node.col_offset)))


class FactoryIndex(PythonSourceIndex):
    def __init__(self, sources, submitted):
        super().__init__(sources, submitted)
        self.factory_receipts = {}

    def source_calls(self, sid, *, builtin_names=frozenset()):
        calls = super().source_calls(sid, builtin_names=builtin_names)
        source = self.load_source(sid)
        if source is None:
            return calls
        local = []
        for _ in _called_imports(source[0], lambda node: self.imports(node, self.sources[sid]["path"]),
                                 local_calls=local):
            pass
        assigned = {node.value for node in ast.walk(source[0]) if isinstance(node, (ast.Assign, ast.AnnAssign))}
        candidates = defaultdict(set)
        for call, function in local:
            if call in assigned:
                result = returned_calls(function, call)
                candidates[call].add((function, result))
        calls = dict(calls)
        for call, alternatives in candidates.items():
            if len(alternatives) != 1:
                continue
            (function, results), = alternatives
            if results is None:
                continue
            targets = {calls.get(result) for result in results}
            if None in targets or len(targets) != 1:
                continue
            calls[call], = targets
            span = tuple(self.source_span(sid, call))
            self.factory_receipts[sid, span] = {
                "definition": self.source_span(sid, function),
                "returns": [self.source_span(sid, result) for result in results],
                "shapes": tuple(sorted({
                    (tuple(type(value).__name__ for value in result.args),
                     tuple(sorted((item.arg or "**", type(item.value).__name__) for item in result.keywords)))
                    for result in results
                })),
            }
        return calls


def receiver_rows(programs, sources, submitted, patch_text):
    index = FactoryIndex(sources, submitted)
    rows, unresolved = receiver_exits.receiver_exit_rows(programs.values(), sources, submitted, patch_text, index=index)
    for ident, events in list(rows.items()):
        program = programs[ident]
        retained = []
        for event in events:
            factory = index.factory_receipts.get((program["source"], event["setup"]))
            if factory:
                begin, end = factory["definition"]
                if not any(start <= begin and end <= finish for start, finish in program["ranges"]):
                    continue
                event["factory_return"] = factory
            retained.append(event)
        rows[ident] = retained
    return rows, unresolved


def setup_context(event):
    factory = event.get("factory_return", {})
    return factory.get("shapes", ()), event["settings"]


def observation_boundary(plan):
    normal, exceptional = plan["normal_use"], plan["exceptional_use"]
    return (normal["target"], normal["prior"], normal["activation"], exceptional["activation"],
            exceptional["guard"], plan["missing_post_reads"], setup_context(normal), setup_context(exceptional))


def diverse_exit_representatives(plans, programs, agents):
    """Split before subsumption. Keep each condition with its actual side and read."""
    groups = defaultdict(list)
    for plan in plans:
        key = setup_context(plan["normal_use"]), setup_context(plan["exceptional_use"])
        groups[key].append(plan)
    representatives = []
    for key, members in sorted(groups.items()):
        choices, _ = receiver_exits.rank_receiver_exits(members, programs, agents)
        for rank, choice in enumerate(choices, 1):
            size = sum(material_bytes(programs[choice[side]]) for side in ("A", "B"))
            representatives.append((rank, size, choice["A"], choice["B"], key, choice))
    result, seen = [], set()
    for _, _, left, right, _, choice in sorted(representatives, key=lambda row: row[:-1]):
        if (left, right) in seen:
            continue
        seen.add((left, right))
        result.append(choice)
        if len(result) == 10:
            break
    return result


def factory_pairs(authored, pool, sources, submitted, patch_text, *, split):
    if not any(path.endswith(".py") for path in changed_lines(patch_text)):
        return [], []
    python = [p for p in pool.values() if p["path"].endswith(".py")]
    excluded = material_roles(python)["excluded"]
    available = {p["id"]: p for i, p in enumerate(python) if i not in excluded}
    agents = {p["id"] for p in authored} & available.keys()
    rows, unresolved = receiver_rows(available, sources, submitted, patch_text)
    plans = receiver_exits.join_receiver_exits(rows, agents)
    if split:
        return diverse_exit_representatives(plans, available, agents), unresolved
    choices, _ = receiver_exits.rank_receiver_exits(plans, available, agents)
    return choices, unresolved
