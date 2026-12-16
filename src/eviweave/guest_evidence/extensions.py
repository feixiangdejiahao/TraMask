import re

from ..program_bindings import GoBindings


def handler_bindings(tokens, issue):
    # The public specification declares both the name slot and, if supported,
    # the spelling of the optional literal filter after that slot.
    markers = set(re.findall(r"\b(\w+)\s+<name>", issue))
    filters = set(re.findall(r'<name>\s+(\w+)\s+["\']', issue))
    end = len(tokens)
    for i, keyword in enumerate(tokens):
        if keyword not in markers or i + 2 >= end:
            continue
        j = i + 1
        paren = tokens[j] == "("
        if paren:
            j += 1
        if j >= end or not re.fullmatch(r"[A-Za-z_]\w*", tokens[j]):
            continue
        name = tokens[j]
        j += 1
        if paren:
            if j >= end or tokens[j] != ")":
                continue
            j += 1
        filtered = j < end and tokens[j] in filters
        if filtered:
            if j + 1 >= end or not tokens[j + 1].startswith(('"', "'")):
                continue
            j += 2
        if not (paren or filtered) or j >= end or tokens[j] != "{":
            continue
        begin = j + 1
        level = 1
        j += 1
        while j < end and level:
            level += (tokens[j] == "{") - (tokens[j] == "}")
            j += 1
        if level:
            continue
        # At the immediate handler scope, a member name or literal key is a
        # spelling match without a reference to the caught object. Likewise
        # a nested scope can introduce a different binding with this name.
        depth = 0
        for k in range(begin, j - 1):
            token = tokens[k]
            if token == "{":
                depth += 1
            elif token == "}":
                depth -= 1
            elif (
                not depth
                and token == name
                and tokens[k - 1] not in markers | {"."}
                and tokens[k + 1] != ":"
                and not (k >= 2 and tokens[k - 1] == "(" and tokens[k - 2] in markers)
            ):
                yield keyword, name
                break


def direct_ranges(program, source, ports, decls, old):
    if "range" not in program["text"] or "[]string" not in program["text"]:
        return []
    raw = source["text"].encode()
    root = old._parser(".go").parse(raw).root_node
    a, b = program["body_range"]
    unit = root.descendant_for_byte_range(a, b)
    if (unit.start_byte, unit.end_byte) != (a, b) or unit.has_error:
        return []
    bindings = GoBindings(raw, root)
    imports = {}
    for d in root.named_children:
        if d.type != "import_declaration":
            continue
        for n in old.walk(d):
            if n.type != "import_spec":
                continue
            pkg = old.text(old.fields(n, "path")).strip('"')
            alias = old.fields(n, "name")
            imports[old.text(alias) if alias else pkg.split("/")[-1]] = pkg
    rows = []
    for clause in old.walk(unit):
        if clause.type != "range_clause":
            continue
        left, right = old.fields(clause, "left"), old.fields(clause, "right")
        if (
            not left
            or len(left.named_children) != 2
            or not right
            or right.type != "composite_literal"
        ):
            continue
        if old.text(old.fields(right, "type")) != "[]string":
            continue
        value = old.text(left.named_children[1])
        loop = old.fields(clause.parent, "body")
        # A named local declaration/assignment of this simple variable changes
        # its meaning. Defer the whole loop when that situation is present.
        reassigned = False
        for node in old.walk(loop):
            if node.type not in {
                "short_var_declaration",
                "assignment_statement",
                "var_spec",
                "parameter_declaration",
                "range_clause",
            }:
                continue
            lhs = old.fields(node, "left") or old.fields(node, "name")
            if lhs and any(old.text(c) == value for c in old.walk(lhs)):
                reassigned = True
        if reassigned:
            continue
        vals = old.fields(right, "body")
        for call in old.walk(loop):
            if call.type != "call_expression":
                continue
            fun = old.fields(call, "function")
            if not fun or fun.type != "selector_expression":
                continue
            name = old.text(old.fields(fun, "field"))
            receiver = old.fields(fun, "operand")
            alias = old.text(receiver)
            if alias not in imports or bindings.key(alias, receiver)[:-1] != bindings.file:
                continue
            for pid in decls.get(name, []):
                logical = ports[pid]["logical"]
                pos = logical["formal_position"]
                args = old.fields(call, "arguments").named_children
                if imports.get(alias) != logical["module_package"] or len(args) <= pos:
                    continue
                if args[pos].type != "identifier" or old.text(args[pos]) != value:
                    continue
                for elt in vals.named_children:
                    if elt.type != "literal_element" or len(elt.named_children) != 1:
                        continue
                    literal = elt.named_children[0]
                    if literal.type not in {
                        "raw_string_literal",
                        "interpreted_string_literal",
                    }:
                        continue
                    rows.append(
                        {
                            "program": program["id"],
                            "source": program["source"],
                            "port": pid,
                            "kind": "range_string_element",
                            "range": old.loc(literal),
                            "host_literal": old.text(literal),
                            "range_clause": old.loc(clause),
                            "value": value,
                            "call": old.text(call),
                            "call_range": old.loc(call),
                        }
                    )
    return rows
