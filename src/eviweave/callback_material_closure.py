"""A source-only sidecar for existing Go callback_shared_input receipts.

Closed means the captured cell and callback carrier reach an actual syntactic
call argument. It does not prove registration semantics, callback activation,
instance identity through a factory, synchronization, or observation correctness.
The caller owns parsing and supplies the same tree/bindings as the relations.
Only literals, address/parenthesis wrappers and single-definition local aliases
carry callback values. Arbitrary call results and field aliases stop explicitly.
"""

from collections import defaultdict

from .program_bindings import FUNCTIONS


def callback_material_closure(raw, nodes, bindings, relations, occurrences):
    """Return shared range entities and one plan per supplied may-flow relation.

    All coordinates address this exact UTF-8 program projection. Mutable cells,
    individual read occurrences and callback activation frames remain distinct.
    Existing observation receipts retain their original static basis.
    """
    def span(node):
        return [node.start_byte, node.end_byte]

    def text(node):
        return raw[node.start_byte:node.end_byte].decode()

    def owner(node):
        while node is not None and node.type not in FUNCTIONS:
            node = node.parent
        return node

    def key(node, declaration=False):
        return bindings.key(text(node), node, declaration=declaration)

    def expressions(node):
        return list(node.named_children) if node.type == 'expression_list' else [node]

    by_range = defaultdict(list)
    writes, uses, field_writes = defaultdict(list), defaultdict(list), defaultdict(list)
    for node in nodes:
        by_range[tuple(span(node))].append(node)
        if node.type == 'identifier':
            uses[key(node)].append(node)
        if node.type in {'short_var_declaration', 'assignment_statement', 'var_spec'}:
            left = node.child_by_field_name('left') or node.child_by_field_name('name')
            if left is not None:
                for name in expressions(left):
                    if name.type == 'identifier':
                        writes[key(name, node.type != 'assignment_statement')].append(node)
                    elif name.type == 'selector_expression':
                        base, path = name, []
                        while base.type == 'selector_expression':
                            path.insert(0, text(base.child_by_field_name('field')))
                            base = base.child_by_field_name('operand')
                        if base.type == 'identifier':
                            field_writes[key(base)].append((path, node))

    def at(source_range, kind=None):
        return next(node for node in by_range[tuple(source_range)]
                    if kind is None or node.type == kind)

    entities = {}

    def entity(kind, node, **values):
        identity = f'{kind}:{node.start_byte}:{node.end_byte}'
        entities[identity] = {'kind': kind, 'range': span(node), **values}
        return identity

    loops = [node for node in nodes if node.type == 'for_statement']

    def placement(node):
        activation = owner(node)
        phases = []
        for loop in loops:
            if owner(loop) != activation:
                continue
            phase = ('before' if node.end_byte <= loop.start_byte else
                     'after' if node.start_byte >= loop.end_byte else 'inside')
            if phase == 'inside':
                for field in ('body', 'initializer', 'condition', 'update'):
                    part = loop.child_by_field_name(field)
                    if part is not None and part.start_byte <= node.start_byte and node.end_byte <= part.end_byte:
                        phase = field
                        break
            phases.append({'loop': entity('loop_region', loop), 'phase': phase})
        controls, parent = [], node.parent
        while parent is not None and parent != activation:
            if parent.type in {'if_statement', 'for_statement', 'expression_case',
                               'communication_case', 'select_statement'}:
                controls.append(entity('control_region', parent))
            parent = parent.parent
        return {'activation_range': None if activation is None else span(activation),
                'loops': phases, 'controls': controls}

    def assigned_names(call):
        parent = call.parent
        if parent.type == 'expression_list' and len(parent.named_children) == 1:
            parent = parent.parent
        if parent.type not in {'short_var_declaration', 'assignment_statement'}:
            return []
        right = parent.child_by_field_name('right')
        if right.start_byte != call.start_byte or right.end_byte != call.end_byte:
            return []
        return [{'binding': key(name, parent.type == 'short_var_declaration'),
                 'return_slot': number, 'range': span(name)}
                for number, name in enumerate(expressions(parent.child_by_field_name('left')))
                if name.type == 'identifier' and text(name) != '_']

    def carriers(callback):
        anchors, boundaries, pending, visited = [], [], [(callback, [], [])], set()
        while pending:
            node, path, flow = pending.pop()
            if node.id in visited:
                continue
            visited.add(node.id)
            parent = node.parent
            if parent.type == 'argument_list':
                call = parent.parent
                anchors.append({'call': entity('carrier_call', call),
                                'argument_range': span(node),
                                'argument_index': list(parent.named_children).index(node),
                                'callback_field_path': path, 'flow': flow,
                                'placement': placement(call),
                                'result_bindings': assigned_names(call)})
                continue
            if parent.type == 'keyed_element' and parent.child_by_field_name('value') == node:
                field = parent.child_by_field_name('key')
                pending.append((parent, [text(field), *path], flow))
                continue
            if parent.type in {'literal_element', 'literal_value', 'composite_literal',
                               'parenthesized_expression'} or (
                    parent.type == 'unary_expression' and text(parent).startswith('&')):
                pending.append((parent, path, flow))
                continue
            assignment = parent.parent if parent.type == 'expression_list' else parent
            if assignment.type in {'short_var_declaration', 'assignment_statement', 'var_spec'}:
                left = assignment.child_by_field_name('left') or assignment.child_by_field_name('name')
                right = assignment.child_by_field_name('right') or assignment.child_by_field_name('value')
                names = expressions(left)
                if (right is not None and span(right) == span(node) and len(names) == 1
                        and names[0].type == 'identifier' and text(names[0]) != '_'):
                    identity = key(names[0], assignment.type != 'assignment_statement')
                    definitions = writes[identity]
                    if len(definitions) == 1:
                        mutations = [write for fields, write in field_writes[identity]
                                     if write.start_byte > assignment.end_byte
                                     and (fields[:len(path)] == path or path[:len(fields)] == fields)]
                        if mutations:
                            boundaries.append({'reason': 'callback_carrier_field_is_written',
                                               'ranges': [span(write) for write in mutations]})
                            continue
                        step = {'binding': identity, 'definition': entity('carrier_definition', assignment)}
                        for use in uses[identity]:
                            if use.start_byte > assignment.end_byte and owner(use) == owner(assignment):
                                pending.append((use, path, [*flow, step]))
                        continue
                    boundaries.append({'reason': 'carrier_binding_has_multiple_writes',
                                       'range': span(assignment), 'binding': identity})
                    continue
            # _ = callback does not register or invoke its value.
            boundaries.append({'reason': 'no_supported_callback_value_flow',
                               'range': span(node), 'parent_type': parent.type})
        return anchors, boundaries

    occurrence_index = {tuple(row['range']): row for row in occurrences}
    carrier_cache, plans = {}, []
    for relation in relations:
        callback = at(relation['callback_range'], 'func_literal')
        if callback.id not in carrier_cache:
            carrier_cache[callback.id] = carriers(callback)
        anchors, frontiers = carrier_cache[callback.id]
        cell = at(relation['cell_range'], 'identifier')
        declaration = cell.parent
        while declaration.type not in {'var_spec', 'short_var_declaration', 'parameter_declaration'}:
            declaration = declaration.parent
        read = at(relation['read_range'])
        consumer = at(relation['consumer_range'], 'call_expression')
        parameter = at(relation['parameter_range'], 'identifier').parent
        observer_rows = occurrence_index[tuple(relation['consumer_range'])]['observations']
        observations = [{**row, 'entity': entity('observation', at(row['range'])),
                         'placement': placement(at(row['range']))} for row in observer_rows]
        function = consumer.child_by_field_name('function')
        receiver = function.child_by_field_name('operand') if function.type == 'selector_expression' else None
        receiver_binding = key(receiver) if receiver is not None and receiver.type == 'identifier' else None
        result_matches = [{'carrier_call': anchor['call'], 'return_slot': result['return_slot']}
                          for anchor in anchors for result in anchor['result_bindings']
                          if receiver_binding == result['binding']]
        plans.append({
            'relation': relation,
            'material_carrier_status': 'closed' if anchors else 'unknown',
            'scope': 'captured_cell_and_callback_carrier_only',
            'cell': entity('mutable_cell', cell, binding=key(cell, True), storage=relation['storage']),
            'cell_declaration': entity('cell_declaration', declaration),
            'callback': entity('callback', callback),
            'callback_parameter': entity('callback_parameter', parameter),
            'callback_field': entity('parameter_field', at(relation['field_range'])),
            'write': entity('callback_write', at(relation['write_range'])),
            'write_placement': placement(at(relation['write_range'])),
            'read_value': entity('read_occurrence', read, cell_binding=relation['cell'], snapshot_binding=None),
            'read_placement': placement(read),
            'consumer': entity('consumer_call', consumer),
            'consumer_placement': placement(consumer),
            'consumer_receiver_binding': receiver_binding,
            'carrier_result_receiver_matches': result_matches,
            'carriers': anchors, 'observations': observations,
            'unsupported_value_flow': frontiers,
            'unknown': ['production_callback_activation_not_analyzed',
                        'callback_write_to_read_temporal_order_not_established',
                        'other_captures_and_factory_instance_flow_not_closed']
                       + ([] if anchors else ['callback_value_not_connected_to_actual_call_argument']),
        })
    return {'entities': entities, 'plans': plans}
