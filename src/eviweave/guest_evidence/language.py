import re

from ..anchors import _parser
from ..program_bindings import GoBindings
from . import extensions


def walk(n):
    yield n
    for c in n.named_children:
        yield from walk(c)


def text(n):
    return n.text.decode()


def fields(n, k):
    return n.child_by_field_name(k)


def loc(n):
    return [n.start_byte, n.end_byte]


TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`|[A-Za-z_]\w*|\d+(?:\.\d+)?|:=|[^\s]'
)


def scan(payload):
    return [
        v.group()
        for v in TOKEN.finditer(payload)
        if not v.group().startswith(("//", "/*"))
    ]


def payload_evidence(payload, issue, regs):
    toks = scan(payload)
    producers = []
    consumers = []
    public_names = set(re.findall(r"\b(\w+)\s*\(", issue))
    markers = set(re.findall(r"\b(\w+)\s+<name>", issue))
    for i, t in enumerate(toks[:-2]):
        if (
            t in markers
            and re.fullmatch(r"[A-Za-z_]\w*", toks[i + 1])
            and toks[i + 2] == "{"
        ):
            depth = 1
            tail = []
            for c in toks[i + 3 :]:
                depth += (c == "{") - (c == "}")
                if not depth:
                    break
                tail.append(c)
            if toks[i + 1] in tail:
                producers.append((t, toks[i + 1]))
        if t == ":=" and t in issue and i and toks[i - 1] in ("]", "}"):
            close = toks[i - 1]
            left = "[" if close == "]" else "{"
            depth = 1
            j = i - 2
            while j >= 0 and depth:
                depth += (toks[j] == close) - (toks[j] == left)
                j -= 1
            # Select only simple leaf bindings, not source key names or expressions
            # used to compute a default. Require a use after the RHS constructor.
            if i + 1 >= len(toks) or toks[i + 1] not in ("{", "["):
                continue
            level = 1
            end_rhs = i + 2
            while end_rhs < len(toks) and level:
                level += (toks[end_rhs] in ("{", "[")) - (toks[end_rhs] in ("}", "]"))
                end_rhs += 1
            leaves = [
                toks[k]
                for k in range(j + 2, i - 1)
                if re.fullmatch(r"[A-Za-z_]\w*", toks[k])
                and toks[k - 1] in {"[", "{", ":", ","}
                and toks[k + 1] in {"]", "}", ",", "="}
                and toks[k] in toks[end_rhs:]
            ]
            if leaves:
                producers.append((t, leaves[0]))
        # Only a complete direct one-argument call with a literal or variable.
        if (
            t in regs
            and (not i or toks[i - 1] != ".")
            and i + 3 < len(toks)
            and toks[i + 1] == "("
            and toks[i + 3] == ")"
            and re.fullmatch(
                r'[A-Za-z_]\w*|\d+(?:\.\d+)?|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                toks[i + 2],
            )
        ):
            consumers.append((t, toks[i + 2]))
    producers.extend(extensions.handler_bindings(toks, issue))
    return (
        producers,
        consumers,
        len(
            {
                t
                for i, t in enumerate(toks[:-1])
                if t in public_names and toks[i + 1] == "("
            }
        ),
    )


def table_payloads(program, source, ports, callable_ports):
    """Strict Go adapter for a local []struct table directly ranged by its owner."""
    if "range " not in program["text"] or not any(
        name + "(" in program["text"] for name in callable_ports
    ):
        return []
    raw = source["text"].encode()
    root = _parser(".go").parse(raw).root_node
    start, end = program["body_range"]
    scope = root.descendant_for_byte_range(start, end)
    if scope.start_byte != start or scope.end_byte != end or scope.has_error:
        return []
    bindings = GoBindings(raw, root)
    imports = {}
    for s in root.named_children:
        if s.type == "import_declaration":
            for n in walk(s):
                if n.type == "import_spec":
                    path = text(fields(n, "path")).strip('"')
                    alias = fields(n, "name")
                    imports[text(alias) if alias else path.split("/")[-1]] = path
    nodes = list(walk(scope))
    out = []
    tables = {}
    for n in nodes:
        if n.type not in {"short_var_declaration", "var_spec"}:
            continue
        lhs = fields(n, "left") or fields(n, "name")
        rhs = fields(n, "right") or fields(n, "value")
        if not lhs or not rhs or len(rhs.named_children) != 1:
            continue
        val = rhs.named_children[0]
        if val.type != "composite_literal":
            continue
        typ = fields(val, "type")
        st = fields(typ, "element") if typ else None
        if not st or st.type != "struct_type":
            continue
        decls = [x for x in walk(st) if x.type == "field_declaration"]
        cols = [text(fields(x, "name")) if fields(x, "name") else "" for x in decls]
        if not cols:
            continue
        tables[text(lhs)] = (cols, fields(val, "body"), n)
    for n in nodes:
        if n.type != "range_clause":
            continue
        left, right = fields(n, "left"), fields(n, "right")
        if (
            not left
            or not right
            or len(left.named_children) != 2
            or text(right) not in tables
        ):
            continue
        rowvar = text(left.named_children[-1])
        cols, body, tdef = tables[text(right)]
        loop = n.parent
        for call in walk(loop):
            if call.type != "call_expression":
                continue
            fun = fields(call, "function")
            if not fun or fun.type != "selector_expression":
                continue
            receiver = fields(fun, "operand")
            alias = text(receiver)
            if alias not in imports or bindings.key(alias, receiver)[:-1] != bindings.file:
                continue
            module = imports[alias]
            name = text(fields(fun, "field"))
            for pid in callable_ports.get(name, []):
                logical = ports[pid]["logical"]
                pos = logical["formal_position"]
                if module != logical["module_package"]:
                    continue
                args = fields(call, "arguments").named_children
                if (
                    len(args) <= pos
                    or args[pos].type != "selector_expression"
                    or text(fields(args[pos], "operand")) != rowvar
                ):
                    continue
                field = text(fields(args[pos], "field"))
                if field not in cols:
                    continue
                index = cols.index(field)
                for elt in body.named_children:
                    if elt.type != "literal_element" or not elt.named_children:
                        continue
                    row = elt.named_children[0]
                    if row.type != "literal_value" or len(row.named_children) != len(
                        cols
                    ):
                        continue
                    col = row.named_children[index]
                    if col.type != "literal_element" or not col.named_children:
                        continue
                    v = col.named_children[0]
                    if v.type != "raw_string_literal":
                        continue
                    val = text(v)[1:-1]
                    out.append(
                        {
                            "port": pid,
                            "program": program["id"],
                            "payload": val,
                            "source": program["source"],
                            "range": loc(v),
                            "kind": "range_table_field",
                            "table": text(right),
                            "row": rowvar,
                            "field": field,
                            "column": index,
                            "table_range": loc(tdef),
                            "range_clause": loc(n),
                            "call": text(call),
                            "call_range": loc(call),
                        }
                    )
    return out
