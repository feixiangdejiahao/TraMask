"""Cross the namespace of an expression consumer with a captured import binding."""

import ast

from .python_source_links import _bound_names, _called_imports, _import_bindings
from .reference_observations import _span_fn

# With a single argument these Python primitives use the caller's namespace.
_DYNAMIC = {"eval", "exec"}


def _module_imports(index):
    """Import witnesses with their real local spellings, including aliases."""
    for label, use in index.uses.items():
        if not use["path"].endswith(".py") or "import" not in use["text"]:
            continue
        for stmt in index.root(label).named_children:
            if (
                stmt.type != "import_statement"
                or stmt.has_error
                or not index.live_range(label, stmt.byte_range)
            ):
                continue
            for entry in stmt.children_by_field_name("name"):
                alias = entry.child_by_field_name("alias")
                if alias is None:
                    name = module = entry.text.decode().split(".")[0]
                else:
                    name = alias.text.decode()
                    module = entry.child_by_field_name("name").text.decode()
                yield (name, module), use["label"], stmt.text.decode()


def _still_visible(tree, consumer, producer, path, scope_names):
    """Resolve the same name at consumption, including intervening rebindings."""
    if producer.func.id in _bound_names(consumer):
        return False
    # The probe only reads a name. It leaves the scope's bindings unchanged.
    probe = ast.Call(producer.func, [], [])
    consumer.args.append(probe)
    try:
        return (probe, path) in _called_imports(
            tree, _import_bindings, scope_names=scope_names
        )
    finally:
        consumer.args.pop()


def _captures(index, label, sites):
    """Only direct imported calls flowing into an unshadowed consumer."""
    consumers = [
        c
        for c in sites
        if c["api"] in _DYNAMIC
        and len(c["inputs"]) == 1
        and c["providers"][0]["operation_ranges"]
    ]
    if not consumers:
        return
    if not (tree := index.python_tree(label)):
        return
    program = index.programs[index.ids[label]]
    span = _span_fn(program["text"])
    calls = {
        tuple(span(call)): (call, path)
        for call, path in _called_imports(
            tree,
            _import_bindings,
            builtin_names=_DYNAMIC,
            scope_names=index.python_scope_names,
        )
        if isinstance(call.func, ast.Name) and "*" not in path
    }
    # Preserve the consumer's direct comparison, replacing the invocation so
    # it is not replayed in the original namespace during the read.
    reads = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Call)
            and all(isinstance(n, (ast.Constant, ast.Name)) for n in node.comparators)
            and not any(
                isinstance(n, ast.Name) and n.id == "result" for n in node.comparators
            )
        ):
            check = ast.Compare(
                ast.Name("result", ast.Load()), node.ops, node.comparators
            )
            reads[node.left] = ast.unparse(check)
    for site in consumers:
        loc = tuple(site["range"])
        if loc not in calls or calls[loc][1] != ("builtins", site["api"]):
            continue
        consume = calls[loc][0]
        if not consume.args or isinstance(consume.args[0], ast.Starred):
            continue
        sources = site["providers"][0]["operation_ranges"]
        for _, start, end in sources:
            if (start, end) in calls and (label, (start, end)) in index.location:
                producer, path = calls[start, end]
                if _still_visible(
                    tree, consume, producer, path, index.python_scope_names
                ):
                    yield consume, producer, path, len(sources), reads.get(consume)
