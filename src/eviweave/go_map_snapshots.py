"""Sequential Go map-key source values at named, original read positions.

A strong static-key write can recover that key after unknown initial contents
or an earlier call. This is conditional on reaching the read: it proves neither
callback activation nor runtime values, reachability or cross-goroutine order.
"""
from .program_bindings import GoBindings
from .regions import _decode_literal


FUNCTIONS = {'function_declaration', 'method_declaration', 'func_literal'}
CONTROL = {'if_statement', 'for_statement', 'expression_switch_statement',
           'type_switch_statement', 'select_statement'}
ASSIGNMENTS = {'var_spec', 'short_var_declaration', 'assignment_statement'}


def _nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _span(node):
    return node.start_byte, node.end_byte


def _children(node):
    return [child for child in node.named_children if child.type != 'comment']


def _unwrap(node):
    while node is not None and node.type in {'expression_list', 'literal_element', 'parenthesized_expression'} and len(_children(node)) == 1:
        node = _children(node)[0]
    return node


def _owner(node):
    while node is not None and node.type not in FUNCTIONS:
        node = node.parent
    return node


def _root_name(node):
    node = _unwrap(node)
    if node.type == 'identifier':
        return node
    if node.type in {'index_expression', 'selector_expression'}:
        return _root_name(node.child_by_field_name('operand'))
    return None


def _key(raw, node):
    node = _unwrap(node)
    if node.type in {'interpreted_string_literal', 'raw_string_literal'}:
        decoded, _, _, reason = _decode_literal(raw, node, '.go')
        return (None, reason) if reason else (('string_bytes', decoded.hex()), None)
    if node.type in {'true', 'false'}:
        return (('boolean', node.type == 'true'), None)
    if node.type == 'int_literal':
        spelling = raw[node.start_byte:node.end_byte].decode().replace('_', '')
        base = 8 if len(spelling) > 1 and spelling[0] == '0' and spelling[1].isdigit() else 0
        return ('integer', int(spelling, base)), None
    return None, 'key_is_not_a_supported_literal'


def map_snapshots(raw, root, reads):
    """Snapshot each supplied map-variable identifier span in this parsed tree.

    Entries retain the last explicit value even when it is no longer known to
    be current. Call effects invalidate contents; exact straight-line writes
    kill earlier content uncertainty for their key. Aliases, captures and
    address escapes remain explicit ownership boundaries, not alias recovery.
    The caller supplies actual read sites and owns the Go parsing boundary.
    """
    if root.has_error:
        return {'snapshots': [], 'unknown': [{'reason': 'go_source_parse_error', 'range': _span(root)}]}
    nodes = list(_nodes(root))
    located = {_span(node): node for node in nodes}
    bindings = GoBindings(raw, root)
    text = lambda node: raw[node.start_byte:node.end_byte].decode()
    assignments = []
    for node in nodes:
        if node.type in ASSIGNMENTS:
            left = node.child_by_field_name('left')
            lhs = node.children_by_field_name('name') if left is None else _children(left)
            right = node.child_by_field_name('right') or node.child_by_field_name('value')
            values = [] if right is None else _children(right) if right.type == 'expression_list' else [right]
            operator = '=' if left is None or right is None else raw[left.end_byte:right.start_byte].decode().strip()
            assignments.append((node, lhs, values, node.type != 'assignment_statement', operator))
        elif node.type in {'inc_statement', 'dec_statement'}:
            assignments.append((node, _children(node), [], False, 'increment_or_decrement'))
    declared_nodes = {target.id for _, lhs, _, declared, _ in assignments if declared
                      for target in lhs if target.type == 'identifier'}
    parameter_keys = {bindings.key(text(name), name, declaration=True)
                      for node in nodes if node.type == 'parameter_declaration'
                      for name in node.children_by_field_name('name')}
    snapshots, cache = [], {}

    def model(name, identity, owner):
        definitions = [(node, value) for node, lhs, values, declared, _ in assignments
            for slot, target in enumerate(lhs) if declared and target.type == 'identifier'
            and bindings.key(text(target), target, declaration=True) == identity
            and identity not in parameter_keys
            for value in ([values[slot]] if len(values) == len(lhs) else [None])]
        definition, initializer = definitions[0] if len(definitions) == 1 else (None, None)
        initial, initial_unknown, ownership_unknown, events, handled = {}, [], [], [], set()
        ownership_unknown.extend({'reason': 'unmodeled_goto_control', 'range': _span(node)}
                                 for node in nodes if node.type == 'goto_statement' and _owner(node) == owner)
        if ((definition is not None and _owner(definition) != owner)
                or definition is None and owner is not None and identity[:3] != (owner.type, owner.start_byte, owner.end_byte)):
            ownership_unknown.append({'reason': 'map_binding_outside_read_callable',
                                      'definition_range': None if definition is None else _span(definition)})
        if (initializer is not None and _owner(definition) == owner
                and initializer.type == 'composite_literal'
                and initializer.child_by_field_name('type').type == 'map_type'):
            for element in _children(initializer.child_by_field_name('body')):
                key, reason = _key(raw, element.child_by_field_name('key'))
                if reason:
                    initial_unknown.append({'reason': reason, 'range': _span(element)})
                else:
                    initial[key] = {'value_range': _span(_unwrap(element.child_by_field_name('value'))),
                                    'assignment_range': _span(definition), 'key_range': _span(_unwrap(element.child_by_field_name('key'))),
                                    'basis': 'initial_map_literal'}
        else:
            initial_unknown.append({'reason': 'initial_contents_not_established',
                                    'initializer_range': None if initializer is None else _span(initializer)})

        def context(node):
            found = []
            parent = node.parent
            while parent is not None and parent != owner:
                if parent.type in CONTROL | {'go_statement', 'defer_statement'}:
                    found.append({'kind': parent.type, 'range': _span(parent)})
                parent = parent.parent
            return found

        for node, lhs, values, declared, operator in assignments:
            if node == definition or _owner(node) != owner:
                continue
            for slot, target in enumerate(lhs):
                base = _root_name(target)
                if base is None or bindings.key(text(base), base, declaration=declared and target.type == 'identifier') != identity:
                    continue
                handled.add(base.id)
                if target.type == 'identifier':
                    events.append({'effect': 'ownership_unknown', 'reason': 'whole_map_redefined', 'range': _span(node)})
                    for value in values:
                        if value.type == 'identifier' and bindings.key(text(value), value) == identity:
                            handled.add(value.id)
                    continue
                top = target
                while top.type in {'index_expression', 'selector_expression'} and top.child_by_field_name('operand') != base:
                    top = top.child_by_field_name('operand')
                if top.type != 'index_expression':
                    events.append({'effect': 'unknown_all', 'reason': 'map_mutation_target_unresolved', 'range': _span(node)})
                    continue
                key, reason = _key(raw, top.child_by_field_name('index'))
                controls = context(node)
                value = values[slot] if len(values) == len(lhs) else None
                event = {'key': key, 'key_range': _span(top.child_by_field_name('index')),
                         'range': _span(node), 'contexts': controls,
                         'value_range': None if value is None else _span(value)}
                if reason or controls or top != target or operator != '=' or value is None:
                    event.update(effect='unknown_all' if key is None else 'unknown_key',
                        reason=reason or ('controlled_map_write' if controls else 'map_write_value_not_direct'))
                else:
                    event.update(effect='write', reason='explicit_key_write',
                                 value_range=_span(value), basis='last_explicit_key_write')
                events.append(event)
        for node in nodes:
            if (node.type != 'identifier' or text(node) != name or node.id in handled
                    or node.id in declared_nodes or bindings.key(name, node) != identity):
                continue
            if definition is not None and definition.start_byte <= node.start_byte < definition.end_byte:
                continue
            if _owner(node) != owner:
                captured = _owner(node)
                if captured is not None and owner is not None and owner.start_byte <= captured.start_byte < captured.end_byte <= owner.end_byte:
                    events.append({'effect': 'ownership_unknown', 'reason': 'map_captured_in_callable', 'range': _span(captured)})
                continue
            parent = node.parent
            while parent.type == 'parenthesized_expression':
                parent = parent.parent
            if parent.type == 'index_expression' and parent.child_by_field_name('operand') == node:
                continue
            if parent.type == 'range_clause' and _unwrap(parent.child_by_field_name('right')) == node:
                continue
            cursor, call = parent, None
            while cursor is not None and _owner(cursor) == owner:
                if cursor.type == 'call_expression':
                    call = cursor
                    break
                if cursor.type in ASSIGNMENTS | {'return_statement', 'composite_literal', 'unary_expression'}:
                    break
                cursor = cursor.parent
            if call is not None:
                controls = context(call)
                concurrent = any(item['kind'] in {'go_statement', 'defer_statement'} for item in controls)
                events.append({'effect': 'ownership_unknown' if concurrent else 'unknown_all',
                    'reason': 'nonsequential_map_call' if concurrent else 'map_call_effect_unknown',
                    'range': _span(call), 'contexts': controls})
            else:
                events.append({'effect': 'ownership_unknown', 'reason': 'map_alias_or_escape',
                               'range': _span(parent), 'use_range': _span(node), 'parent_type': parent.type})
        unique = {(event['effect'], event['reason'], event['range'], event.get('key')): event for event in events}
        return {'definition_range': None if definition is None else _span(definition),
                'initial': initial, 'initial_unknown': initial_unknown, 'ownership_unknown': ownership_unknown,
                'events': sorted(unique.values(), key=lambda event: (event['range'][1], event['range'][0]))}

    for read_range in reads:
        read = located[tuple(read_range)]
        name, owner = text(read), _owner(read)
        identity = bindings.key(name, read)
        cache_key = identity, None if owner is None else _span(owner)
        if cache_key not in cache:
            cache[cache_key] = model(name, identity, owner)
        data = cache[cache_key]
        state = {key: {'last_explicit': value, 'known': not data['initial_unknown'],
                       'unknown': list(data['initial_unknown'])}
                 for key, value in data['initial'].items()}
        unknown_contents, ownership, history = list(data['initial_unknown']), list(data['ownership_unknown']), []
        for event in data['events']:
            if event['range'][1] > read.start_byte:
                continue
            history.append(event)
            effect = event['effect']
            if effect == 'write':
                state[event['key']] = {'known': True, 'unknown': [], 'last_explicit': {
                    'value_range': event['value_range'], 'assignment_range': event['range'],
                    'key_range': event['key_range'], 'basis': event['basis']}}
            elif effect == 'unknown_key':
                entry = state.setdefault(event['key'], {'last_explicit': None, 'known': False, 'unknown': []})
                entry['known'] = False
                entry['unknown'].append(event)
            else:
                (ownership if effect == 'ownership_unknown' else unknown_contents).append(event)
                for entry in state.values():
                    entry['known'] = False
                    entry['unknown'].append(event)
        parent = read.parent
        requested_key, read_unknown = None, []
        loop_unknown = []
        ancestor = parent
        while ancestor is not None and ancestor != owner:
            if ancestor.type == 'for_statement':
                begin, end = _span(ancestor)
                definition = data['definition_range']
                fresh_inside = definition is not None and begin <= definition[0] < definition[1] <= end
                effects = [event for event in data['events']
                           if begin <= event['range'][0] < event['range'][1] <= end]
                if effects and not fresh_inside:
                    loop_unknown.append({'reason': 'loop_backedge_map_effect', 'loop_range': _span(ancestor),
                                         'effects': effects})
            ancestor = ancestor.parent
        read_unknown.extend(loop_unknown)
        if parent.type == 'index_expression' and parent.child_by_field_name('operand') == read:
            requested_key, reason = _key(raw, parent.child_by_field_name('index'))
            if reason:
                read_unknown.append({'reason': reason, 'range': _span(parent)})
            elif requested_key not in state:
                state[requested_key] = {'known': not unknown_contents, 'last_explicit': None,
                                        'unknown': list(unknown_contents)}
        entries = []
        for key, entry in sorted(state.items(), key=lambda item: repr(item[0])):
            known = entry['known'] and not ownership and not loop_unknown
            source = entry['last_explicit']
            entries.append({'key': key, 'known': known, 'present': source is not None if known else None,
                'source_value_range': source['value_range'] if known and source is not None else None,
                'last_explicit': source, 'unknown': entry['unknown'] + ownership + loop_unknown,
                'assignment_to_read': None if source is None else {
                    'assignment_range': source['assignment_range'], 'read_range': _span(read)}})
        snapshots.append({'name': name, 'binding': identity, 'read_range': _span(read),
            'access_range': _span(parent) if parent.type == 'index_expression' else _span(read),
            'requested_key': requested_key, 'read_unknown': read_unknown,
            'definition_range': data['definition_range'], 'entries': entries,
            'initial_entries': [{'key': key, **source} for key, source in sorted(data['initial'].items(), key=lambda item: repr(item[0]))],
            'unknown_contents': unknown_contents, 'ownership_unknown': ownership, 'history': history,
            'closed': not unknown_contents and not ownership and not read_unknown and all(entry['known'] for entry in entries),
            'scope': 'sequential_source_point_not_callback_or_runtime_proof'})
    return {'snapshots': snapshots, 'unknown': []}
