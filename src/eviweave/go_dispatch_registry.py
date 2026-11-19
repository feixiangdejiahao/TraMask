"""Read unary dispatch entries from submitted Go source and an actual key-indexing assignment."""

import re
from collections import defaultdict
from functools import cache
from pathlib import PurePosixPath

from .anchors import _parser
from .source_parameter_relations import _go_type_base, _GoFile


def _field(node, name):
    return node.child_by_field_name(name)


def _elements(node):
    return [c for c in node.named_children if c.type != "comment"]


def _only(node):
    children = _elements(node)
    return children[0] if len(children) == 1 else None


def _text(node):
    return node.text.decode()


def _statements(block):
    return [
        s for n in _elements(block) if n.type == "statement_list" for s in _elements(n)
    ]


def _parameters(fn):
    return [
        name
        for param in _elements(_field(fn, "parameters"))
        for name in param.children_by_field_name("name") or [None]
    ]


def _uses(file, node, binding):
    return (
        node.type == "identifier"
        and file.key(node) == binding
        and not any(pos <= node.start_byte for pos, _, _ in file.definitions[binding])
    )


def _row_field(file, node, row):
    if node.type == "selector_expression" and _uses(file, _field(node, "operand"), row):
        return _text(_field(node, "field"))


def _immediate_nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "func_literal":
            continue
        yield node
        pending.extend(reversed(node.named_children))


def _writes(body):
    for node in _immediate_nodes(body):
        if (
            node.type != "assignment_statement"
            or _text(_field(node, "operator")) != "="
        ):
            continue
        left = _only(_field(node, "left"))
        right = _only(_field(node, "right"))
        if left is not None and left.type == "index_expression" and right is not None:
            yield _field(left, "index"), right, node


def _carries_ordinal(file, value, ordinal):
    if _uses(file, value, ordinal):
        return True
    if value.type == "identifier":
        definition = file.definition(value)
        if definition is None or definition[1] != 0:
            return False
        value = definition[0]
    if value.type == "unary_expression" and _text(_field(value, "operator")) == "&":
        value = _field(value, "operand")
    if value.type != "composite_literal":
        return False
    return any(
        pair.type == "keyed_element"
        and (v := _only(_field(pair, "value"))) is not None
        and _uses(file, v, ordinal)
        for pair in _elements(_field(value, "body"))
    )


def _unary_result(file, fn, package_len_function):
    parameters = _elements(_field(fn, "parameters"))
    if len(parameters) != 1 or len(parameters[0].children_by_field_name("name")) > 1:
        return None
    param = parameters[0]
    if param.type == "parameter_declaration":
        if re.sub(rb"\s+", b"", _field(param, "type").text) not in {
            b"any",
            b"interface{}",
        }:
            return None
        result = _field(fn, "result")
        return (
            _text(result)
            if result is not None and result.type == "type_identifier"
            else None
        )
    arg = _field(param, "name")
    if param.type != "variadic_parameter_declaration" or arg is None:
        return None
    if package_len_function:
        return None
    param_key = file.key(arg, declaration=True)
    body = _statements(_field(fn, "body"))
    if not body:
        return None

    def argument_count(node):
        return (
            node.type == "call_expression"
            and (fn_name := _field(node, "function")).type == "identifier"
            and fn_name.text == b"len"
            and file.unbound_function_name(fn_name)
            and (actual := _only(_field(node, "arguments"))) is not None
            and _uses(file, actual, param_key)
        )

    count_key = None
    if body[0].type == "short_var_declaration":
        name = _only(_field(body[0], "left"))
        value = _only(_field(body[0], "right"))
        if (
            name is None
            or name.type != "identifier"
            or value is None
            or not argument_count(value)
        ):
            return None
        count_key = file.key(name, declaration=True)
        body = body[1:]
    if not body or body[0].type != "if_statement" or len(body) < 2:
        return None
    rejects = _statements(_field(body[0], "consequence"))
    if len(rejects) != 1 or rejects[0].type != "return_statement":
        return None

    def compared(node, operator):
        if (
            node.type != "binary_expression"
            or _field(node, "operator").text != operator
        ):
            return None
        left, right = _field(node, "left"), _field(node, "right")
        if right.type != "int_literal":
            return None
        if argument_count(left) or (
            count_key
            and left.type == "identifier"
            and file.key(left) == count_key
            and file.definition(left) is not None
        ):
            return right.text
        return None

    condition = _field(body[0], "condition")
    if compared(condition, b"!=") == b"1":
        return ""
    if (
        condition.type != "unary_expression"
        or _field(condition, "operator").text != b"!"
    ):
        return None
    options, pending = [], [_field(condition, "operand")]
    while pending:
        node = pending.pop()
        if node.type == "parenthesized_expression":
            pending.append(_only(node))
        elif (
            node.type == "binary_expression" and _field(node, "operator").text == b"||"
        ):
            pending.extend((_field(node, "left"), _field(node, "right")))
        elif (arity := compared(node, b"==")) is not None:
            options.append(arity)
        else:
            return None
    return "" if b"1" in options else None


def registry(sources, submitted):
    """Recover an unambiguous local handler, a unary signature or guard, and a source-backed index."""
    folders = defaultdict(dict)
    tables = []

    @cache
    def tree(sid):
        return _parser(".go").parse(sources[sid]["text"].encode()).root_node

    @cache
    def file(sid):
        return _GoFile(sources[sid]["path"], sources[sid]["text"])

    @cache
    def package(sid):
        clause = next(
            (n for n in tree(sid).named_children if n.type == "package_clause"), None
        )
        return (
            _text(_only(clause))
            if clause is not None and _only(clause) is not None
            else None
        )

    for sid, source in sources.items():
        path = PurePosixPath(source["path"])
        if (
            path.suffix != ".go"
            or path.name.endswith("_test.go")
            or submitted.get(source["path"]) != source["sha256"]
        ):
            continue
        raw = source["text"]
        folders[path.parent][sid] = raw
        if not re.search(r'\w+\s*:\s*["`]\w+["`]', raw):
            continue
        for decl in tree(sid).named_children:
            if decl.type != "var_declaration" or decl.has_error:
                continue
            for spec in _elements(decl):
                if spec.type != "var_spec" or _field(spec, "value") is None:
                    continue
                lit = _only(_field(spec, "value"))
                if (
                    lit is None
                    or lit.type != "composite_literal"
                    or _field(lit, "type").type not in {"slice_type", "array_type"}
                ):
                    continue
                rows = []
                for item in _elements(_field(lit, "body")):
                    entry = _only(item) if item.type == "literal_element" else None
                    if entry is None or entry.type != "literal_value":
                        continue
                    fields = {
                        _text(_field(n, "key")): _only(_field(n, "value"))
                        for n in _elements(entry)
                        if n.type == "keyed_element"
                    }
                    names = {
                        k: _text(v)[1:-1]
                        for k, v in fields.items()
                        if v is not None
                        and v.type
                        in {"interpreted_string_literal", "raw_string_literal"}
                        and re.fullmatch(rb'["`]\w+["`]', v.text)
                    }
                    funcs = {
                        k: _text(v)
                        for k, v in fields.items()
                        if v is not None and v.type == "identifier"
                    }
                    if names and funcs:
                        rows.append((entry, names, funcs))
                if rows:
                    tables.append(
                        (
                            (path.parent, package(sid)),
                            sid,
                            _text(_field(spec, "name")),
                            rows,
                        )
                    )

    @cache
    def declaration(group, owner, name):
        folder, pkg = group
        found = []
        recv_pattern = r"\s*\([^()]*\)" if owner else ""
        pattern = re.compile(
            r"\bfunc" + recv_pattern + r"\s+" + re.escape(name) + r"\s*\("
        )
        for sid, raw in folders[folder].items():
            if not pattern.search(raw) or package(sid) != pkg:
                continue
            for fn in tree(sid).named_children:
                if (
                    fn.type not in {"function_declaration", "method_declaration"}
                    or _text(_field(fn, "name")) != name
                ):
                    continue
                recv = _field(fn, "receiver")
                actual = (
                    _text(_go_type_base(_field(_only(recv), "type"))) if recv else None
                )
                if (
                    actual == owner
                    and not fn.has_error
                    and _field(fn, "body") is not None
                ):
                    found.append((sid, fn))
        return found[0] if len(found) == 1 else None

    def indexed_keys(group, sid, table):
        current = file(sid)
        if current.bindings is None:
            return
        for clause in _immediate_nodes(current.root):
            if clause.type != "range_clause" or not any(
                c.type == ":=" for c in clause.children
            ):
                continue
            value = _field(clause, "right")
            if (
                value.type != "identifier"
                or _text(value) != table
                or current.key(value)[:-1] != current.bindings.file
            ):
                continue
            lhs = _elements(_field(clause, "left"))
            if len(lhs) != 2 or any(n.type != "identifier" for n in lhs):
                continue
            ordinal, row = (current.key(n, declaration=True) for n in lhs)
            loop = clause.parent
            body = _field(loop, "body")

            for key, stored, write in _writes(body):
                key_field = _row_field(current, key, row)
                value_field = _row_field(current, stored, row)
                if key_field and (
                    _uses(current, stored, row)
                    or _uses(current, stored, ordinal)
                    or value_field
                ):
                    yield key_field, value_field, loop, sid, write

            for call in _immediate_nodes(body):
                if call.type != "call_expression":
                    continue
                args = _elements(_field(call, "arguments"))
                positions = [
                    i for i, a in enumerate(args) if _uses(current, a, ordinal)
                ]
                keys = [
                    (i, key)
                    for i, a in enumerate(args)
                    if (key := _row_field(current, a, row))
                ]
                if len(positions) != 1 or len(keys) != 1:
                    continue
                target = _field(call, "function")
                if target.type == "identifier" and current.unbound_function_name(
                    target
                ):
                    owner, name = None, _text(target)
                elif target.type == "selector_expression":
                    value = _field(target, "operand")
                    if (
                        value.type != "identifier"
                        or (typ := current.types.get(current.key(value))) is None
                    ):
                        continue
                    typ = _go_type_base(typ)
                    if typ.type != "type_identifier":
                        continue
                    owner, name = _text(typ), _text(_field(target, "field"))
                else:
                    continue
                decl = declaration(group, owner, name)
                if decl is None:
                    continue
                source, fn = decl
                callee = file(source)
                if callee.bindings is None:
                    continue
                # Use this file's binding index and its own declaration nodes.
                fn = callee.root.descendant_for_byte_range(
                    fn.start_byte, fn.end_byte - 1
                )
                pars = _parameters(fn)
                k, key_field = keys[0]
                if (
                    len(pars) != len(args)
                    or pars[k] is None
                    or pars[positions[0]] is None
                ):
                    continue
                formal = callee.key(pars[k], declaration=True)
                index = callee.key(pars[positions[0]], declaration=True)
                for subscript, stored, write in _writes(_field(fn, "body")):
                    if _uses(callee, subscript, formal) and _carries_ordinal(
                        callee, stored, index
                    ):
                        yield key_field, None, loop, source, write

    result = defaultdict(list)
    for group, sid, table, rows in tables:
        indices = defaultdict(list)
        for other, raw in folders[group[0]].items():
            if (
                not re.search(r"\brange\s+" + re.escape(table) + r"\b", raw)
                or package(other) != group[1]
            ):
                continue
            for key, value_field, loop, write_source, write in indexed_keys(
                group, other, table
            ):
                indices[key].append(
                    (
                        value_field,
                        {
                            "source": other,
                            "path": sources[other]["path"],
                            "loop": _text(loop),
                            "assignment_source": write_source,
                            "assignment_range": [write.start_byte, write.end_byte],
                            "assignment": _text(write),
                        },
                    )
                )
        for entry, names, handlers in rows:
            named = names.keys() & indices.keys()
            if len(named) != 1:
                continue
            key = next(iter(named))
            defined = {
                k: (h, d)
                for k, h in handlers.items()
                if (d := declaration(group, None, h))
            }
            roles = {k for k, _ in indices[key] if k is not None}
            eligible = roles & defined.keys() if roles else defined.keys()
            if len(eligible) != 1:
                continue
            handler_field = next(iter(eligible))
            handler, (decl_sid, fn) = defined[handler_field]
            callee = file(decl_sid)
            if callee.bindings is None:
                continue
            fn = callee.root.descendant_for_byte_range(fn.start_byte, fn.end_byte - 1)
            sig = _unary_result(callee, fn, declaration(group, None, "len"))
            if sig is None:
                continue
            result[names[key]].append(
                {
                    "table": table,
                    "index_uses": [
                        ev for role, ev in indices[key] if role in (None, handler_field)
                    ],
                    "source": sid,
                    "path": sources[sid]["path"],
                    "registered": _text(entry),
                    "handler": handler,
                    "range": [entry.start_byte, entry.end_byte],
                    "result": sig,
                    "key_field": key,
                    "handler_field": handler_field,
                    "handler_check": {
                        "source": decl_sid,
                        "range": [fn.start_byte, fn.end_byte],
                    },
                }
            )
    return {name: rows[0] for name, rows in result.items() if len(rows) == 1}
