"""Source-proven local relations used to propose one material transfer.

An intent is a proposed edit, not a claim of compatible types or execution.
Only syntax in the supplied resources supplies facts. Imported/candidate API
identities may annotate those facts; declarations and opaque embedded strings
never supply invented producer edges. Ranking and evaluation belong to callers.
"""
from collections import defaultdict
from functools import lru_cache
import re

from .anchors import _call_name, _parser, jsx_element_parts
from .directed_index import (
    ANONYMOUS, ASSIGNMENTS, CALLS, DECLARATIONS, GENERIC_TYPES, MEMBERS,
    _aliases, _canonical, _first_value, _grammar, _member_parts, _single,
    _value_name,
)


OBSERVE = re.compile(r'^(?:assert\w*|expect\w*|require|print\w*|equal\w*|[a-z]*equal|[a-z]*error|[a-z]*nil|[a-z]*true|[a-z]*false)$', re.I)
ERROR = re.compile(r'^(?:raises|assertRaises\w*|panic\w*|recover|catch_unwind|should_panic)$', re.I)
FRAMEWORK = {'pytest', 'unittest', 'testing', 'assert', 'require', 'expect', 'print', 'len', 'list', 'tuple', 'set', 'dict', 'str', 'int', 'bool', 'isinstance'}
BLOCKS = {'if_statement', 'for_statement', 'while_statement', 'switch_statement', 'match_expression', 'try_statement'}


def _text(raw, node):
    return raw[node.start_byte:node.end_byte].decode()


def _shape(raw, node):
    """Retain relational shape, field presence and discriminating bool/nulls."""
    if node is None:
        return ('absent',)
    node = _first_value(node)
    kind = node.type
    if kind == 'parenthesized_expression' and len(node.named_children) == 1:
        return _shape(raw, node.named_children[0])
    if kind in {'identifier', 'field_identifier', 'property_identifier', 'type_identifier'}:
        value = _text(raw, node)
        return ('constant', value) if value in {'True', 'False', 'None', 'true', 'false', 'nil', 'null', 'undefined'} else ('binding',)
    if kind in {'true', 'false', 'none', 'nil', 'null', 'undefined'}:
        return ('constant', _text(raw, node))
    if kind in {'string', 'concatenated_string', 'string_literal', 'interpreted_string_literal', 'raw_string_literal', 'template_string', 'char_literal'}:
        # Python byte strings and text are distinct input types. Adjacent
        # string concatenation changes layout, without changing that type.
        first = node.named_children[0] if kind == 'concatenated_string' else node
        prefix = re.match(r'(?i)^([rubf]*)[\'\"]', _text(raw, first))
        return ('bytes' if prefix is not None and 'b' in prefix[1].lower() else 'string',)
    if kind in {'integer', 'float', 'int_literal', 'float_literal', 'integer_literal', 'number'}:
        return ('number',)
    if kind == 'keyword_argument':
        return ('keyword', _text(raw, node.child_by_field_name('name')), _shape(raw, node.child_by_field_name('value')))
    if kind in CALLS:
        args = node.child_by_field_name('arguments')
        return ('call', _call_name(raw, node), tuple(_shape(raw, a) for a in args.named_children) if args is not None else ())
    if kind in MEMBERS:
        return ('member', _member_parts(raw, node)[1])
    if kind in {'pair', 'property_assignment', 'keyed_element'}:
        key = _first_value(node.child_by_field_name('key'))
        value = _first_value(node.child_by_field_name('value'))
        return ('field', _text(raw, key), _shape(raw, value))
    if kind in {'dictionary', 'object', 'literal_value', 'list', 'tuple', 'set', 'array', 'array_expression', 'slice_expression', 'composite_literal', 'struct_expression'}:
        type_node = node.child_by_field_name('type') or node.child_by_field_name('name')
        return (kind, _value_name(raw, type_node), tuple(_shape(raw, c) for c in node.named_children if c != type_node))
    # Operators, identity tests and order remain syntax. Literal contents do not
    # become a novelty score; unparsed DSL strings stay just a string input.
    children = tuple(_shape(raw, c) for c in node.named_children)
    operators = tuple(_text(raw, c) for c in node.children if not c.is_named and _text(raw, c).strip())
    return (kind, operators, children)


@lru_cache(maxsize=8192)
def _syntax(grammar, raw):
    root = _parser(grammar).parse(raw).root_node
    issues, operations, assignments, imports, opaque = [], [], [], [], []
    if root.has_error:
        pending = [root]
        while pending:
            node = pending.pop()
            if node.is_error or node.is_missing:
                issues.append({'kind': 'unparsed_resource', 'bytes': [node.start_byte, node.end_byte]})
            pending.extend(node.children)
        return {'operations': [], 'assignments': [], 'issues': issues, 'opaque': []}

    def ancestor_context(node, scope):
        error, observation, conditional = [], None, False
        current = node.parent
        while current is not None and current.start_byte != scope:
            if current.type in BLOCKS:
                conditional = True
            if current.type in {'try_statement', 'except_clause', 'catch_clause'}:
                error.append({'kind': current.type, 'bytes': [current.start_byte, node.start_byte]})
            if current.type == 'assert_statement':
                observation = {'kind': 'assert', 'bytes': [current.start_byte, current.end_byte]}
            elif current.type in {'return_statement', 'return_expression'} and observation is None:
                observation = {'kind': 'return', 'bytes': [current.start_byte, current.end_byte]}
            elif current.type in CALLS:
                name = _call_name(raw, current)
                if name is not None and ERROR.fullmatch(name):
                    error.append({'kind': name, 'bytes': [current.start_byte, current.end_byte]})
                if name is not None and OBSERVE.fullmatch(name):
                    observation = {'kind': name, 'bytes': [current.start_byte, current.end_byte]}
            elif current.type == 'with_statement':
                header = current.child_by_field_name('body')
                prefix_end = header.start_byte if header is not None else current.end_byte
                if re.search(r'\b(?:raises|assertRaises\w*)\s*\(', raw[current.start_byte:prefix_end].decode()):
                    error.append({'kind': 'exception_context', 'bytes': [current.start_byte, prefix_end]})
            current = current.parent
        return error, observation, conditional

    pending = [(root, None)]
    while pending:
        node, scope = pending.pop()
        if node.type in DECLARATIONS | ANONYMOUS:
            scope = node.start_byte
        if node.type in {'import_statement', 'import_from_statement', 'import_spec', 'use_declaration'}:
            imports.append(_text(raw, node))
        if node.type in {'raw_string_literal', 'template_string'}:
            opaque.append({'kind': 'opaque_string_input', 'bytes': [node.start_byte, node.end_byte]})
        if node.type in ASSIGNMENTS:
            left = next((node.child_by_field_name(f) for f in ('left', 'name', 'pattern') if node.child_by_field_name(f) is not None), None)
            right = next((node.child_by_field_name(f) for f in ('right', 'value') if node.child_by_field_name(f) is not None), None)
            name, value = _single(raw, left), _first_value(right)
            if name is not None and value is not None:
                assignments.append({'name': name, 'scope': scope, 'bytes': [node.start_byte, node.end_byte],
                    'value': [value.start_byte, value.end_byte], 'alias': _value_name(raw, value),
                    'conditional': ancestor_context(node, scope)[2]})
        if node.type in CALLS | MEMBERS | {'jsx_element', 'jsx_self_closing_element'}:
            if node.type in MEMBERS and node.parent is not None and node.parent.type in CALLS and node.parent.child_by_field_name('function') == node:
                pending.extend((child, scope) for child in reversed(node.named_children))
                continue
            inputs, receiver = [], None
            if node.type in CALLS:
                callee = node.child_by_field_name('function') or node.child_by_field_name('constructor')
                name = _call_name(raw, node)
                target = _value_name(raw, callee) or name
                if callee is not None and callee.type in MEMBERS:
                    receiver, _ = _member_parts(raw, callee)
                args = node.child_by_field_name('arguments')
                for number, value in enumerate(args.named_children if args is not None else ()):
                    role = 'argument:' + str(number)
                    if value.type == 'keyword_argument':
                        role = 'keyword:' + _text(raw, value.child_by_field_name('name'))
                        value = value.child_by_field_name('value')
                    inputs.append({'role': role, 'bytes': [value.start_byte, value.end_byte],
                        'shape': _shape(raw, value), 'binding': _value_name(raw, value),
                        'identity_text': _text(raw, value)})
                kind = 'call'
            elif node.type in MEMBERS:
                receiver, name = _member_parts(raw, node)
                target, kind = _value_name(raw, node), 'field'
            else:
                component, attrs, children = jsx_element_parts(raw, node)
                target = _text(raw, component) if component is not None else '<fragment>'
                name, kind = target.rsplit('.', 1)[-1], 'jsx_element'
                for role, value in attrs:
                    inputs.append({'role': role, 'bytes': [value.start_byte, value.end_byte], 'shape': _shape(raw, value),
                                   'binding': _value_name(raw, value), 'identity_text': _text(raw, value)})
            if name is not None:
                errors, observation, conditional = ancestor_context(node, scope)
                operations.append({'kind': kind, 'leaf': name, 'spelling': target or name,
                    'bytes': [node.start_byte, node.end_byte], 'scope': scope,
                    'receiver': receiver, 'inputs': inputs, 'error_context': errors,
                    'observation': observation, 'conditional': conditional})
        pending.extend((child, scope) for child in reversed(node.named_children))
    aliases = _aliases(imports)
    for op in operations:
        name = _canonical(op['spelling'], aliases)
        head = op['spelling'].split('.')[0]
        status = 'import' if head in aliases else 'qualified' if '.' in op['spelling'] and head[:1].isupper() else 'nominal'
        op['target'] = {'name': name, 'leaf': op['leaf'], 'status': status}
    return {'operations': operations, 'assignments': assignments, 'issues': issues, 'opaque': opaque}


def material_facts(resources, source_paths, endpoints=()):
    """Read syntax only from explicit byte spans and retain every proof span.

    Each resource has source/start/text. Endpoints only annotate API identities,
    lexical scope and named binding origins for syntax actually present here.
    """
    by_position, units = {}, defaultdict(set)
    for endpoint in endpoints:
        by_position[endpoint['source'], endpoint['start'], endpoint['end'], endpoint['kind']] = endpoint
        units[endpoint['source']].add((endpoint['unit_start'], endpoint['unit_end'], endpoint['scope']))
    operations, assignments, unknowns = [], [], []

    def ref(source, span, start):
        return {'source': source, 'bytes': [start + span[0], start + span[1]]}

    def scope_at(source, position, local_scope, start):
        if local_scope is not None:
            return start + local_scope
        enclosing = [(end - begin, scope) for begin, end, scope in units[source] if begin <= position < end]
        return min(enclosing, key=lambda pair: pair[0])[1] if enclosing else ('fragment', start)

    seen_operations, seen_assignments = set(), set()
    for resource in resources:
        source, start, text = resource['source'], resource['start'], resource['text']
        grammar = _grammar(source_paths[source])
        if grammar is None:
            unknowns.append({'kind': 'non_code_resource', 'ref': ref(source, [0, len(text.encode())], start)})
            continue
        syntax = _syntax(grammar, text.encode())
        unknowns.extend({**issue, 'ref': ref(source, issue['bytes'], start)} for issue in syntax['issues'] + syntax['opaque'])
        for row in syntax['assignments']:
            key = source, start + row['bytes'][0], start + row['bytes'][1], row['name']
            if key in seen_assignments:
                continue
            seen_assignments.add(key)
            assignments.append({**row, 'scope': scope_at(source, key[1], row['scope'], start),
                'ref': ref(source, row['bytes'], start), 'value_ref': ref(source, row['value'], start)})
        for row in syntax['operations']:
            key = source, start + row['bytes'][0], start + row['bytes'][1], row['kind']
            if key in seen_operations:
                continue
            seen_operations.add(key)
            endpoint = by_position.get(key)
            scope = endpoint['scope'] if endpoint is not None else scope_at(source, key[1], row['scope'], start)
            op = {**row, 'ref': ref(source, row['bytes'], start), 'scope': scope,
                'target': endpoint['target'] if endpoint is not None else row['target'],
                'endpoint_id': endpoint['old_operation_id'] if endpoint is not None and 'old_operation_id' in endpoint else None,
                'inputs': [{**value, 'ref': ref(source, value['bytes'], start)} for value in row['inputs']],
                'error_context': [{**value, 'ref': ref(source, value['bytes'], start)} for value in row['error_context']],
                'observation': None if row['observation'] is None else {**row['observation'], 'ref': ref(source, row['observation']['bytes'], start)},
                'endpoint_slots': endpoint['slots'] if endpoint is not None else []}
            operations.append(op)

    by_ref = {(op['ref']['source'], *op['ref']['bytes']): op for op in operations}
    bindings, assignments_by_start = defaultdict(list), defaultdict(list)
    for assignment in assignments:
        bindings[assignment['ref']['source'], assignment['scope'], assignment['name']].append(assignment)
        assignments_by_start[assignment['ref']['source'], assignment['ref']['bytes'][0]].append(assignment)

    def producer(op, name, role, position):
        if name is None:
            return None
        source = op['ref']['source']
        # Frozen source binding origins bridge disjoint visible syntax spans.
        slots = [slot for slot in op['endpoint_slots'] if slot['role'] == role]
        origins = [origin for slot in slots if slot['binding'] is not None for origin in slot['binding']['origins']]
        candidates = [assignment for assignment in bindings[source, op['scope'], name]
                      if assignment['ref']['bytes'][0] < position]
        for origin in origins:
            if origin['scope'] == op['scope']:
                candidates.extend(assignments_by_start[source, origin['start']])
        if not candidates:
            return None
        assignment = max(candidates, key=lambda row: row['ref']['bytes'][0])
        visited, proofs = set(), []
        conditional = any('reaching_definition_not_established' in slot['unknowns'] for slot in slots)
        while assignment['alias'] is not None:
            proofs.append(assignment['ref'])
            conditional |= assignment['conditional']
            key = assignment['scope'], assignment['name'], assignment['ref']['bytes'][0]
            if key in visited:
                return None
            visited.add(key)
            earlier = [row for row in bindings[source, assignment['scope'], assignment['alias']]
                       if row['ref']['bytes'][0] < assignment['ref']['bytes'][0]]
            if not earlier:
                break
            assignment = max(earlier, key=lambda row: row['ref']['bytes'][0])
        target = by_ref.get((source, *assignment['value_ref']['bytes']))
        if target is None:
            return None
        if not proofs or proofs[-1] != assignment['ref']:
            proofs.append(assignment['ref'])
        return {'producer': target, 'binding': assignment['name'], 'proof': assignment['ref'], 'proofs': proofs,
            'conditional': conditional or assignment['conditional'], 'kind': 'named_binding'}

    edges = []
    for op in operations:
        if op['receiver'] is not None:
            link = producer(op, op['receiver'], 'receiver', op['ref']['bytes'][0])
            if link is not None:
                op['receiver_origin'] = link
                edges.append({'producer': link['producer'], 'consumer': op, 'port': 'receiver', 'proof': link['proof'],
                              'proofs': link['proofs'], 'conditional': link['conditional'], 'basis': 'named_binding'})
        for value in op['inputs']:
            nested = by_ref.get((op['ref']['source'], *value['ref']['bytes']))
            link = producer(op, value['binding'], value['role'], op['ref']['bytes'][0])
            if nested is not None and nested is not op:
                edges.append({'producer': nested, 'consumer': op, 'port': value['role'], 'proof': value['ref'],
                              'proofs': [value['ref']], 'conditional': False, 'basis': 'direct_expression'})
            elif link is not None:
                edges.append({'producer': link['producer'], 'consumer': op, 'port': value['role'], 'proof': link['proof'],
                              'proofs': link['proofs'], 'conditional': link['conditional'], 'basis': 'named_binding'})
    return {'operations': operations, 'edges': edges, 'unknowns': unknowns}


def _compatible(left, right):
    a, b = left['target'], right['target']
    return a['name'] == b['name'] if a['status'] != 'nominal' and b['status'] != 'nominal' else a['leaf'] == b['leaf']


def _fingerprint(op):
    return tuple((value['role'], value['shape']) for value in op['inputs'])


def _concrete(op):
    target = op['target']
    return target['status'] != 'nominal' or (op['receiver'] is None and len(target['leaf']) > 1
        and bool(re.match(r'^[A-Z]|^new[A-Z]|^New[A-Z]', target['leaf'])))


def _anchor(op, terms):
    constructor_owner = (op['target']['name'].rsplit('.', 1)[0].rsplit('.', 1)[-1]
                         if op['leaf'] == 'new' and '.' in op['target']['name'] else None)
    return (op['leaf'] in terms or constructor_owner in terms) and op['leaf'] not in FRAMEWORK and op['leaf'] not in GENERIC_TYPES and not OBSERVE.fullmatch(op['leaf'])


def _port(op, role):
    return {'endpoint': op['ref'], 'role': role, 'endpoint_id': op['endpoint_id']}


def _edit_expression(op, mapped_port):
    return {'kind': op['kind'],
        'target': op['leaf'] if mapped_port == 'receiver' else op['target']['name'],
        'mapped_port': mapped_port,
        'inputs': [{'role': value['role'], 'shape': value['shape'], 'binding': value['binding'],
                    'value': '$A.result' if value['role'] == mapped_port else value['identity_text']}
                   for value in op['inputs']]}


def transfer_intents(a, b, terms, *, best_only=False):
    """Three explicit local-edit modes, with source proofs and unresolved scope.

    No token-overlap score, arbitrary literal novelty or generic-type overlap
    supplies a transfer. All modes use the same public-task anchored operation
    and/or a syntactically bound concrete producer. The caller keeps domains.
    """
    intents, best = [], {}

    def emit(template, score, left, right, cut, proof, why, *, a_role=None, b_role=None, **extra):
        row = {'template': template, 'score': score,
            'a_endpoint': _port(left, cut if a_role is None else a_role),
            'b_endpoint': _port(right, cut if b_role is None else b_role),
            'source_proof': proof, 'cut': cut, 'why': why,
            'unknowns': ['cross_source_transfer_not_executed', 'runtime_compatibility_not_established'], **extra}
        if best_only:
            previous = best.get(template)
            if previous is None or (score, repr(proof)) > (previous['score'], repr(previous['source_proof'])):
                best[template] = row
        else:
            intents.append(row)

    a_anchors = [op for op in a['operations'] if _anchor(op, terms)]
    b_anchors = [op for op in b['operations'] if _anchor(op, terms)]
    for left in a_anchors:
        for right in b_anchors:
            if not _compatible(left, right):
                continue
            lo, ro = left.get('receiver_origin'), right.get('receiver_origin')
            if lo is not None and ro is not None and not lo['conditional'] and not ro['conditional'] and not _compatible(lo['producer'], ro['producer']):
                continue
            concrete = _concrete(left) and _concrete(right)
            lports, rports = {value['role']: value for value in left['inputs']}, {value['role']: value for value in right['inputs']}
            differences = []
            for role in sorted(lports.keys() | rports.keys()):
                lv, rv = lports.get(role), rports.get(role)
                if lv is None or rv is None:
                    differences.append((role, 'port_presence', lv, rv))
                elif lv['shape'] != rv['shape']:
                    differences.append((role, 'input_shape', lv, rv))
            # Reusing the same input in two roles differs from two independent
            # inputs, even when all leaf types and container shapes agree.
            def identities(ports):
                names, pattern = {}, []
                for role, value in sorted(ports.items()):
                    binding = value['binding']
                    if binding is not None:
                        names.setdefault(binding, len(names))
                        pattern.append((role, names[binding]))
                return pattern
            lbound = {role for role, value in lports.items() if value['binding'] is not None}
            rbound = {role for role, value in rports.items() if value['binding'] is not None}
            if lbound == rbound and len(lbound) >= 2 and identities(lports) != identities(rports):
                differences.append(('arguments', 'binding_identity_partition', None, None))
            for role, kind, lv, rv in differences[:3]:
                proof = [left['ref'], right['ref']] + [value['ref'] for value in (lv, rv) if value is not None]
                emit('input_setup_transfer', 72 + 8 * concrete - min(30, 8 * (len(differences)-1)), left, right, role, proof,
                     'Preserve the A operation and transfer one source-local input relation.',
                     a_input_ref=None if lv is None else lv['ref'], b_input_ref=None if rv is None else rv['ref'],
                     b_input_binding=None if rv is None else rv['binding'],
                     difference={'kind': kind,
                         'a': identities(lports) if kind == 'binding_identity_partition' else None if lv is None else lv['shape'],
                         'b': identities(rports) if kind == 'binding_identity_partition' else None if rv is None else rv['shape']})

            if not left['error_context']:
                continue
            mode = 'unknown'
            if (lo is not None and ro is not None and not lo['conditional'] and not ro['conditional']
                    and lo['producer']['kind'] in {'call', 'jsx_element'} and ro['producer']['kind'] in {'call', 'jsx_element'}
                    and _concrete(lo['producer']) and _concrete(ro['producer']) and _compatible(lo['producer'], ro['producer'])):
                mode = 'same' if _fingerprint(lo['producer']) == _fingerprint(ro['producer']) else 'different'
            for edge in b['edges']:
                observer = edge['consumer']
                if observer['observation'] is None or observer['ref']['bytes'][0] <= right['ref']['bytes'][0]:
                    continue
                result_use = edge['producer'] is right
                receiver_use = ro is not None and edge['producer'] is ro['producer']
                if not (result_use or receiver_use):
                    continue
                if observer['scope'] != right['scope']:
                    continue
                existing = [item['consumer'] for item in a['edges']
                            if item['consumer']['leaf'] == observer['leaf'] and item['consumer']['observation'] is not None
                            and (item['producer'] is left or lo is not None and item['producer'] is lo['producer'])]
                if any(op['ref']['bytes'][0] > left['ref']['bytes'][0] for op in existing):
                    continue
                def argument_identity(op):
                    return tuple((value['role'],
                                  ('binding', value['binding']) if value['binding'] is not None else
                                  ('literal', value['identity_text']) if value['shape'][0] in {'number', 'string', 'bytes', 'constant'} else
                                  ('fresh_expression', tuple(value['ref']['bytes']))) for value in op['inputs'])
                prior_calls = [op for op in a['operations'] if op['kind'] == 'call'
                    and _compatible(op, left) and op['ref']['bytes'][0] < left['ref']['bytes'][0]
                    and op.get('receiver_origin') is not None and lo is not None
                    and op['receiver_origin']['producer'] is lo['producer']
                    and argument_identity(op) == argument_identity(left)]
                novelty = 'move_existing_observer_cut' if existing else 'new_bound_observer'
                score = 110 + 8 * concrete if mode == 'same' else 52 if mode == 'unknown' else 20
                if existing:
                    score -= 44
                elif receiver_use and prior_calls:
                    score -= 15
                proof = [left['ref'], right['ref'], observer['ref']] + edge['proofs'] + [item['ref'] for item in left['error_context']]
                proof += [op['ref'] for op in existing + prior_calls]
                if lo is not None:
                    proof += lo['proofs'] + [lo['producer']['ref']]
                if ro is not None:
                    proof += ro['proofs'] + [ro['producer']['ref']]
                emit('observer_transfer', score,
                     left, observer, 'receiver' if receiver_use else 'result', proof,
                     'Attach the B observer to the A bound resource/result after its source-proven error-context operation.',
                     b_role=edge['port'],
                     a_operation=left['ref'], b_operation=right['ref'], constructor_mode=mode,
                     observer_novelty=novelty, same_bound_receiver_occurrence=1+len(prior_calls),
                     edit_expression=_edit_expression(observer, edge['port']),
                     prior_observer_refs=[op['ref'] for op in existing],
                     binding_status='conditional_unresolved' if edge['conditional'] or lo is not None and lo['conditional'] else 'lexical_source_binding',
                     observer=observer['leaf'], order={'before': right['ref'], 'after': observer['ref'], 'basis': 'lexical_same_scope'})

    for edge in b['edges']:
        producer, consumer = edge['producer'], edge['consumer']
        if not _anchor(producer, terms) or not _concrete(producer):
            continue
        if consumer['kind'] == 'field' or consumer['leaf'] in FRAMEWORK or OBSERVE.fullmatch(consumer['leaf']):
            continue
        for left in a_anchors:
            if not _compatible(left, producer) or not _concrete(left):
                continue
            existing = any(_compatible(item['producer'], left) and _compatible(item['consumer'], consumer) and item['port'] == edge['port'] for item in a['edges'])
            if existing:
                continue
            emit('producer_consumer_transfer', 50 if edge['conditional'] else 82 if _fingerprint(left) == _fingerprint(producer) else 60,
                 left, consumer, edge['port'], [left['ref'], producer['ref'], consumer['ref']] + edge['proofs'],
                 'Bind the A producer result to the concrete B consumer port witnessed by a local expression or named binding.',
                 a_role='result',
                 b_producer=producer['ref'], producer_api=producer['target'], consumer_api=consumer['target'], edge_basis=edge['basis'],
                 edit_expression=_edit_expression(consumer, edge['port']),
                 binding_status='conditional_unresolved' if edge['conditional'] else 'lexical_source_binding')
    return sorted(best.values() if best_only else intents,
                  key=lambda row: (row['score'], row['template'], repr(row['source_proof'])), reverse=True)
