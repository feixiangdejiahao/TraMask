"""Finite, read-only Go fixture rows on the caller's original parsed tree.

Bindings name source nodes, not evaluated constants or executed iterations.
The caller decides which recorded consumers are relevant to its API/observer
analysis. Row numbers and byte ranges are receipts, never scoring features.
"""
from .program_bindings import GoBindings


ASSIGNMENTS = {'var_spec', 'short_var_declaration', 'assignment_statement'}
FUNCTIONS = {'function_declaration', 'method_declaration', 'func_literal'}
SCALARS = {'int_literal', 'float_literal', 'imaginary_literal', 'rune_literal',
           'interpreted_string_literal', 'raw_string_literal', 'true', 'false', 'nil'}


def _nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _children(node):
    return [child for child in node.named_children if child.type != 'comment']


def _unwrap(node):
    while node is not None and node.type in {'literal_element', 'expression_list', 'parenthesized_expression'} and len(_children(node)) == 1:
        node = _children(node)[0]
    return node


def _span(node):
    return node.start_byte, node.end_byte


def _inside(node, owner):
    return owner.start_byte <= node.start_byte and node.end_byte <= owner.end_byte


def _lvalue_root(node):
    node = _unwrap(node)
    if node.type == 'identifier':
        return node
    if node.type in {'selector_expression', 'index_expression'}:
        return _lvalue_root(node.child_by_field_name('operand'))
    if node.type == 'unary_expression' and len(_children(node)) == 1:
        return _lvalue_root(_children(node)[0])
    return None


def fixture_bindings(raw, root):
    """Return row environments ``{selector_span: original_value_span}``.

    Only directly bound anonymous ``[]struct`` literals and ``:= range`` value
    variables qualify. A consumed field must have an explicit ground scalar
    initializer in that same row. Unused dynamic columns do not disqualify it.
    Calls, identifier initializers, binary expressions and omitted field values
    are retained as concrete unknowns, not evaluated or filled from other rows.
    """
    if root.has_error:
        return {'instances': [], 'tables': [], 'unknown': [
            {'reason': 'go_source_parse_error', 'range': _span(root)}]}
    nodes = list(_nodes(root))
    bindings = GoBindings(raw, root)
    text = lambda node: raw[node.start_byte:node.end_byte].decode()
    testing_aliases = set()
    for node in nodes:
        if node.type == 'import_spec' and text(node.child_by_field_name('path'))[1:-1] == 'testing':
            alias = node.child_by_field_name('name')
            testing_aliases.add('testing' if alias is None else text(alias))
    testing_receivers = set()
    for node in nodes:
        if node.type != 'parameter_declaration':
            continue
        kind = node.child_by_field_name('type')
        if kind.type != 'pointer_type':
            continue
        kind = kind.named_children[0]
        if kind.type != 'qualified_type':
            continue
        package, name = kind.child_by_field_name('package'), kind.child_by_field_name('name')
        if (text(package) in testing_aliases and text(name) in {'T', 'B'}
                and bindings.key(text(package), package) == (*bindings.file, text(package))):
            testing_receivers.update(bindings.key(text(name), name, declaration=True)
                                     for name in node.children_by_field_name('name'))
    assignments = []
    for node in nodes:
        if node.type in ASSIGNMENTS:
            left = node.child_by_field_name('left')
            lhs = node.children_by_field_name('name') if left is None else _children(left)
            right = _unwrap(node.child_by_field_name('right') or node.child_by_field_name('value'))
            assignments.append((node, lhs, right, node.type != 'assignment_statement'))
        elif node.type in {'inc_statement', 'dec_statement'}:
            assignments.append((node, _children(node), None, False))
    ranges = [node for node in nodes if node.type == 'range_clause']
    assignment_at = {node.id: (lhs, right, declared) for node, lhs, right, declared in assignments}
    instances, tables, unknown = [], [], []

    def ground(node):
        node = _unwrap(node)
        if node.type in SCALARS:
            return True
        if node.type == 'unary_expression' and len(_children(node)) == 1:
            child = _children(node)[0]
            return (child.type in {'int_literal', 'float_literal', 'imaginary_literal'}
                    and raw[node.start_byte:child.start_byte].strip() in {b'+', b'-'})
        return False

    def consumer(selector, loop):
        nearest, label, callbacks = None, False, []
        parent = selector.parent
        while parent is not None and _inside(parent, loop):
            if parent.type == 'call_expression':
                function = parent.child_by_field_name('function')
                arguments = _children(parent.child_by_field_name('arguments'))
                if nearest is None:
                    nearest = {'range': _span(parent), 'function': text(function)}
                if (function.type == 'selector_expression'
                        and text(function.child_by_field_name('field')) == 'Run'
                        and function.child_by_field_name('operand').type == 'identifier'
                        and bindings.key(text(function.child_by_field_name('operand')),
                                         function.child_by_field_name('operand')) in testing_receivers
                        and arguments and _inside(selector, arguments[0])
                        and any(argument.type == 'func_literal' for argument in arguments[1:])):
                    label = True
            if parent.type == 'func_literal':
                arguments = parent.parent
                if arguments.type == 'argument_list' and arguments.parent.type == 'call_expression':
                    call = arguments.parent
                    callbacks.append({'range': _span(call), 'function': text(call.child_by_field_name('function'))})
                break
            parent = parent.parent
        return {'call': nearest, 'role': 'callback_label' if label else 'call_argument' if nearest else 'expression',
                'callbacks': callbacks}

    for literal in (node for node in nodes if node.type == 'composite_literal'):
        kind = literal.child_by_field_name('type')
        if kind.type != 'slice_type' or kind.child_by_field_name('element').type != 'struct_type':
            continue
        table_index = len(tables)
        base = {'table_index': table_index, 'table_range': _span(literal)}
        fields, malformed = [], False
        struct = kind.child_by_field_name('element')
        for declaration in _children(struct.named_children[0]):
            names = declaration.children_by_field_name('name')
            if not names:
                malformed = True
            fields.extend(text(name) for name in names)
        rows = _children(literal.child_by_field_name('body'))
        tables.append({**base, 'columns': fields, 'row_count': len(rows)})
        if malformed:
            unknown.append({**base, 'reason': 'embedded_struct_field_not_supported'})
            continue
        definition = literal.parent
        while definition is not None and definition.type not in ASSIGNMENTS | {'range_clause'} | FUNCTIONS:
            definition = definition.parent
        table_key, table_name = None, None
        if definition is not None and definition.type in ASSIGNMENTS:
            assigned = next(row for row in assignments if row[0] == definition)
            _, lhs, right, declared = assigned
            if len(lhs) == 1 and lhs[0].type == 'identifier' and right == literal:
                table_name = text(lhs[0])
                table_key = bindings.key(table_name, lhs[0], declaration=declared)
            else:
                unknown.append({**base, 'reason': 'table_is_not_a_single_direct_binding'})
                continue
        elif definition is None or definition.type != 'range_clause' or definition.child_by_field_name('right') != literal:
            unknown.append({**base, 'reason': 'table_has_no_direct_binding_or_inline_range'})
            continue
        table_problems = []
        if table_key is not None:
            allowed_uses = {_span(lhs[0])}
            allowed_uses.update(_span(_unwrap(clause.child_by_field_name('right')))
                for clause in ranges if _unwrap(clause.child_by_field_name('right')).type == 'identifier'
                and bindings.key(text(_unwrap(clause.child_by_field_name('right'))),
                                 _unwrap(clause.child_by_field_name('right'))) == table_key)
            for node in nodes:
                if (node.type == 'identifier' and text(node) == table_name
                        and bindings.key(table_name, node) == table_key and _span(node) not in allowed_uses):
                    table_problems.append({'reason': 'table_value_used_outside_direct_range',
                        'range': _span(node), 'parent_type': node.parent.type})
        if table_problems:
            unknown.extend({**base, **problem} for problem in table_problems)
            continue
        matched = []
        for clause in ranges:
            value = _unwrap(clause.child_by_field_name('right'))
            if value == literal or (table_key is not None and value.type == 'identifier'
                                    and bindings.key(text(value), value) == table_key):
                matched.append(clause)
        if not matched:
            unknown.append({**base, 'reason': 'table_has_no_direct_range'})
        for clause in matched:
            loop = clause.parent
            receipt = {**base, 'loop_range': _span(loop), 'range_clause': _span(clause), 'table_binding': table_key}
            left = clause.child_by_field_name('left')
            lhs = [] if left is None else _children(left)
            if (not any(child.type == ':=' for child in clause.children) or len(lhs) != 2
                    or lhs[-1].type != 'identifier' or text(lhs[-1]) == '_'):
                unknown.append({**receipt, 'reason': 'range_requires_a_declared_struct_value'})
                continue
            variable = text(lhs[-1])
            row_key = bindings.key(variable, lhs[-1], declaration=True)
            receipt['row_binding'] = row_key
            loop_problems = []
            for node in nodes:
                if not _inside(node, loop):
                    continue
                reason = None
                if node.id in assignment_at:
                    targets, right, declared = assignment_at[node.id]
                    identities = [_lvalue_root(target) for target in targets]
                    identities = [identifier for identifier in identities if identifier is not None]
                    if any(bindings.key(text(identifier), identifier, declaration=declared) == row_key for identifier in identities):
                        reason = 'row_value_or_member_written'
                    elif declared and any(text(identifier) == variable for identifier in identities):
                        reason = 'row_spelling_shadowed'
                    elif right is not None and right.type == 'identifier' and bindings.key(text(right), right) == row_key:
                        reason = 'row_alias_not_supported'
                elif node.type == 'unary_expression' and len(_children(node)) == 1:
                    operand = _children(node)[0]
                    owner = _lvalue_root(operand)
                    if (raw[node.start_byte:operand.start_byte].strip() == b'&' and owner is not None
                            and bindings.key(text(owner), owner) == row_key):
                        reason = 'row_address_escapes'
                if reason is not None:
                    loop_problems.append({'reason': reason, 'range': _span(node)})
            if loop_problems:
                unknown.extend({**receipt, **problem} for problem in loop_problems)
                continue
            uses = []
            for selector in (node for node in nodes if node.type == 'selector_expression' and _inside(node, loop)):
                operand = selector.child_by_field_name('operand')
                if operand.type == 'identifier' and bindings.key(text(operand), operand) == row_key:
                    field = text(selector.child_by_field_name('field'))
                    uses.append({'selector_range': _span(selector), 'column': field, **consumer(selector, loop)})
            required = {use['column'] for use in uses if use['role'] != 'callback_label'}
            if not required:
                unknown.append({**receipt, 'reason': 'no_nonlabel_field_consumers'})
                continue
            for row_index, wrapper in enumerate(rows):
                row = _unwrap(wrapper)
                row_receipt = {**receipt, 'row_index': row_index, 'row_range': _span(row)}
                if row.type != 'literal_value':
                    unknown.append({**row_receipt, 'reason': 'nonliteral_struct_row'})
                    continue
                values = _children(row)
                if all(value.type == 'keyed_element' for value in values):
                    columns = {text(_unwrap(value.child_by_field_name('key'))): _unwrap(value.child_by_field_name('value'))
                               for value in values}
                elif len(values) == len(fields) and all(value.type == 'literal_element' for value in values):
                    columns = {field: _unwrap(value) for field, value in zip(fields, values, strict=True)}
                else:
                    unknown.append({**row_receipt, 'reason': 'struct_row_field_shape_unresolved'})
                    continue
                problems = []
                for field in sorted(required):
                    if field not in columns:
                        problems.append({'reason': 'consumed_field_has_no_explicit_value', 'column': field})
                    elif not ground(columns[field]):
                        problems.append({'reason': 'consumed_field_is_not_ground_scalar', 'column': field,
                                         'value_range': _span(columns[field]), 'node_kind': columns[field].type})
                if problems:
                    unknown.extend({**row_receipt, **problem} for problem in problems)
                    continue
                environment, bound_uses = {}, []
                for use in uses:
                    field = use['column']
                    if use['role'] == 'callback_label':
                        bound_uses.append({**use, 'value_range': _span(columns[field]) if field in columns else None})
                        continue
                    if field not in columns or not ground(columns[field]):
                        continue
                    value = _span(columns[field])
                    environment[use['selector_range']] = value
                    bound_uses.append({**use, 'value_range': value})
                instances.append({'field_bindings': environment,
                    'receipt': {**row_receipt, 'fields': bound_uses},
                    'consumers': [use for use in bound_uses if use['role'] != 'callback_label']})
    return {'instances': instances, 'tables': tables, 'unknown': unknown}
