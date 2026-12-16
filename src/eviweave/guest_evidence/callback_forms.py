import re

from . import language as prior
from .language import fields, loc, text, walk


def single(node):
    if node and len(node.named_children) == 1:
        return node.named_children[0]


def string_key(node):
    if (
        node
        and node.type == "interpreted_string_literal"
        and re.fullmatch(r'"[A-Za-z_]\w*"', text(node))
    ):
        return text(node)[1:-1]


def registrations(unit):
    rows = []
    for node in walk(unit):
        if node.type not in {"short_var_declaration", "assignment_statement"}:
            continue
        # Resolve changes in source order in one statement list only.
        if node.parent.parent != fields(unit, "body"):
            continue
        lhs = single(fields(node, "left"))
        rhs = single(fields(node, "right"))
        if lhs is None or rhs is None:
            continue
        entries = []
        if (
            lhs.type == "identifier"
            and rhs.type == "composite_literal"
            and text(fields(rhs, "type"))
            in {"map[string]any", "map[string]interface{}"}
        ):
            for element in fields(rhs, "body").named_children:
                if element.type == "keyed_element":
                    entries.append(
                        (
                            text(lhs),
                            string_key(single(fields(element, "key"))),
                            single(fields(element, "value")),
                        )
                    )
        elif lhs.type == "index_expression":
            entries.append(
                (text(fields(lhs, "operand")), string_key(fields(lhs, "index")), rhs)
            )
        for env, key, func in entries:
            if not key or func is None or func.type != "func_literal":
                continue
            for call in walk(fields(func, "body")):
                if (
                    call.type != "call_expression"
                    or text(fields(call, "function")) != "panic"
                ):
                    continue
                arg = single(fields(call, "arguments"))
                if arg is None or arg.type not in {
                    "raw_string_literal",
                    "interpreted_string_literal",
                }:
                    continue
                rows.append(
                    {
                        "env": env,
                        "key": key,
                        "registration": loc(node),
                        "panic": loc(call),
                        "panic_source": text(call),
                        "value_kind": "Go string literal",
                    }
                )
    return rows


def guest_calls(payload):
    tokens = prior.scan(payload)
    return {
        tokens[i]
        for i in range(len(tokens) - 2)
        if (not i or tokens[i - 1] != ".")
        and re.fullmatch(r"[A-Za-z_]\w*", tokens[i])
        and tokens[i + 1 : i + 3] == ["(", ")"]
    }


def join(rows, envs, payload, until):
    active = {}
    for row in rows:
        if row["registration"][1] <= until:
            active[row["env"], row["key"]] = row
    return [
        row
        for (env, key), row in active.items()
        if env in envs and key in guest_calls(payload)
    ]
