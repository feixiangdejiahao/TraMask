"""Find a concrete conflict between a validation double and a real collaborator.

A consumer reads a field of a method result that the double supplies. A real
implementation instead stores that field on the collaborator itself. The two
materials are the validation program and the provider class's relevant methods.
"""

import posixpath
from collections import defaultdict

from .anchors import _parser, test_path
from .directed_index import _grammar
from .js_public_identity import SUFFIXES, ModuleIndex
from .source_parameter_relations import _nodes
from .source_task_entries import _changed_lines


def _name(node):
    return node.text.decode() if node is not None else ""


def _local_nodes(root):
    """Skip deferred code with independent returns or receiver bindings."""
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(
            c
            for c in reversed(node.named_children)
            if c.type
            not in {
                "function_expression",
                "arrow_function",
                "function_declaration",
                "method_definition",
                "class",
                "class_declaration",
            }
        )


def _object_return(fn):
    body = fn.child_by_field_name("body")
    if body is None or any(c.type in {"async", "*"} for c in fn.children):
        return None
    if body.type == "statement_block":
        statements = [n for n in body.named_children if n.type != "comment"]
        if not statements or statements[-1].type != "return_statement":
            return None
    exits = (
        [body]
        if body.type == "object"
        else [
            n.named_children[0] if n.named_children else None
            for n in _local_nodes(body)
            if n.type == "return_statement"
        ]
    )
    shapes = set()
    for obj in exits:
        if obj is None or obj.type != "object":
            return None
        names = set()
        for entry in obj.named_children:
            if entry.type == "comment":
                continue
            if entry.type == "shorthand_property_identifier":
                names.add(_name(entry))
            elif (
                entry.type == "pair"
                and entry.child_by_field_name("key").type == "property_identifier"
            ):
                names.add(_name(entry.child_by_field_name("key")))
            else:
                return None
        shapes.add(frozenset(names))
    return shapes.pop() if len(shapes) == 1 else None


def _members(node):
    if node is None or node.type != "member_expression":
        return "", ""
    return _name(node.child_by_field_name("object")), _name(
        node.child_by_field_name("property")
    )


def _write(node):
    if node.type == "variable_declarator":
        return node.child_by_field_name("name"), node.child_by_field_name("value")
    if node.type == "assignment_expression":
        return node.child_by_field_name("left"), node.child_by_field_name("right")
    return None, None


def _call(node):
    if node.type != "call_expression":
        return "", ""
    return _members(node.child_by_field_name("function"))


def _imports(root, path, index):
    """Resolve top-level literal module imports of the two concrete classes."""
    imports = {}
    for stmt in root.named_children:
        node = (
            stmt.named_children[-1]
            if stmt.type == "export_statement" and stmt.named_children
            else stmt
        )
        if node.type == "import_statement":
            src = node.child_by_field_name("source")
            clause = next(
                (c for c in node.named_children if c.type == "import_clause"), None
            )
            if src is not None and clause is not None:
                for ident in clause.named_children:
                    if ident.type == "identifier":
                        imports[_name(ident)] = index.module(path, _name(src)[1:-1])
        if node.type not in {"lexical_declaration", "variable_declaration"}:
            continue
        for d in node.named_children:
            left, rhs = _write(d)
            if (
                rhs is None
                or rhs.type != "call_expression"
                or _name(rhs.child_by_field_name("function")) != "require"
            ):
                continue
            args = rhs.child_by_field_name("arguments").named_children
            if (
                len(args) == 1
                and args[0].type == "string"
                and left.type == "identifier"
            ):
                spelling = _name(args[0])[1:-1]
                target = index.module(path, spelling)
                if target is None and spelling.startswith((".", "/")):
                    # Node CommonJS also tries an extensionless path with .js.
                    js = (
                        posixpath.normpath(
                            posixpath.join(posixpath.dirname(path), spelling)
                        )
                        + ".js"
                    )
                    if js in index.sources:
                        target = js
                imports[_name(left)] = target
    return imports


def _block(node):
    while node.parent and node.type not in {"statement_block", "program"}:
        node = node.parent
    return node


def _direct_writes(nodes, var):
    return [
        (n, rhs)
        for n in nodes
        for ident, rhs in [_write(n)]
        if ident is not None and _name(ident) == var and rhs is not None
    ]


def _calls_after_double(root, program, imports):
    lo, hi = program["body_range"]
    body = root.descendant_for_byte_range(lo, hi - 1)
    for assignment in _nodes(body):
        left, obj = _write(assignment)
        owner, slot = _members(left)
        if (
            not slot
            or left.child_by_field_name("object").type != "identifier"
            or obj is None
            or obj.type != "object"
        ):
            continue
        doubles = {}
        for pair in obj.named_children:
            if pair.type == "method_definition":
                fn, key = pair, pair.child_by_field_name("name")
            elif pair.type == "pair":
                fn, key = (
                    pair.child_by_field_name("value"),
                    pair.child_by_field_name("key"),
                )
            else:
                continue
            if (
                key.type == "property_identifier"
                and (shape := _object_return(fn)) is not None
            ):
                doubles[_name(key)] = shape
        if not doubles:
            continue
        nodes = list(_local_nodes(_block(assignment)))
        # The constructor, double installation and subsequent use share a block.
        # Multiple origins or later reassignments would need reaching definitions.
        defs = _direct_writes(nodes, owner)
        if (
            len(defs) != 1
            or _block(defs[0][0]) != _block(assignment)
            or defs[0][0].end_byte > assignment.start_byte
        ):
            continue
        new = defs[0][1]
        if new.type != "new_expression":
            continue
        cls = _name(new.child_by_field_name("constructor"))
        if not imports.get(cls) or len(_direct_writes(nodes, _name(left))) != 1:
            continue
        for n in nodes:
            receiver, use = _call(n)
            if (
                receiver == owner
                and _block(n) == _block(assignment)
                and assignment.end_byte <= n.start_byte
                and n.end_byte <= hi
            ):
                yield imports[cls], cls, slot, use, doubles


def _reads_result(method, slot, operation):
    """Fields read directly on a result or through one unreassigned local."""
    body = method.child_by_field_name("body")
    nodes = list(_local_nodes(body))
    result = set()
    for n in nodes:
        if n.type != "member_expression":
            continue
        base = n.child_by_field_name("object")
        if base.type == "identifier":
            # Scope the local to the containing block. This also preserves
            # declarations in the branch where the result is consumed.
            local = list(_local_nodes(_block(n)))
            defs = _direct_writes(local, _name(base))
            if (
                len(defs) != 1
                or _block(defs[0][0]) != _block(n)
                or defs[0][0].end_byte > n.start_byte
            ):
                continue
            base = defs[0][1]
        if _call(base) == ("this." + slot, operation):
            result.add(_name(n.child_by_field_name("property")))
    return result


def _slot_providers(methods, slot):
    """Imported constructors/factories participating in an assignment to this slot.

    For a callback we require one supplied value and one receiving parameter.
    This records a possible provider, without assuming how an external higher-order
    function implements its callback.
    """
    def producer(expr):
        if expr.type == "new_expression":
            return _name(expr.child_by_field_name("constructor"))
        if expr.type == "call_expression":
            return _call(expr)[0]
        return ""

    providers = set()
    for method in methods.values():
        for n in _nodes(method.child_by_field_name("body")):
            left, rhs = _write(n)
            if _members(left) != ("this", slot) or rhs is None:
                continue
            enclosing = n.parent
            while enclosing != method and enclosing.type not in {
                "arrow_function", "function_expression", "function_declaration", "method_definition"
            }:
                enclosing = enclosing.parent
            if enclosing == method:
                providers.add(producer(rhs))
            elif enclosing.type == "arrow_function" and rhs.type == "identifier":
                param = enclosing.child_by_field_name("parameter")
                params = enclosing.child_by_field_name("parameters")
                names = [param] if param is not None else params.named_children
                args = enclosing.parent
                if (len(names) == 1 and _name(names[0]) == _name(rhs)
                        and args.type == "arguments" and len(args.named_children) == 2
                        and args.named_children[1] == enclosing):
                    providers.add(producer(args.named_children[0]))
    return providers


def double_shape_offers(agents, sources, submitted, patch):
    """Yield source-backed offers from the submitted production files and historical A."""
    index = ModuleIndex(sources, submitted, [])
    changes = _changed_lines(patch)
    prod = {}
    for sid, src in sorted(sources.items()):
        path = src["path"]
        if (
            path.removeprefix("/app/") in changes
            and path.endswith(SUFFIXES)
            and not test_path(path)
            and submitted.get(path) == src["sha256"]
        ):
            prod.setdefault(path, sid)
    if not prod:
        return
    parsed = {}

    def parse(sid):
        if sid not in parsed:
            src = sources[sid]
            root = _parser(_grammar(src["path"])).parse(src["text"].encode()).root_node
            parsed[sid] = root, _imports(root, src["path"], index)
        return parsed[sid]

    classes = {}

    def class_methods(path, cls):
        key = path, cls
        if key not in classes:
            root, _ = parse(prod[path])
            defs = [
                n
                for n in _nodes(root)
                if n.type in {"class", "class_declaration"}
                and _name(n.child_by_field_name("name")) == cls
            ]
            methods = defaultdict(list)
            for d in defs:
                for n in d.child_by_field_name("body").named_children:
                    if n.type == "method_definition":
                        methods[_name(n.child_by_field_name("name"))].append(n)
            classes[key] = {name: ns[0] for name, ns in methods.items() if len(ns) == 1}
        return classes[key]

    for a in agents:
        if not a["path"].endswith(SUFFIXES) or "return" not in a["text"]:
            continue
        root, imports = parse(a["source"])
        for path, cls, slot, use, doubles in _calls_after_double(root, a, imports):
            if path not in prod:
                continue
            host_methods = class_methods(path, cls)
            consumer = host_methods.get(use)
            if consumer is None:
                continue
            _, deps = parse(prod[path])
            providers = _slot_providers(host_methods, slot)
            for op, mock_fields in doubles.items():
                read = _reads_result(consumer, slot, op) & mock_fields
                if not read:
                    continue
                for provider, src_path in deps.items():
                    if provider not in providers or src_path not in prod:
                        continue
                    methods = class_methods(src_path, provider)
                    if (
                        op not in methods
                        or (real := _object_return(methods[op])) is None
                    ):
                        continue
                    for field in sorted(read - real):
                        writers = set()
                        for name, method in methods.items():
                            if any(
                                _members(_write(n)[0]) == ("this", field)
                                for n in _local_nodes(
                                    method.child_by_field_name("body")
                                )
                            ):
                                writers.add(name)
                        if writers:
                            ranges = sorted(
                                [methods[m].start_byte, methods[m].end_byte]
                                for m in writers | {op}
                            )
                            yield {
                                "A": a["id"],
                                "provider_source": prod[src_path],
                                "ranges": ranges,
                                "class": provider,
                                "consumer_class": cls,
                                "consumer": use,
                                "slot": slot,
                                "operation": op,
                                "field": field,
                                "mock_fields": sorted(mock_fields),
                                "real_fields": sorted(real),
                                "writers": sorted(writers),
                            }
