import re

from . import language as old

NAME = r"[A-Za-z_]\w*"
NESTED = re.compile(
    r"\s*try\s*\{\s*(?P<inner>try\s*\{\s*(?P<site>(?P<key>"
    + NAME
    + r")\s*\(\s*\))\s*\}"
    r"\s*catch(?:\s+"
    + NAME
    + r")?\s*\{\s*(?P<interceptor>"
    + NAME
    + r"(?:\s*\(\s*\))?)\s*\})\s*\}"
    r"\s*catch\s+(?P<var>"
    + NAME
    + r")\s*\{\s*(?P<observer>"
    + NAME
    + r")\s*\(\s*(?P=var)\s*\)\s*\}\s*"
)


def above(node, kind):
    while node and node.type != kind:
        node = node.parent
    return node


def note(node):
    return {"range": old.loc(node), "text": old.text(node)}


def guest_edit(payload, key):
    matched = NESTED.fullmatch(payload)
    if not matched or matched["key"] != key:
        return None
    # Character-to-byte offset map matters if the language syntax is extended.
    a, b = matched.span("inner")
    return {
        "replacement": matched["site"],
        "removed": matched["inner"],
        "interceptor": matched["interceptor"],
        "observer": matched["observer"],
        "variable": matched["var"],
        "range_in_decoded_input": [
            len(payload[:a].encode()),
            len(payload[:b].encode()),
        ],
        "edited_guest": payload[:a] + matched["site"] + payload[b:],
    }


def active_callback(root, host, record):
    registration = root.descendant_for_byte_range(*record["registration"])
    scope = above(registration, "function_declaration")
    if scope != above(host, "function_declaration"):
        return False
    for node in old.walk(old.fields(scope, "body")):
        if not registration.end_byte <= node.start_byte < host.start_byte:
            continue
        if node.type in {"assignment_statement", "short_var_declaration"}:
            for lhs in old.fields(node, "left").named_children:
                if old.text(lhs) == record["env"]:
                    return False
                if (
                    lhs.type == "index_expression"
                    and old.text(old.fields(lhs, "operand")) == record["env"]
                ):
                    index = old.fields(lhs, "index")
                    if (
                        index.type != "interpreted_string_literal"
                        or old.text(index)[1:-1] == record["key"]
                    ):
                        return False
        if (
            node.type == "call_expression"
            and old.text(old.fields(node, "function")) == "delete"
        ):
            args = old.fields(node, "arguments").named_children
            if args and old.text(args[0]) == record["env"]:
                return False
    return True


def lookup_env(flow, host, position, env_index, obs):
    seen = set()
    call = host
    trace = []
    ranges = {tuple(x["range"]) for x in obs}
    while True:
        fun = old.fields(call, "function")
        if (
            fun.type != "identifier"
            or old.text(fun) in seen
            or old.text(fun) not in flow.helpers
        ):
            return None
        seen.add(old.text(fun))
        decl = flow.helpers[old.text(fun)]
        params = old.fields(decl, "parameters").named_children
        code, env = [
            old.text(old.fields(params[i], "name")) for i in (position, env_index)
        ]
        trace.append(
            {"call": note(call), "code_formal": code, "environment_formal": env}
        )
        transition = None
        for inner in old.walk(old.fields(decl, "body")):
            if inner.type != "call_expression" or tuple(old.loc(inner)) not in ranges:
                continue
            module, name = flow._imported(inner)
            args = [old.text(x) for x in old.fields(inner, "arguments").named_children]
            if (
                module == flow.module
                and name in flow.direct
                and args[:2] == [code, env]
            ):
                return {"kind": "direct_eval", "path": trace, "eval": note(inner)}
            if module == flow.module and name in flow.continuations and args[0] == code:
                for rt in flow.direct_environment(inner, 0, env):
                    if tuple(rt["range"]) in ranges:
                        both = any(
                            flow._imported(arg)
                            in {(module, n) for n in flow.environment_options[name]}
                            and [
                                old.text(a)
                                for a in old.fields(arg, "arguments").named_children
                            ]
                            == [env]
                            for arg in old.fields(inner, "arguments").named_children
                            if arg.type == "call_expression"
                        )
                        return {
                            "kind": "compile_env_and_run" if both else "run_env",
                            "path": trace,
                            "compile": note(inner),
                            "run": rt,
                        }
            if (
                old.fields(inner, "function").type == "identifier"
                and args.count(code) == 1
                and args.count(env) == 1
            ):
                transition = inner, args.index(code), args.index(env)
        if transition is None:
            return None
        call, position, env_index = transition


def error_row(formal, root, flow):
    """Resolve a table's message column to the source-linked compile error observation."""
    site = root.descendant_for_byte_range(*formal["call_range"])
    holder = site.parent.parent
    if holder.type != "short_var_declaration" or site.parent.named_children != [site]:
        return None
    names = old.fields(holder, "left").named_children
    if len(names) != 2 or old.text(names[1]) == "_":
        return None
    err = old.text(names[1])
    decl = root.descendant_for_byte_range(*formal["table_range"])
    struct = next(n for n in old.walk(decl) if n.type == "struct_type")
    columns = [
        old.text(old.fields(n, "name"))
        for n in old.walk(struct)
        if n.type == "field_declaration"
    ]
    literal = root.descendant_for_byte_range(*formal["range"])
    row = above(literal, "literal_value")
    for statement in holder.parent.named_children:
        if statement.start_byte < holder.end_byte:
            continue
        # A checked non-nil compile result owns this arm. A later runtime
        # assignment in the else arm does not supply the compile error.
        if (
            statement.type != "if_statement"
            or old.text(old.fields(statement, "condition")) != err + " != nil"
        ):
            break
        for node in old.walk(old.fields(statement, "consequence")):
            if node.type != "call_expression":
                continue
            module, op = flow._imported(node)
            args = old.fields(node, "arguments").named_children
            if (
                not module
                or module.split("/")[-1] not in {"require", "assert"}
                or op != "Contains"
                or len(args) != 3
            ):
                continue
            value, test = args[1:3]
            if (
                old.text(value) != err + ".Error()"
                or test.type != "selector_expression"
                or old.text(old.fields(test, "operand")) != formal["row"]
            ):
                continue
            field = old.text(old.fields(test, "field"))
            if field not in columns or field == formal["field"]:
                continue
            actual = row.named_children[columns.index(field)].named_children[0]
            if (
                actual.type not in {"interpreted_string_literal", "raw_string_literal"}
                or len(old.text(actual)) <= 2
            ):
                continue
            return {
                "input": formal["payload"],
                "input_range": formal["range"],
                "source": formal["source"],
                "message": note(actual),
                "input_field": formal["field"],
                "message_field": field,
                "compile": note(site),
                "observation": note(node),
            }
    return None
