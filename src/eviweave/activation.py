"""Preserve the setup that makes a transfer executable in its original fixtures."""

from functools import cache
from pathlib import PurePosixPath

from .anchors import _parser
from .validation_programs import _js_import_bindings, _jsx_providers


def _initializers(block):
    """Only name direct, immutable call results in this lexical scope."""
    for stmt in block.named_children:
        if stmt.type != "lexical_declaration" or stmt.children[0].type != "const":
            continue
        for decl in stmt.named_children:
            name = decl.child_by_field_name("name")
            value = decl.child_by_field_name("value")
            if (
                name
                and name.type == "identifier"
                and value
                and value.type in {"new_expression", "call_expression"}
            ):
                yield name.text.decode()


def _fixture(program, root):
    # Ranges are source intervals, possibly coalescing several statements.
    # Project the start of the registration into the actual sliced program.
    start = program["body_range"][0]
    pos = 0
    for lo, hi in program["ranges"]:
        if lo <= start < hi:
            pos += start - lo
            break
        pos += hi - lo + 1
    else:
        return (), ""
    node = root.named_descendant_for_byte_range(pos, pos + 1)
    scopes = []
    body = None
    while node:
        if node.type in {"statement_block", "program"}:
            scopes.append(node)
        elif node.type == "call_expression" and node.start_byte == pos:
            args = node.child_by_field_name("arguments")
            if args:
                for arg in args.named_children:
                    if arg.type in {"arrow_function", "function_expression"}:
                        body = arg.child_by_field_name("body")
        node = node.parent
    hooks, shared = [], []
    for scope in reversed(scopes):
        for stmt in scope.named_children:
            if stmt.type != "expression_statement":
                continue
            call = stmt.named_child(0)
            callee = call.child_by_field_name("function")
            if callee and callee.text in {b"beforeEach", b"setup"}:
                hooks.append(stmt.text.decode())
        shared.extend(_initializers(scope))
    if not hooks:
        return (), ""
    local = list(_initializers(body)) if body else []
    lifetime = ""
    if shared:
        lifetime += (
            " Keep suite initializers outside the rows: " + ", ".join(shared) + "."
        )
    if local:
        lifetime += (
            " Recreate these test-local bindings inside each row after setup: "
            + ", ".join(local)
            + ". Never share them across rows."
        )
    return tuple(hooks), lifetime


def _activation(program, root=None):
    suffix = PurePosixPath(program["path"]).suffix
    if (
        suffix not in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
        or "body_range" not in program
    ):
        return (), (), ""
    raw = program["text"].encode()
    jsx = suffix in {".jsx", ".tsx"}
    if root is None:
        root = _parser(suffix).parse(raw).root_node
    hooks, lifetime = _fixture(program, root)
    if "factory_registration" not in program and not jsx:
        return hooks, (), lifetime
    imports = {
        name: module
        for _, name, module, _ in _js_import_bindings(raw, root, values_only=True)
    }
    # The factory can be used implicitly in JSX even when the test body
    # never spells its name. Preserve only bindings from this source.
    values = {}
    if jsx:
        for _, name in _jsx_providers(raw, root):
            if name in imports:
                values[f"{name} from {imports[name]}"] = None
    # A helper can register a value by loading the module passed into it.
    # A literal spelling of that value need not cause the registration.
    if "factory_registration" not in program:
        return hooks, tuple(values), lifetime
    call = program["factory_registration"]["invocation"]["text"]
    for item in root.named_children:
        if item.type != "expression_statement":
            continue
        expr = item.named_children[0]
        if expr.type != "call_expression" or expr.text.decode().rstrip(
            ";"
        ) != call.rstrip(";"):
            continue
        # Follow the actual value positions. Property names, strings and
        # callback bodies do not establish a runtime registration input.
        stack = list(reversed(expr.child_by_field_name("arguments").named_children))
        while stack:
            value = stack.pop()
            if value.type in {"object", "array", "parenthesized_expression"}:
                stack.extend(reversed(value.named_children))
            elif value.type == "pair":
                stack.append(value.child_by_field_name("value"))
            elif value.type in {"identifier", "shorthand_property_identifier"}:
                name = value.text.decode()
                if name in imports:
                    values[f"{name} from {imports[name]}"] = None
    return hooks, tuple(values), lifetime


def preserve_activation(rows, programs, index=None):
    """The host owns its setup, even when the donor is a branch or declaration.

    The versioned slice already restricts hooks to enclosing scopes. An
    unrelated donor fixture must not replace or suppress the host fixture.
    """

    @cache
    def activation(i):
        root = index.roots.get(index.labels[i]) if index else None
        return _activation(programs[i], root)

    result = []
    for row in rows:
        if "invalid" in row:
            result.append(row)
            continue
        a, av, lifetime = activation(row["a"])
        bv = activation(row["b"])[1] if isinstance(row["b"], int) else ()
        prelude = []
        for key, values in (("host", av), ("donor", bv)):
            if values:
                prelude.append(
                    f"Preserve the runtime value import from {row[key]}. Use "
                    + ", ".join(values)
                    + "."
                )
        if a:
            # Match execution order, not the order of discovery. A hook and
            # the body can both configure the same object with different values.
            prelude.extend(
                [
                    "Preserve the host's object lifetimes." + lifetime,
                    "At the start of EACH row inline the actions in these hooks once, in order. Do not register hooks.",
                    *a,
                    (
                        "THEN run the host body from its start, including any setup it performs again. "
                        "A later setting overrides a hook setting. Keep each local object alive within that row."
                    ),
                ]
            )
        keep = "\n".join([*prelude, row["keep"]]).strip()
        result.append({**row, "keep": keep})
    return result
