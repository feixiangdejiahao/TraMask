"""Join named result observations to guarded dependencies in another input at the same Go port."""

import re
from collections import defaultdict
from functools import lru_cache
from pathlib import PurePosixPath

from .anchors import _parser
from .go_fixture_bindings import _nodes
from .program_bindings import GoBindings
from .program_relations import embedded_syntax

DECL = re.compile(
    rb"[ \t]*(?:(?:func|function|def)\s+)?([a-zA-Z_]\w*)\s*(?:\([^{}\n]*\)\s*)?(?:if\s*)?"
)
WORD = re.compile(r"\b[A-Za-z_]\w*\b")


@lru_cache(maxsize=1024)
def definitions(text):
    """Braced declarations, local negated references, and standalone boolean outcomes."""
    raw = text.encode()
    syn = embedded_syntax(text)
    if syn["issues"]:
        return {}, [], syn["issues"]
    tokens = syn["tokens"]
    named = defaultdict(list)
    depth = 0
    for i, (word, _, start, _) in enumerate(tokens):
        outer = depth == 0
        depth += (word == "{") - (word == "}")
        if word != "{" or not outer:
            continue
        head = raw[raw.rfind(b"\n", 0, start) + 1 : start]
        match = DECL.fullmatch(head)
        if not match:
            continue
        name = match[1].decode()
        if name in {"if", "for", "else", "while", "switch", "return"}:
            continue
        j = syn["matching"][i]
        body = tokens[i + 1 : j]
        groups = defaultdict(list)
        inner_depth = 0
        for w, _, begin, _ in body:
            if inner_depth == 0:
                groups[raw.count(b"\n", 0, begin)].append(w)
            inner_depth += (w == "{") - (w == "}")
        conditions = set()
        references = set()
        for line in groups.values():
            for statement in " ".join(line).split(";"):
                words = statement.split()
                if words in (
                    ["false"],
                    ["return", "false"],
                    ["true"],
                    ["return", "true"],
                ):
                    conditions.add(words[-1])
                if (
                    len(words) in {2, 4}
                    and words[0] in {"not", "!"}
                    and WORD.fullmatch(words[1])
                    and (len(words) == 2 or words[2:] == ["(", ")"])
                ):
                    references.add(words[1])
        named[name].append((conditions, references))
    edges = [
        (name, child)
        for name, variants in named.items()
        for _, refs in variants
        for child in sorted(refs)
        if child in named
        and len(named[child]) == 1
        and "false" in named[child][0][0]
        and child != name
    ]
    return named, edges, []


def _t(node):
    return node.text.decode()


def _f(node, field):
    return node.child_by_field_name(field)


def _lhs(call):
    expr = call.parent
    if expr.type != "expression_list" or expr.parent.type not in {
        "short_var_declaration",
        "assignment_statement",
    }:
        return []
    return [
        _t(n) for n in _f(expr.parent, "left").named_children if n.type == "identifier"
    ]


def _literal(n):
    return (
        _t(n)[1:-1]
        if n.type in {"raw_string_literal", "interpreted_string_literal"}
        else None
    )


def _method(call):
    fn = _f(call, "function")
    if fn.type == "selector_expression" and _f(fn, "operand").type == "identifier":
        return _t(_f(fn, "operand")), _t(_f(fn, "field"))
    return None


def _symbol(call, imports):
    fn = _f(call, "function")
    if fn.type == "identifier":
        return None, _t(fn)
    member = _method(call)
    return (imports[member[0]], member[1]) if member and member[0] in imports else None


def _host(text, title, issue_fields, donor):
    root = _parser(".go").parse(text.encode()).root_node
    if root.has_error:
        return [], "unparsed_go_input_test"
    fun = next(
        (
            n
            for n in root.named_children
            if n.type == "function_declaration" and _t(_f(n, "name")) == title
        ),
        None,
    )
    if fun is None:
        return [], None
    imports = {}
    for spec in (n for n in _nodes(root) if n.type == "import_spec"):
        path = _literal(_f(spec, "path"))
        alias = _f(spec, "name")
        imports[_t(alias) if alias else path.split("/")[-1]] = path
    body = list(_nodes(_f(fun, "body")))
    calls = [n for n in body if n.type == "call_expression"]
    assignments = [
        n for n in body if n.type in {"short_var_declaration", "assignment_statement"}
    ]
    bindings = GoBindings(text.encode(), root)
    literals = defaultdict(list)
    problems = []
    for n in assignments:
        lhs, rhs = _f(n, "left").named_children, _f(n, "right").named_children
        for left in lhs:
            if left.type != "identifier":
                continue
            key = bindings.key(
                _t(left), left, declaration=n.type == "short_var_declaration"
            )
            literal = (
                _literal(rhs[0])
                if len(rhs) == len(lhs) == 1 and rhs[0].type == "raw_string_literal"
                else None
            )
            literals[key].append((n.end_byte, literal))
    found = []
    for option in calls:
        opt = _symbol(option, imports)
        if not opt:
            continue
        wrapper = option.parent.parent
        if wrapper.type != "call_expression" or not (
            factory := _symbol(wrapper, imports)
        ):
            continue
        rootvars = _lhs(wrapper)
        if len(rootvars) != 1:
            continue
        assignment = wrapper.parent.parent
        receiver_name = rootvars[0]
        receiver_binding = bindings.key(receiver_name, _f(assignment, "left"),
                                        declaration=assignment.type == "short_var_declaration")
        for slot, arg in enumerate(_f(option, "arguments").named_children):
            literal = _literal(arg) if arg.type == "raw_string_literal" else None
            if arg.type == "identifier":
                bindings_at_use = [
                    v
                    for pos, v in literals[bindings.key(_t(arg), arg)]
                    if pos < arg.start_byte
                ]
                literal = bindings_at_use[-1] if bindings_at_use else None
            if not literal or "{" not in literal or "\n" not in literal:
                continue
            defs, edges, errors = definitions(literal)
            problems.extend(errors)
            if len(defs) < 2 or (donor and not edges):
                continue
            for use in calls:
                method = _method(use)
                if (
                    use.start_byte <= wrapper.end_byte
                    or not method
                    or method[0] != receiver_name
                    or bindings.key(receiver_name, _f(_f(use, "function"), "operand")) != receiver_binding
                ):
                    continue
                bound = set(_lhs(use)) - {"_"}
                if not bound:
                    continue
                tests = [
                    _f(n, "condition")
                    for n in body
                    if n.type == "if_statement" and n.start_byte > use.end_byte
                ]
                result_assignment = use.parent.parent
                names = {
                    bindings.key(_t(n), n, declaration=result_assignment.type == "short_var_declaration")
                    for n in _f(result_assignment, "left").named_children
                    if n.type == "identifier" and _t(n) in bound
                }
                port = (opt, slot, factory, method[1])
                evidence = {
                    "input_option": _t(_f(option, "function")),
                    "evaluation": _t(use),
                    "definitions": sorted(defs),
                }
                if donor:
                    if any(bindings.key(_t(n), n) in names for cond in tests for n in _nodes(cond)
                           if n.type == "identifier" and _t(n) in bound):
                        found.append((port, {**evidence, "edges": edges}))
                    continue
                projections = {}
                observations = defaultdict(lambda: defaultdict(set))
                for node in sorted([*assignments, *tests], key=lambda n: n.start_byte):
                    if node.start_byte <= use.end_byte:
                        continue
                    if node.type in {"short_var_declaration", "assignment_statement"}:
                        lhs, rhs = (
                            _f(node, "left").named_children,
                            _f(node, "right").named_children,
                        )
                        if (
                            len(lhs) != len(rhs)
                            or len(lhs) != 1
                            or lhs[0].type != "identifier"
                        ):
                            continue
                        target = bindings.key(
                            _t(lhs[0]),
                            lhs[0],
                            declaration=node.type == "short_var_declaration",
                        )
                        val = rhs[0]
                        names.discard(target)
                        projections.pop(target, None)
                        if val.type == "call_expression" and (m := _method(val)):
                            receiver = _f(_f(val, "function"), "operand")
                            actual = _f(val, "arguments").named_children
                            if (
                                bindings.key(m[0], receiver) in names
                                and len(actual) == 1
                                and (label := _literal(actual[0]))
                            ):
                                leaf = label.rsplit(".", 1)[-1]
                                if leaf in defs:
                                    projections[target] = (m, leaf)
                        else:
                            while val.type in {
                                "selector_expression",
                                "index_expression",
                            }:
                                val = _f(val, "operand")
                            if (
                                val.type == "identifier"
                                and bindings.key(_t(val), val) in names
                            ):
                                names.add(target)
                        continue
                    for selector in _nodes(node):
                        if selector.type != "selector_expression":
                            continue
                        owner = _f(selector, "operand")
                        field = _t(_f(selector, "field"))
                        if owner.type != "identifier" or field not in issue_fields:
                            continue
                        key = bindings.key(_t(owner), owner)
                        if key in projections:
                            reader, label = projections[key]
                            observations[reader][label].add(field)
                for reader, labels in observations.items():
                    observed = {field for fields in labels.values() for field in fields}
                    common = {
                        field: sorted(
                            label for label, fields in labels.items() if field in fields
                        )
                        for field in observed
                    }
                    shared = {
                        field: names
                        for field, names in sorted(common.items())
                        if len(names) > 1
                    }
                    if shared:
                        found.append(
                            (
                                port,
                                {
                                    **evidence,
                                    "reader": reader,
                                    "label_fields": shared,
                                    "fields": len(shared),
                                },
                            )
                        )
    return found, problems or None


def _size(p):
    return len(p["text"].encode()) + sum(
        sum(hi - lo + 1 for lo, hi in part["ranges"]) - 1 for part in p["parts"]
    )


def host_candidates(agents, issue):
    """Two distinct named definitions must reach the same requested result field in A."""
    rows = []
    issues = []
    fields = set(WORD.findall(issue))
    for p in agents:
        if (
            p["path"].endswith(".go")
            and p["kind"] == "formal_test"
            and "`" in p["text"]
        ):
            hits, reason = _host(p["text"], p["name"], fields, False)
            if reason:
                issues.append((p["id"], reason))
            rows.extend((p, port, e) for port, e in hits)
    return rows, issues


def _resolve(port, path, modules):
    op, slot, wrapper, use = port
    folder = PurePosixPath(path).parent

    def identity(symbol):
        pkg, name = symbol
        if pkg is not None:
            return pkg, name
        for parent in (folder, *folder.parents):
            if parent in modules:
                rel = folder.relative_to(parent)
                return str(PurePosixPath(modules[parent]) / rel), name
        return None

    op = identity(op)
    wrapper = identity(wrapper)
    return (op, slot, wrapper, use) if op and wrapper else None


def input_dependencies(anchors, repository, modules):
    """Resolve the consumer port with Go imports and the closest submitted go.mod."""
    hosts = defaultdict(list)
    for p, port, h in anchors:
        key = _resolve(port, p["path"], modules)
        if key:
            hosts[key].append((p, h))
    options = {port[0][1] for port in hosts}
    pairs = []
    issues = []
    for b in repository:
        text = b["text"]
        if (
            not b["path"].endswith(".go")
            or b["kind"] not in {"formal_test", "repository_test"}
            or "`" not in text
            or "false" not in text
            or not any(op in text for op in options)
        ):
            continue
        offers, reason = _host(text, b["name"], set(), True)
        if reason:
            issues.append((b["id"], reason))
        for port, ev in offers:
            key = _resolve(port, b["path"], modules)
            for a, ae in hosts.get(key, []):
                if a["id"] != b["id"]:
                    pairs.append(
                        (
                            -ae["fields"],
                            _size(a) + _size(b),
                            a["id"],
                            b["id"],
                            key,
                            ae,
                            ev,
                        )
                    )
    if not pairs:
        return [], issues
    _, _, a, b, key, ae, be = min(pairs, key=lambda p: p[:4])
    return [
        {
            "kind": "guarded_input_dependency",
            "A": a,
            "B": b,
            "port": key,
            "left": ae,
            "right": be,
            "pairs": len({(p[2], p[3]) for p in pairs}),
        }
    ], issues
