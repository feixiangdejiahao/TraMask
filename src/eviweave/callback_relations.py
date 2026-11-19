"""Go callback fields connected through a captured cell to call inputs.

The caller supplies its existing parsed nodes, GoBindings and call records.
Relations describe possible source dependencies, never callback execution or
the value read at runtime. Ordinary assignments and typed sync/atomic cells
are the two supported storage forms. All ranges address the program projection
as UTF-8 bytes; no test name, field name or consumer API has a special role.
"""

from collections import defaultdict

from .program_bindings import FUNCTIONS


ATOMIC_TYPES = {"Bool", "Int32", "Int64", "Uint32", "Uint64", "Uintptr", "Pointer", "Value"}


def callback_relations(raw, nodes, bindings, calls):
    """Return ``{(consumer_start, consumer_end): [relation, ...]}``.

    ``calls`` uses program_profile's ``node``, ``api`` and ``domain`` fields.
    Input expressions may wrap reads in casts or other calls. Local aliases,
    pointer aliases and arbitrary user-defined getter/setter methods are not
    interpreted. Reusing the caller's tree preserves lexical binding identity.
    """
    call_inputs = {call['node'].id: call['argument_nodes'] for call in calls}

    def text(node):
        return raw[node.start_byte:node.end_byte].decode()

    def span(node):
        return [node.start_byte, node.end_byte]

    def owner(node):
        while node is not None and node.type not in FUNCTIONS:
            node = node.parent
        return node

    def key(node, declaration=False):
        return bindings.key(text(node), node, declaration=declaration)

    def expressions(node):
        return list(node.named_children) if node.type == "expression_list" else [node]

    # A type established by the actual import/declaration is required before
    # treating Store/Load as atomic storage operations.
    atomic_packages = set()
    declarations, atomic_cells = {}, set()
    for node in nodes:
        if node.type == "import_spec" and text(node.child_by_field_name("path")).strip('"`') == "sync/atomic":
            alias = node.child_by_field_name("name")
            atomic_packages.add("atomic" if alias is None else text(alias))
        if node.type in {"var_spec", "parameter_declaration"}:
            for name in node.children_by_field_name("name"):
                declarations[key(name, True)] = name
        elif node.type == "short_var_declaration":
            for name in expressions(node.child_by_field_name("left")):
                if name.type == "identifier":
                    declarations[key(name, True)] = name
    for node in nodes:
        if node.type != "var_spec":
            continue
        declared_type = node.child_by_field_name("type")
        if declared_type is not None and declared_type.type == "generic_type":
            declared_type = declared_type.child_by_field_name("type")
        if declared_type is None or declared_type.type != "qualified_type":
            continue
        package = declared_type.child_by_field_name("package")
        name = declared_type.child_by_field_name("name")
        if text(package) in atomic_packages and text(name) in ATOMIC_TYPES:
            atomic_cells.update(key(name, True) for name in node.children_by_field_name("name"))

    parameters = {}
    for node in nodes:
        if node.type == "func_literal":
            parameters[node.id] = {
                key(name, True): name
                for parameter in node.child_by_field_name("parameters").named_children
                for name in parameter.children_by_field_name("name")
            }

    def fields(expression, callback):
        pending, found = [expression], []
        while pending:
            node = pending.pop()
            if node.type in FUNCTIONS:
                continue
            if node.type == "selector_expression":
                base, path = node, []
                while base.type == "selector_expression":
                    path.append(text(base.child_by_field_name("field")))
                    base = base.child_by_field_name("operand")
                if base.type == "identifier" and key(base) in parameters[callback.id]:
                    found.append((node, parameters[callback.id][key(base)], tuple(reversed(path))))
                    continue
            pending.extend(reversed(node.named_children))
        return found

    def atomic_call(node, method):
        if node.type != "call_expression":
            return None
        function = node.child_by_field_name("function")
        if function.type != "selector_expression" or text(function.child_by_field_name("field")) != method:
            return None
        cell = function.child_by_field_name("operand")
        return cell if cell.type == "identifier" and key(cell) in atomic_cells else None

    writes = defaultdict(list)
    for node in nodes:
        callback = owner(node)
        if callback is None or callback.type != "func_literal":
            continue
        candidates = []
        cell = atomic_call(node, "Store")
        if cell is not None:
            arguments = node.child_by_field_name("arguments").named_children
            if len(arguments) == 1:
                candidates.append((cell, arguments[0], "sync/atomic"))
        elif node.type == "assignment_statement":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if raw[left.end_byte:right.start_byte].strip() == b"=":
                targets, values = expressions(left), expressions(right)
                if len(targets) == len(values):
                    candidates.extend((target, value, "variable") for target, value in zip(targets, values)
                                      if target.type == "identifier")
        for cell, value, storage in candidates:
            identity = key(cell)
            declaration = declarations.get(identity)
            # A local callback variable is not a captured shared cell. Unknown
            # free names also cannot establish a declaration-backed connection.
            if declaration is None or owner(declaration) == callback:
                continue
            for field, parameter, path in fields(value, callback):
                writes[identity].append({
                    "storage": storage,
                    "cell": identity,
                    "cell_range": span(declaration),
                    "callback_range": span(callback),
                    "parameter_range": span(parameter),
                    "field": path,
                    "field_range": span(field),
                    "write_range": span(node),
                })

    def reads(expression):
        pending = [expression]
        while pending:
            node = pending.pop()
            if node.type in FUNCTIONS:
                continue
            cell = atomic_call(node, "Load")
            if cell is not None and not node.child_by_field_name("arguments").named_children:
                yield key(cell), "sync/atomic", node
                continue
            if node.type == "identifier":
                yield key(node), "variable", node
                continue
            if node.id in call_inputs:
                pending.extend(reversed(call_inputs[node.id]))
            elif node.type == "call_expression":
                # Passing a function or an atomic receiver is not a read of
                # its stored value. Only the actual arguments flow outward.
                pending.extend(reversed(node.child_by_field_name("arguments").named_children))
            elif node.type == "keyed_element":
                # A bare Go composite-literal key can be a field name or a
                # map-key expression; only the value is unambiguous here.
                pending.append(node.child_by_field_name("value"))
            else:
                pending.extend(reversed(node.named_children))

    result = defaultdict(list)
    for call in calls:
        if not call["domain"]:
            continue
        node = call["node"]
        for number, argument in enumerate(call['argument_nodes']):
            for identity, storage, read in reads(argument):
                for write in writes[identity]:
                    read_owner = owner(read)
                    if (storage != write["storage"] or read_owner is not None
                            and span(read_owner) == write["callback_range"]):
                        continue
                    row = {
                        "kind": "callback_shared_input",
                        "certainty": "static_may_flow",
                        **write,
                        "read_range": span(read),
                        "consumer": call["api"],
                        "consumer_port": "arg" + str(number),
                        "consumer_range": span(node),
                        "input_range": span(argument),
                    }
                    result[tuple(span(node))].append(row)
    return dict(result)
