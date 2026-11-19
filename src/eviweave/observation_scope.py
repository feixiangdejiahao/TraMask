"""Compare scopes of observations made on results of the same test operation."""

import ast
import hashlib
from collections import defaultdict
from itertools import combinations

from .anchors import _parser
from .go_dispatch_registry import _immediate_nodes, _only, _parameters
from .regions import _decode_literal
from .source_parameter_relations import _GoFile, _nodes


def _name(node):
    return node.text.decode() if node is not None else ""


def _field(node, key):
    return node.child_by_field_name(key)


def _args(call):
    args = _field(call, "arguments")
    return args.named_children if args is not None else ()


def _method(call, lang):
    if call is None or call.type != "call_expression":
        return "", ""
    f = _field(call, "function")
    if lang == "go" and f.type == "selector_expression":
        return _name(_field(f, "operand")), _name(_field(f, "field"))
    if lang == "ts" and f.type == "member_expression":
        return _name(_field(f, "object")), _name(_field(f, "property"))
    return "", ""


def _path(expr):
    if expr.type == "identifier":
        return (_name(expr),)
    if expr.type == "member_expression":
        root = _path(_field(expr, "object"))
        if root:
            return (*root, _name(_field(expr, "property")))
    return ()


def _one_definition(nodes, decl_type, name_field, value_field):
    definitions = defaultdict(list)
    for decl in nodes:
        if decl.type == decl_type and (val := _field(decl, value_field)) is not None:
            definitions[_name(_field(decl, name_field))].append(val)
    return {k: v[0] for k, v in definitions.items() if len(v) == 1}


def _service_imports(tree):
    imports = {}
    for stmt in tree.named_children:
        if stmt.type != "import_statement":
            continue
        source = _field(stmt, "source")
        if source is None:
            continue
        module = _name(source)[1:-1]
        for item in stmt.named_children:
            if item.type != "import_clause":
                continue
            for clause in item.named_children:
                if clause.type == "identifier":
                    imports[_name(clause)] = (module, "default")
                elif clause.type == "named_imports":
                    for spec in clause.named_children:
                        if spec.type == "import_specifier":
                            member = _name(_field(spec, "name"))
                            alias = _field(spec, "alias")
                            imports[_name(alias) if alias else member] = (
                                module,
                                member,
                            )
    return imports


def _js_object_scopes(body, path, imports):
    nodes = list(_nodes(body))
    definitions = _one_definition(nodes, "variable_declarator", "name", "value")
    assigns = {
        p
        for n in nodes
        if n.type in {"assignment_expression", "augmented_assignment_expression"}
        if (p := _path(_field(n, "left")))
    }
    reassigned = {p[0] for p in assigns if len(p) == 1}
    observations = defaultdict(dict)
    for n in nodes:
        if (
            n.type != "call_expression"
            or _name(_field(n, "function")) != "expect"
            or len(_args(n)) != 1
        ):
            continue
        field_path = _path(_args(n)[0])
        if len(field_path) < 2 or n.parent.type != "member_expression":
            continue
        matcher = n.parent.parent
        if (
            matcher.type == "call_expression"
            and _field(matcher, "function") == n.parent
        ):
            observations[field_path[0]][field_path[1:]] = _name(matcher)[
                len(_name(n)) :
            ]
    for out, paths in observations.items():
        call = definitions.get(out)
        if call is not None and call.type == "as_expression":
            call = call.named_children[0]
        recv, outer = _method(call, "ts")
        if not recv or len(_args(call)) != 1:
            continue
        inner = _args(call)[0]
        inner_recv, inner_method = _method(inner, "ts")
        if inner_recv != recv or not inner_method or len(_args(inner)) != 1:
            continue
        service = definitions.get(recv)
        if (
            service is None
            or service.type != "new_expression"
            or {recv, out} & reassigned
        ):
            continue
        constructor = _name(_field(service, "constructor"))
        if constructor not in imports or constructor in definitions:
            continue
        key = (path, *imports[constructor], inner_method, outer)
        incoming = _args(inner)[0]
        if incoming.type == "object":
            keys = {
                _name(p)
                for p in incoming.named_children
                if p.type == "shorthand_property_identifier"
            }
            for a, b in combinations(sorted(keys), 2):
                x, y = definitions.get(a), definitions.get(b)
                if (
                    any(v is None or v.type != "new_expression" for v in (x, y))
                    or {a, b} & reassigned
                ):
                    continue
                types = (
                    _name(_field(x, "constructor")),
                    _name(_field(y, "constructor")),
                )
                if types[0] == types[1]:
                    continue
                for p, expected in paths.items():
                    if (
                        len(p) == 2
                        and p[0] == a
                        and (b, p[1]) in paths
                        and expected != paths[b, p[1]]
                        and {p, (b, p[1])} <= assigns
                    ):
                        yield (
                            "sibling_fields",
                            key,
                            {"inputs": [a, b], "types": types, "field": p[1]},
                        )
        if incoming.type == "identifier" and _name(incoming) not in reassigned:
            parent = definitions.get(_name(incoming))
            if parent is None or parent.type != "new_expression":
                continue
            for arg in _args(parent):
                if arg.type != "object":
                    continue
                for pair in arg.named_children:
                    if (
                        pair.type != "pair"
                        or _field(pair, "value").type != "new_expression"
                    ):
                        continue
                    hop = _name(_field(pair, "key"))
                    for p in paths:
                        if len(p) == 1 and (hop, p[0]) in paths:
                            yield (
                                "nested_fields",
                                key,
                                {
                                    "parent": _name(incoming),
                                    "hop": hop,
                                    "field": p[0],
                                    "type": _name(_field(parent, "constructor")),
                                    "child_type": _name(
                                        _field(_field(pair, "value"), "constructor")
                                    ),
                                },
                            )


def _go_lookup_slots(file, helper):
    """Find the owner and key parameters used to look up the value the helper returns."""
    parameters = {file.key(name, declaration=True): i
                  for i, name in enumerate(_parameters(helper)) if name is not None}

    def returned_lookup(value):
        while value is not None:
            if value.type == "identifier":
                definition = file.definition(value)
                if definition is None or definition[1] != 0:
                    return None
                value = definition[0]
                continue
            if value.type == "type_assertion_expression":
                value = _field(value, "operand")
                continue
            if value.type == "parenthesized_expression":
                value = _only(value)
                continue
            if value.type == "index_expression":
                owner, key = _field(value, "operand"), _field(value, "index")
            elif value.type == "call_expression" and _field(value, "function").type == "selector_expression":
                owner = _field(_field(value, "function"), "operand")
                args = [arg for arg in _args(value) if arg.type != "comment"]
                if not args:
                    value = owner
                    continue
                if len(args) != 1:
                    return None
                key = args[0]
            else:
                return None
            slots = file.direct_parameter(owner, parameters), file.direct_parameter(key, parameters)
            return slots if None not in slots and slots[0] != slots[1] else None

    alternatives = set()
    for stmt in _immediate_nodes(helper):
        if stmt.type == "return_statement":
            exprs = _only(stmt)
            if exprs is None or (slots := returned_lookup(_only(exprs))) is None:
                return None
            alternatives.add(slots)
    if len(alternatives) == 1:
        return alternatives.pop()


def _go_handles(body, file):
    helpers = {_name(_field(fn, "name")): fn for fn in file.root.named_children
               if fn.type == "function_declaration" and fn != body}
    slots = {}
    handles = defaultdict(dict)
    for call in _nodes(body):
        if call.type != "call_expression" or _field(call, "function").type != "selector_expression":
            continue
        function = _field(call, "function")
        local = _field(function, "operand")
        if local.type != "identifier" or not (definition := file.definition(local)):
            continue
        lookup, output = definition
        if output != 0 or lookup.type != "call_expression":
            continue
        callee = _field(lookup, "function")
        helper = helpers.get(_name(callee))
        if helper is None or not file.unbound_function_name(callee):
            continue
        if helper not in slots:
            slots[helper] = _go_lookup_slots(file, helper)
        if slots[helper] is None:
            continue
        owner_port, key_port = slots[helper]
        args = [arg for arg in _args(lookup) if arg.type != "comment"]
        if max(owner_port, key_port) >= len(args):
            continue
        owner, key = args[owner_port], args[key_port]
        if owner.type != "identifier" or key.type not in {"interpreted_string_literal", "raw_string_literal"} or not file.definition(owner):
            continue
        value, _, _, error = _decode_literal(file.raw, key, ".go")
        if error is not None:
            continue
        entry = handles[helper].setdefault(lookup, (owner, key, value, _name(local), set()))
        entry[-1].add(_name(_field(function, "field")))

    for helper, entries in handles.items():
        operation = file.path, _name(_field(helper, "name")), hashlib.sha256(helper.text).hexdigest()
        ordered = [entries[lookup] for lookup in sorted(entries, key=lambda node: node.start_byte)]
        for (a, key_a, k, x, x_uses), (b, key_b, l, y, y_uses) in combinations(ordered, 2):
            same_owner = file.key(a) == file.key(b)
            for method in sorted(x_uses & y_uses):
                common = {"handles": [x, y], "keys": [_name(key_a), _name(key_b)], "roots": [_name(a), _name(b)], "use": method}
                if same_owner and k != l:
                    yield "same_owner_keys", (*operation, method), common
                if not same_owner and k == l:
                    for source, other in ((a, b), (b, a)):
                        target, output = file.definition(other)
                        _, derive = _method(target, "go")
                        if derive and output == 0 and not _args(target):
                            recv = _field(_field(target, "function"), "operand")
                            if recv.type == "identifier" and file.key(recv) == file.key(source):
                                yield "derived_owner_key", (*operation, method), {**common, "derive": derive}


def _python_scopes(fn, module, path):
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    defs = defaultdict(list)
    for n in ast.walk(fn):
        if (
            isinstance(n, ast.Assign)
            and len(n.targets) == 1
            and isinstance(n.targets[0], ast.Name)
        ):
            defs[n.targets[0].id].append(n.value)
    parameters = {a.arg for a in fn.args.args}
    fixtures = {
        n.name: ast.dump(n, include_attributes=False)
        for n in module.body
        if isinstance(n, ast.FunctionDef)
        and any(ast.unparse(d) == "pytest.fixture" for d in n.decorator_list)
    }
    for output, rhs in defs.items():
        if len(rhs) != 1:
            continue
        value = rhs[0]
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "list"
            and len(value.args) == 1
        ):
            continue
        call = value.args[0]
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and len(call.args) == 1
        ):
            continue
        root = call.func.value.id
        if root not in parameters or root not in fixtures or root in defs:
            continue
        key = (
            path,
            hashlib.sha256(fixtures[root].encode()).hexdigest(),
            call.func.attr,
        )
        many, first, indexes = set(), set(), set()
        aliases = {
            k
            for k, vals in defs.items()
            if len(vals) == 1 and _index(vals[0], output) == 0
        }
        for assertion in (n.test for n in ast.walk(fn) if isinstance(n, ast.Assert)):
            for n in ast.walk(assertion):
                if (
                    isinstance(n, (ast.ListComp, ast.GeneratorExp))
                    and len(n.generators) == 1
                ):
                    gen = n.generators[0]
                    if (
                        isinstance(gen.iter, ast.Name)
                        and gen.iter.id == output
                        and isinstance(gen.target, ast.Name)
                        and not gen.ifs
                    ):
                        many.update(
                            p.attr
                            for p in ast.walk(n.elt)
                            if isinstance(p, ast.Attribute)
                            and isinstance(p.value, ast.Name)
                            and p.value.id == gen.target.id
                        )
                if isinstance(n, ast.Attribute):
                    idx = _index(n.value, output)
                    if idx is not None:
                        indexes.add(idx)
                    if (
                        idx == 0
                        or isinstance(n.value, ast.Name)
                        and n.value.id in aliases
                    ):
                        first.add(n.attr)
        arg = call.args[0]
        if (
            isinstance(arg, ast.Constant)
            and isinstance(arg.value, str)
            and many
            and len(indexes) > 1
        ):
            yield (
                "collection_fields",
                key,
                {
                    "fields": sorted(many),
                    "indexes": sorted(indexes),
                    "input": arg.value,
                },
            )
        if isinstance(arg, ast.Name) and arg.id in parameters and len(first) >= 2:
            for deco in fn.decorator_list:
                if not (
                    isinstance(deco, ast.Call)
                    and ast.unparse(deco.func) == "pytest.mark.parametrize"
                    and len(deco.args) >= 2
                    and isinstance(deco.args[0], ast.Constant)
                    and isinstance(deco.args[0].value, str)
                    and isinstance(deco.args[1], (ast.List, ast.Tuple))
                ):
                    continue
                cols = [s.strip() for s in deco.args[0].value.split(",")]
                if arg.id not in cols:
                    continue
                i = cols.index(arg.id)
                literals = [
                    row.elts[i].value
                    for row in deco.args[1].elts
                    if isinstance(row, (ast.List, ast.Tuple))
                    and len(row.elts) == len(cols)
                    and isinstance(row.elts[i], ast.Constant)
                    and isinstance(row.elts[i].value, str)
                ]
                if len(set(literals)) >= 2:
                    yield (
                        "single_fields",
                        key,
                        {"fields": sorted(first), "inputs": literals},
                    )


def _index(node, seq):
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == seq
        and isinstance(node.slice, ast.Constant)
        and type(node.slice.value) is int
    ):
        return node.slice.value


def possible(path, text):
    """Cheap necessary conditions on the complete program before parsing."""
    if path.endswith(".py"):
        return all(word in text for word in ("list", "assert", "fixture"))
    if path.endswith(".go"):
        return "func" in text and ('"' in text or "`" in text)
    if path.endswith((".ts", ".js", ".tsx", ".jsx", ".mjs")):
        return "expect" in text and text.count("new") >= 3
    return False


class UnparseableMaterial(ValueError):
    """The recorded material has no parseable contiguous validation declaration."""


def material_body_interval(p):
    """Map a contiguous original test body into its complete material text."""
    start, end = p["body_range"]
    offset = 0
    for lo, hi in p["ranges"]:
        if lo <= start and end <= hi:
            return offset + start - lo, offset + end - lo
        offset += hi - lo + 1
    return None


def scope_witnesses(p):
    """Parse a material's own test and its explicit lexical providers."""
    path, text = p["path"], p["text"]
    if not possible(path, text):
        return []
    raw = text.encode()
    interval = material_body_interval(p)
    if interval is None:
        raise UnparseableMaterial("named declaration crosses disjoint material ranges")
    start, end = interval
    if path.endswith(".py"):
        try:
            module = ast.parse(raw)
        except SyntaxError as error:
            raise UnparseableMaterial(
                f"Python line {error.lineno}: {error.msg}"
            ) from error
        tests = [
            n
            for n in module.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name == p["name"]
        ]
        if len(tests) != 1:
            raise UnparseableMaterial("named Python function is absent or ambiguous")
        return list(_python_scopes(tests[0], module, path))
    go = path.endswith(".go")
    if go:
        file = _GoFile(path, text)
        if file.bindings is None:
            raise UnparseableMaterial("parser reported an error within Go material containing the test and helpers")
        tree = file.root
    else:
        tree = _parser(".tsx" if path.endswith((".jsx", ".tsx")) else ".ts").parse(raw).root_node
    body = tree.descendant_for_byte_range(start, end - 1) if start < end else None
    if body is None or (body.start_byte, body.end_byte) != (start, end):
        raise UnparseableMaterial("recorded body is not a contiguous syntax node")
    if body.has_error:
        raise UnparseableMaterial(
            "parser reported an error within the recorded test body"
        )
    if go:
        return list(_go_handles(body, file))
    return list(_js_object_scopes(body, path, _service_imports(tree)))


def compatible(left, right):
    """Return complementary observations of a single operation with the same bindings."""
    role, key, a = left
    other, op, b = right
    if key != op:
        return False
    if (role, other) == ("sibling_fields", "nested_fields"):
        return b["type"] in a["types"] and b["child_type"] in a["types"]
    if (role, other) == ("same_owner_keys", "derived_owner_key"):
        return True
    if (role, other) == ("collection_fields", "single_fields"):
        x, y = set(a["fields"]), set(b["fields"])
        return bool(
            x - y
            and y - x
            and x & y
            and any(v and v in a["input"] for v in b["inputs"])
        )
    return False


def observation_scope_offers(agents, repository, inventory, material_bytes):
    """Pair an eligible test with a complementary observation of the same operation."""
    eligible = {p["id"]: p["agent_eligible"] for p in inventory}
    tests = {p["id"]: p for p in agents if p["kind"] == "formal_test" and eligible.get(p["id"])}
    cache, unsupported = {}, {}

    def witnesses(program):
        key = (program["path"], program["name"], program["text"],
               tuple(program["body_range"]), tuple(map(tuple, program["ranges"])))
        if key not in cache:
            try:
                cache[key] = scope_witnesses(program)
            except UnparseableMaterial as error:
                unsupported[program["id"]] = str(error)
                cache[key] = []
        return cache[key]

    hosts = defaultdict(list)
    for test in tests.values():
        for witness in witnesses(test):
            if witness[0] in {"sibling_fields", "same_owner_keys", "collection_fields"}:
                hosts[witness[1]].append((test, witness))

    pairs = defaultdict(list)
    if hosts:
        paths = {operation[0] for operation in hosts}
        peers = {p["id"]: p for p in repository if p["path"] in paths and p["id"] in eligible}
        peers.update((pid, test) for pid, test in tests.items() if test["path"] in paths)
        for peer in peers.values():
            for right in witnesses(peer):
                for test, left in hosts.get(right[1], ()):
                    if test["id"] == peer["id"] or not compatible(left, right):
                        continue
                    joint = set(test["execution_actions"]).intersection(peer["execution_actions"])
                    order = (not joint, test["source"] != peer["source"], -len(joint),
                             material_bytes(test) + material_bytes(peer), test["id"], peer["id"])
                    pairs[left[0], left[1], right[0]].append((order, left, right, joint))

    admitted = []
    for (host_role, operation, donor_role), candidates in sorted(pairs.items()):
        candidates.sort(key=lambda row: row[0])
        for rank, (order, _, _, _) in enumerate(candidates, 1):
            admitted.append({"A": order[-2], "B": order[-1], "operation": operation,
                             "host": host_role, "donor": donor_role,
                             "rank_within_operation": rank, "ordering_values": order})

    rows, used_donors = [], set()
    # A tie between operation representatives retains the original observation order.
    for order, left, right, joint in sorted((candidates[0] for candidates in pairs.values()),
                                            key=lambda row: row[0]):
        a, b = order[-2:]
        if b in used_donors:
            continue
        used_donors.add(b)
        rows.append({"A": a, "B": b, "rank": len(rows) + 1, "operation": left[1],
                     "host": {"scope": left[0], **left[2]}, "donor": {"scope": right[0], **right[2]},
                     "together_recorded_actions": sorted(joint)})
        if len(rows) == 10:
            break
    return rows, {"eligible_formal_tests": len(tests), "left_witnesses": sum(map(len, hosts.values())),
                  "admitted": admitted, "unsupported": unsupported}
