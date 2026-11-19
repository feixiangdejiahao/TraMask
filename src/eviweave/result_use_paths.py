"""Explicit JS/TS result-use paths in one closed material text.

This optional representation adapter follows exact expressions, local declarations,
class heritage, member/index selection and await. A call input is a syntactic use,
not proof that the input affects its return. Function bodies supplied as values are
not expanded. Paths neither establish callback execution nor same-object effects.
"""
from collections import defaultdict, deque
from pathlib import PurePosixPath

from .anchors import _parser
from .directed_index import _aliases, _grammar
from .program_bindings import JavaScriptBindings
from .regions import _decode_literal


JAVASCRIPT = {'.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs'}
FUNCTIONS = JavaScriptBindings.FUNCTIONS
CONTROL = {'if_statement', 'for_statement', 'for_in_statement', 'while_statement',
           'switch_statement', 'try_statement'}
CALLS = {'call_expression', 'new_expression'}


def result_use_paths(program, analysis, *, root_occurrences):
    """Return occurrence-indexed use contexts and exact source receipts.

    ``root_occurrences`` explicitly bounds the requested contexts. Existing
    observer receipts admit assertion calls as context, never as new operation
    targets. A real use of an assertion's return may continue the source path.
    The input format is the existing program_profile
    contract. Unsupported syntax/languages stay explicit in ``unknown``. The
    algorithm does not read issue text, labels, other programs, or runtime data.

    Context identities retain nominal imported names. Unresolved free/callable
    references keep their source binding identity; this does not canonicalize
    globals or claim complete alpha/semantic equivalence. Source offsets on
    resolved binding edges remain receipts, not additional context identities.
    """
    if PurePosixPath(program['path']).suffix not in JAVASCRIPT:
        return {'contexts': {}, 'edges': [], 'nodes': [],
                'unknown': [{'reason': 'language_not_supported'}]}
    raw = program['text'].encode()
    root = _parser(_grammar(program['path'])).parse(raw).root_node
    if root.has_error:
        return {'contexts': {}, 'edges': [], 'nodes': [],
                'unknown': [{'reason': 'source_parse_error', 'range': (0, len(raw))}]}
    bindings = JavaScriptBindings(raw, root)
    nodes, pending = [], [root]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(reversed(node.named_children))
    at = {(node.start_byte, node.end_byte): node for node in nodes}
    aliases = _aliases([raw[n.start_byte:n.end_byte].decode() for n in nodes
                        if n.type == 'import_statement'])
    definitions, writes = defaultdict(list), defaultdict(list)
    member_writes = []
    unknown, unknown_keys = [], set()

    def text(node):
        return raw[node.start_byte:node.end_byte].decode()

    def span(node):
        return node.start_byte, node.end_byte

    def children(node):
        return [child for child in node.named_children if child.type != 'comment']

    def member_key(node):
        if node.type in {'property_identifier', 'shorthand_property_identifier',
                         'shorthand_property_identifier_pattern'}:
            return text(node)
        if node.type == 'number' and text(node).isdecimal():
            return str(int(text(node)))
        if node.type == 'string':
            value, _, _, reason = _decode_literal(raw, node, PurePosixPath(program['path']).suffix)
            if reason is None:
                return value.decode()
        unresolved(node, 'static_member_key_not_supported')
        return None

    def unresolved(node, reason, **evidence):
        key = span(node), reason, repr(evidence)
        if key not in unknown_keys:
            unknown_keys.add(key)
            unknown.append({'range': span(node), 'reason': reason, **evidence})

    def scope(node):
        while node is not None:
            if node.type in FUNCTIONS:
                return node.type, *span(node)
            node = node.parent
        return None, 0, len(raw)

    def controlled(node):
        node = node.parent
        while node is not None and node.type not in FUNCTIONS:
            if node.type in CONTROL:
                return True
            node = node.parent
        return False

    def declare(pattern, path, source, statement):
        if pattern.type in {'identifier', 'shorthand_property_identifier_pattern'}:
            key = bindings.key(text(pattern), statement, declaration=True)
            definitions[key].append((statement, source, path))
        elif pattern.type == 'object_pattern':
            for child in children(pattern):
                if child.type == 'shorthand_property_identifier_pattern':
                    declare(child, path + (('field', text(child)),), source, statement)
                elif child.type == 'pair_pattern':
                    key, value = child.child_by_field_name('key'), child.child_by_field_name('value')
                    if key.type not in {'property_identifier', 'string', 'number'}:
                        unresolved(child, 'computed_destructuring_key')
                    else:
                        selector = member_key(key)
                        if selector is not None:
                            declare(value, path + (('field', selector),), source, statement)
                else:
                    unresolved(child, 'destructuring_default_or_rest')
        elif pattern.type == 'array_pattern':
            index = 0
            for child in pattern.children:
                if child.type == ',':
                    index += 1
                elif child.is_named and child.type != 'comment':
                    declare(child, path + (('index', str(index)),), source, statement)
        else:
            unresolved(pattern, 'binding_pattern_not_supported')

    def written_members(pattern):
        if pattern.type in {'member_expression', 'subscript_expression'}:
            return [pattern]
        if pattern.type == 'pair_pattern':
            return written_members(pattern.child_by_field_name('value'))
        if pattern.type in {'assignment_pattern', 'object_assignment_pattern'}:
            return written_members(pattern.child_by_field_name('left'))
        if pattern.type in {'array_pattern', 'object_pattern', 'rest_pattern', 'parenthesized_expression'}:
            return [member for child in children(pattern) for member in written_members(child)]
        return []

    for node in nodes:
        if node.type == 'variable_declarator':
            left, right = node.child_by_field_name('name'), node.child_by_field_name('value')
            if right is not None:
                declare(left, (), right, node)
        elif node.type == 'class_declaration':
            heritage = next((child for child in node.named_children if child.type == 'class_heritage'), None)
            if heritage is not None:
                extends = next((child for child in heritage.named_children if child.type == 'extends_clause'), None)
                # TS separates extends/implements; the JS grammar may expose
                # the base expression directly after the extends token.
                if extends is not None:
                    base = extends.child_by_field_name('value')
                elif any(child.type == 'extends' for child in heritage.children):
                    base, = heritage.named_children
                else:
                    continue  # An implements clause has no runtime producer.
                name = node.child_by_field_name('name')
                definitions[bindings.key(text(name), node, declaration=True)].append(
                    (node, base, (('class_derived',),)))
        elif node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
            left = node.child_by_field_name('left') or node.child_by_field_name('argument')
            if left is not None:
                for key in bindings.written_keys(left):
                    writes[key].append(node.end_byte)
                member_writes.extend((node.end_byte, member, node) for member in written_members(left))
        elif node.type == 'unary_expression' and node.child_by_field_name('operator').type == 'delete':
            member_writes.extend((node.end_byte, member, node)
                                 for member in written_members(node.child_by_field_name('argument')))
        elif node.type == 'for_in_statement':
            # Iteration writes occur before each body, after the iterable was
            # evaluated. let/const bind a separate loop variable via Bindings.
            for key in bindings.written_keys(node.child_by_field_name('left')):
                writes[key].append(node.child_by_field_name('body').start_byte)
            member_writes.extend((node.child_by_field_name('body').start_byte, member, node)
                                 for member in written_members(node.child_by_field_name('left')))

    calls = [{'api': row['api'], 'range': tuple(row['range']), 'scope': tuple(row['scope']),
              'inputs': row['input_expressions'], 'occurrence': i, 'observer': False}
             for i, row in enumerate(analysis['occurrences'])]
    call_at = {call['range']: i for i, call in enumerate(calls)}
    observer_spans = {tuple(observation['range'])
                      for occurrence in analysis['occurrences']
                      for observation in occurrence['observations']
                      if observation['kind'] in {'observer_call', 'historical_predicate'}}
    for location in sorted(observer_spans - call_at.keys()):
        node = at[location]
        if node.type not in CALLS:
            continue
        function = node.child_by_field_name('function') or node.child_by_field_name('constructor')
        inputs = []
        receiver = function.child_by_field_name('object') if function.type == 'member_expression' else None
        if receiver is not None:
            inputs.append({'slot': 'receiver', 'range': span(receiver)})
        elif function.type in {'identifier', 'call_expression', 'parenthesized_expression'}:
            inputs.append({'slot': 'callable', 'range': span(function)})
        arguments = node.child_by_field_name('arguments')
        if arguments is not None:
            inputs.extend({'slot': 'arg' + str(i), 'range': span(value)}
                          for i, value in enumerate(child for child in arguments.named_children if child.type != 'comment'))
        call_at[location] = len(calls)
        calls.append({'api': text(function), 'range': location, 'scope': scope(node),
                      'inputs': inputs, 'occurrence': None, 'observer': True})

    call_count = len(calls)
    cache, aggregate_nodes, aggregate_members = {}, {}, {}
    edges = []

    def emit(producer, consumer, slot, path, declarations, input_range):
        if producer == consumer:
            return
        if calls[producer]['scope'] != calls[consumer]['scope']:
            unresolved(at[input_range], 'cross_callable_scope_not_proven')
            return
        edges.append({'producer': producer, 'consumer': consumer, 'slot': slot,
                      'path': path, 'receipt': {'program': program['id'],
                          'producer_range': calls[producer]['range'], 'consumer_range': calls[consumer]['range'],
                          'input_range': input_range, 'declarations': declarations,
                          'basis': 'explicit_source_use', 'execution': 'not_proven',
                          'argument_to_return_influence': 'not_proven'}})

    def members(node):
        """Static literal slots, including array holes; no spread evaluation."""
        location = span(node)
        if location in aggregate_members:
            return aggregate_members[location]
        result, descriptor = [], None
        if node.type == 'object':
            keys = set()
            for child in children(node):
                if child.type == 'pair':
                    key = member_key(child.child_by_field_name('key'))
                    value = child.child_by_field_name('value')
                elif child.type == 'shorthand_property_identifier':
                    key, value = text(child), child
                else:
                    unresolved(child, 'object_member_not_supported')
                    aggregate_members[location] = None
                    return None
                if key is None or key in keys:
                    if key in keys:
                        unresolved(child, 'duplicate_object_member')
                    aggregate_members[location] = None
                    return None
                keys.add(key)
                result.append((('field', key), value))
            descriptor = 'object', tuple(slot for slot, _ in result)
        else:
            index, last = 0, '['
            for child in node.children:
                if child.type in {'comment', '[', ']'}:
                    continue
                last = child.type
                if child.type == ',':
                    index += 1
                elif child.is_named:
                    if child.type == 'spread_element':
                        unresolved(child, 'array_spread_not_supported')
                        aggregate_members[location] = None
                        return None
                    result.append((('index', str(index)), child))
            length = index + (last not in {'[', ','})
            descriptor = 'array', length, tuple(slot for slot, _ in result)
        aggregate_members[location] = result, descriptor
        return result, descriptor

    def definition(node, use):
        binding = bindings.key(text(node), node)
        eligible = [row for row in definitions[binding] if row[0].end_byte <= use.start_byte]
        if len(eligible) != 1:
            return None
        statement, source, path = eligible[0]
        if controlled(statement) or any(statement.end_byte <= pos < use.start_byte for pos in writes[binding]):
            unresolved(node, 'controlled_or_reassigned_definition')
            return None
        return statement, source, path, binding

    def selection(node):
        member = node.child_by_field_name('property') or node.child_by_field_name('index')
        if node.type == 'subscript_expression' and member.type not in {'string', 'number'}:
            unresolved(node, 'computed_member_not_constant')
            return None
        key = member_key(member)
        if key is not None:
            return 'field' if node.type == 'member_expression' else 'index', key
        return None

    literal_writes = defaultdict(list)

    def changed_literal(node, read_at, wanted=None):
        changed = [location for key, position, location in literal_writes[span(node)]
                   if position <= read_at and (wanted is None or key is None or key == wanted)]
        if changed:
            unresolved(node, 'literal_member_written', read_offset=read_at,
                       member=wanted, write_ranges=tuple(changed))
        return bool(changed)

    def literal_origin(node, use, selections=(), seen=()):
        """Identify only local literal objects, including aliases captured earlier.

        Each selector carries its own read position: a captured field value is
        read at its declaration, while a later selection on an object alias is
        read at the use. Calls and other object sources remain opaque.
        """
        location = span(node)
        if location in seen:
            return None
        seen = seen + (location,)
        if node.type in {'identifier', 'shorthand_property_identifier'}:
            resolved = definition(node, use)
            if resolved is not None:
                statement, source, path, _ = resolved
                if not path or path[0][0] != 'class_derived':
                    captured = tuple((*part, statement.start_byte) for part in path)
                    return literal_origin(source, statement, captured + selections, seen)
        elif node.type in {'parenthesized_expression', 'as_expression', 'non_null_expression'}:
            return literal_origin(children(node)[0], use, selections, seen)
        elif node.type in {'member_expression', 'subscript_expression'}:
            selected = selection(node)
            if selected is not None:
                return literal_origin(node.child_by_field_name('object'), use,
                                      ((*selected, use.start_byte),) + selections, seen)
        elif node.type in {'object', 'array'}:
            if not selections:
                return node, use
            supplied = members(node)
            if supplied is not None:
                _, wanted, read_at = selections[0]
                if not changed_literal(node, read_at, wanted):
                    for (_, key), value in supplied[0]:
                        if key == wanted:
                            return literal_origin(value, use, selections[1:], seen)
        return None

    # Resolve each explicit member write to one local literal object. Processing
    # in source order lets a prior write invalidate a later nested selection;
    # it never treats the assigned RHS as a new inferred object version.
    for position, member, statement in sorted(member_writes, key=lambda row: row[0]):
        origin = literal_origin(member.child_by_field_name('object'), member)
        if origin is not None:
            selected = selection(member)
            literal_writes[span(origin[0])].append(
                (selected[1] if selected is not None else None, position, span(statement)))

    unchanged_cache = {}

    def aggregate_unchanged(node, use, read_at, seen=()):
        """A whole literal view includes its known nested literal objects.

        Memoization follows shared objects once per read, without expanding
        repeated aggregate aliases into leaf paths.
        """
        key = span(node), span(use), read_at
        if key in unchanged_cache:
            return unchanged_cache[key]
        if span(node) in seen:
            return True
        unchanged = not changed_literal(node, read_at)
        supplied = members(node)
        if supplied is not None:
            for _, value in supplied[0]:
                origin = literal_origin(value, use)
                if origin is not None:
                    unchanged = aggregate_unchanged(*origin, read_at, seen + (span(node),)) and unchanged
        unchanged_cache[key] = unchanged
        return unchanged

    def providers(node, use, selections=(), seen=(), *, read_at=None):
        if read_at is None:
            read_at = use.start_byte
        location = span(node)
        if location in call_at:
            return [(call_at[location], tuple(part[:2] for part in selections), ())]
        key = location, span(use), selections, read_at
        if key in cache:
            return cache[key]
        if location in seen:
            unresolved(node, 'cyclic_definition')
            return []
        answer = []
        if node.type in {'identifier', 'type_identifier', 'shorthand_property_identifier'}:
            resolved = definition(node, use)
            if resolved is not None:
                statement, source, path, binding = resolved
                receipt = {'kind': 'declaration_use', 'definition_range': span(statement),
                           'use_range': location, 'binding': binding, 'selection': path}
                if path and path[0][0] == 'class_derived':
                    supplied = [(producer, transforms + path + tuple(part[:2] for part in selections), receipts)
                                for producer, transforms, receipts in
                                providers(source, statement, seen=seen + (location,), read_at=read_at)]
                else:
                    captured = tuple((*part, statement.start_byte) for part in path)
                    supplied = providers(source, statement, captured + selections, seen + (location,), read_at=read_at)
                answer = [(producer, transforms, receipts + (receipt,))
                          for producer, transforms, receipts in supplied]
        elif node.type in {'parenthesized_expression', 'as_expression', 'non_null_expression'}:
            answer = providers(children(node)[0], use, selections, seen + (location,), read_at=read_at)
        elif node.type == 'await_expression':
            child = children(node)[0]
            answer = [(producer, transforms + ((node.type,),) + tuple(part[:2] for part in selections), receipts)
                      for producer, transforms, receipts in
                      providers(child, use, seen=seen + (location,), read_at=read_at)]
        elif node.type in {'member_expression', 'subscript_expression'}:
            selected = selection(node)
            if selected is not None:
                answer = providers(node.child_by_field_name('object'), use,
                                   ((*selected, use.start_byte),) + selections, seen + (location,), read_at=read_at)
        elif node.type in FUNCTIONS:
            unresolved(node, 'function_value_body_not_invoked')
        elif node.type in {'object', 'array'}:
            supplied = members(node)
            if supplied is not None:
                values, descriptor = supplied
                if selections:
                    _, wanted, selected_at = selections[0]
                    selected = [] if changed_literal(node, selected_at, wanted) else [
                        value for (_, member), value in values if member == wanted]
                    for value in selected:
                        answer.extend((producer, (('literal_selection', node.type, wanted),) + transforms, receipts)
                                      for producer, transforms, receipts in
                                      providers(value, use, selections[1:], seen + (location,), read_at=read_at))
                elif aggregate_unchanged(node, use, read_at):
                    if location not in aggregate_nodes:
                        aggregate_nodes[location] = len(calls)
                        calls.append({'api': None, 'range': location, 'scope': scope(node),
                                      'occurrence': None, 'observer': False,
                                      'kind': 'aggregate', 'descriptor': descriptor})
                        for slot, value in values:
                            for producer, path, declarations in providers(value, use, seen=seen + (location,), read_at=read_at):
                                emit(producer, aggregate_nodes[location], slot, path, declarations, span(value))
                    answer = [(aggregate_nodes[location], (), ())]
        cache[key] = answer
        return answer

    for consumer in range(call_count):
        call = calls[consumer]
        for expression in call['inputs']:
            node = at[tuple(expression['range'])]
            for producer, path, declarations in providers(node, node):
                emit(producer, consumer, expression['slot'], path, declarations, tuple(expression['range']))
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for edge_id, edge in enumerate(edges):
        incoming[edge['consumer']].append(edge)
        outgoing[edge['producer']].append(edge_id)

    def reference(node):
        name = text(node)
        if node.type in {'identifier', 'type_identifier'}:
            if name in aliases and not bindings.bound(name, node):
                return 'imported', aliases[name]
            return 'source_reference', program['id'], bindings.key(name, node)
        if node.type == 'member_expression':
            return 'member', reference(node.child_by_field_name('object')), text(node.child_by_field_name('property'))
        # Keep opaque callable syntax source-owned; never expand an IIFE/helper.
        return 'source_callable', program['id'], node.type, span(node)

    def label(index, reachable):
        call = calls[index]
        boundary = tuple((edge['slot'], edge['path'],
                          ('external_source', program['id'], calls[edge['producer']]['api'],
                           calls[edge['producer']]['range']))
                         for edge in incoming[index] if edge['producer'] not in reachable)
        if index >= call_count:
            return 'aggregate', call['descriptor'], boundary
        node = at[call['range']]
        function = node.child_by_field_name('function') or node.child_by_field_name('constructor')
        slots = {edge['slot'] for edge in incoming[index] if edge['producer'] in reachable}
        if 'callable' in slots:
            callee = ('input_callable',)
        elif function.type == 'member_expression':
            receiver = ('input_receiver',) if 'receiver' in slots else reference(function.child_by_field_name('object'))
            callee = 'method', receiver, text(function.child_by_field_name('property'))
        else:
            callee = reference(function)
        return 'observer' if call['observer'] else 'operation', node.type, callee, boundary

    contexts = {}
    for start in root_occurrences:
        reachable, pending, used = {start}, deque([start]), []
        while pending:
            for edge_id in outgoing[pending.popleft()]:
                edge = edges[edge_id]
                used.append(edge_id)
                if edge['consumer'] not in reachable:
                    reachable.add(edge['consumer'])
                    pending.append(edge['consumer'])
        if not used:
            continue
        ordered = sorted(reachable, key=lambda index: calls[index]['range'])
        number = {index: i for i, index in enumerate(ordered)}
        shape = ('result_use_context', number[start], tuple(label(index, reachable) for index in ordered),
                 tuple(sorted(((number[edges[i]['producer']], number[edges[i]['consumer']],
                                edges[i]['slot'], edges[i]['path']) for i in used), key=repr)))
        contexts[start] = {'shape': shape, 'receipt': {'program': program['id'],
            'root_range': calls[start]['range'], 'root_occurrence': start,
            'node_ids': tuple(ordered), 'edge_ids': tuple(used),
            'basis': 'explicit_source_use_context', 'execution': 'not_proven'}}
    return {'contexts': contexts, 'edges': edges, 'unknown': unknown,
            'nodes': [{key: value for key, value in call.items() if key != 'inputs'} for call in calls]}


def project_result_use_ports(programs, analyses, projection, *, root_context, downstream_ports):
    """Two independent representation factors on the supplied projection.

    ``root_context`` retains the explicit use graph on an existing operation
    root's result. ``downstream_ports`` maps a reached concrete operation to
    that same root's result port. No operation names become new targets, no
    candidate pairs are added, and observers are never independent join keys.
    The first experiment supports direct operation roots; inherited provider,
    field and option roots remain unchanged rather than borrowing their names.

    Grouped rows are copied at exact occurrence ranges before new links are
    attached. Existing input facts stay unchanged: this is not a repair of
    grouped input profiles or an executed/complete behavioral equivalence.
    """
    if not (root_context or downstream_ports):
        return {'projection': projection, 'receipts': []}
    if projection['lexical_targets']:
        raise ValueError('Result-use paths require source-backed operation roots')

    def has_root(operations):
        return any(api in row['targets'] and not row['target_bindings'].get(api)
                   for api, rows in operations.items() for row in rows)

    if not any(PurePosixPath(program['path']).suffix in JAVASCRIPT for program in programs):
        return {'projection': projection, 'receipts': [
            {'program': program['id'], **result_use_paths(program, analysis, root_occurrences=())}
            for program, analysis, operations in zip(programs, analyses, projection['programs'], strict=True)
            if has_root(operations)]}

    # Projection construction / restore_projection already owns tuple parsing.
    signatures = {row['ports']: row['signature']
                  for operations in projection['programs'] for rows in operations.values() for row in rows}
    next_signature = max(signatures.values(), default=-1) + 1
    projected, receipts = [], []
    for program, analysis, operations in zip(programs, analyses, projection['programs'], strict=True):
        if not has_root(operations):
            projected.append(operations)
            continue
        if PurePosixPath(program['path']).suffix not in JAVASCRIPT:
            receipts.append({'program': program['id'],
                             **result_use_paths(program, analysis, root_occurrences=())})
            projected.append(operations)
            continue
        occurrence_at = {(o['api'], o['profile'], tuple(o['range'])): i
                         for i, o in enumerate(analysis['occurrences'])}
        rows_at, copied, roots = defaultdict(list), {}, []
        for api, rows in operations.items():
            copied[api] = []
            for row in rows:
                for location in row['receipt']['operation_ranges']:
                    occurrence = occurrence_at.get((api, row['profile'], tuple(location)))
                    new = {**row, 'targets': set(row['targets']),
                           'ports': {slot: set(atoms) for slot, atoms in row['ports']},
                           'target_bindings': {target: list(bindings) for target, bindings in row['target_bindings'].items()},
                           'receipt': {**row['receipt'], 'operation_ranges': (tuple(location),)}}
                    copied[api].append(new)
                    if occurrence is not None:
                        rows_at[occurrence].append(new)
                        if api in row['targets'] and not row['target_bindings'].get(api):
                            roots.append((occurrence, api, new))
        uses = result_use_paths(program, analysis,
                                root_occurrences=sorted({start for start, _, _ in roots}))
        receipts.append({'program': program['id'], **uses})
        for start, target, row in roots:
            context = uses['contexts'].get(start)
            if context is None:
                continue
            if root_context:
                row['ports'].setdefault('result', set()).add(context['shape'])
                row['receipt']['result_use_context'] = context['receipt']
            if not downstream_ports:
                continue
            # One shortest explicit source receipt is sufficient for ownership;
            # the complete shared graph remains in the context receipt.
            adjacency = defaultdict(list)
            for edge_id in context['receipt']['edge_ids']:
                adjacency[uses['edges'][edge_id]['producer']].append(edge_id)
            paths, pending = {start: ()}, deque([start])
            while pending:
                producer = pending.popleft()
                for edge_id in adjacency[producer]:
                    edge = uses['edges'][edge_id]
                    consumer = edge['consumer']
                    if consumer not in paths:
                        paths[consumer] = (*paths[producer], edge_id)
                        pending.append(consumer)
            for consumer, path in paths.items():
                if consumer == start or uses['nodes'][consumer]['observer']:
                    continue
                for destination in rows_at[consumer]:
                    # An occurrence of the public operation keeps its own
                    # input/result roles; an earlier same-API call must not
                    # remap all of them to result. Its use path is still kept.
                    if destination['api'] == target:
                        continue
                    destination['targets'].add(target)
                    destination['target_bindings'].setdefault(target, []).append({
                        'root_port': 'result', 'basis': 'typed_result_path',
                        'source_api': destination['api'], 'target': target,
                        'target_profile': row['profile'],
                        'target_ranges': row['receipt']['operation_ranges'],
                        'provider_ranges': ((destination['api'], *uses['nodes'][consumer]['range']),),
                        'program': program['id'], 'path_edge_ids': path, 'execution': 'not_proven'})
        for rows in copied.values():
            for row in rows:
                row['ports'] = tuple((slot, tuple(sorted(atoms, key=repr))) for slot, atoms in sorted(row['ports'].items()))
                row['targets'] = tuple(sorted(row['targets'], key=repr))
                signature = row['ports']
                if signature not in signatures:
                    signatures[signature] = next_signature
                    next_signature += 1
                row['signature'] = signatures[signature]
                row['receipt']['target_port_bindings'] = [binding
                    for bindings in row['target_bindings'].values() for binding in bindings]
        projected.append(copied)
    return {'projection': {**projection, 'programs': projected, 'port_signatures': len(signatures)},
            'receipts': receipts}
