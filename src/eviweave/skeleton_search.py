"""Fixed-A, shallow counterpart domains for finite combination skeletons.

The index retains concrete operations and named ports. Imported names, lexical
producer origins and declared carrier types admit counterparts; an unresolved
name is a separate, explicitly nominal alternative. A shared carrier does not
establish a new connection, runtime identity, dispatch, trigger or oracle.
No full source graph or supplemental slice is built here.
"""
from collections import defaultdict
import hashlib
import re
from time import perf_counter

from .directed_index import (
    GENERIC_TYPES, IDENTIFIER, _aliases, _canonical, _grammar, _origins, _shallow,
)


def _api(target, aliases, *, member=False):
    target = target.replace('::', '.')
    head = target.split('.')[0]
    canonical = _canonical(target, aliases)
    if head in aliases:
        status, basis = 'import', 'explicit_import'
    elif '.' in target and head[:1].isupper():
        status, basis = 'qualified', 'qualified_syntax'
    else:
        status, basis = 'nominal', 'unresolved_receiver' if member else 'unresolved_name'
        canonical = target.rsplit('.', 1)[-1]
    return {'name': canonical, 'leaf': canonical.rsplit('.', 1)[-1],
            'status': status, 'basis': basis}


def _compatible(left, right):
    if left['status'] != 'nominal' and right['status'] != 'nominal':
        return left['name'] == right['name']
    return left['leaf'] == right['leaf']


def _origin_api(target, aliases):
    row = _api(target, {})
    if any(target == value or target.startswith(value + '.') for value in aliases.values()):
        row.update(name=target, leaf=target.rsplit('.', 1)[-1], status='import', basis='explicit_import_origin')
    return row


def _target_api(operation, syntax, aliases):
    api = _api(operation['target'], aliases, member=operation['receiver'] is not None)
    head = operation['target'].replace('::', '.').split('.')[0]
    if head in aliases and _origins(syntax, head, operation['scope'], operation['start'], aliases):
        api = _api(operation['name'], {}, member=operation['receiver'] is not None)
        api['basis'] = 'import_name_shadowed'
    return api


def _types(names, aliases, support, owner=None):
    result = []
    for name in sorted(names):
        if name == 'Self' and owner is not None:
            name = owner
        if re.split(r'\.|::', name)[-1] in GENERIC_TYPES:
            continue
        result.append({**_api(name, aliases), 'support': support,
                       'basis': 'declared_type'})
    return result


def _unique(rows):
    return list({(row['name'], row['status'], tuple(row['support']), row['basis']): row
                 for row in rows}.values())


def _semantic(rows):
    """Project compatibility identities without changing slot evidence."""
    return {(row['name'], row['leaf'], row['status']): row for row in rows}.values()


def _signature_matches(api, declaration, carriers):
    if declaration['name'] != api['leaf']:
        return False
    if not declaration['method']:
        return api['basis'] != 'unresolved_receiver'
    owner = declaration['owner']
    if owner is None:
        return False
    owners = {row['leaf'] for row in carriers}
    if api['status'] != 'nominal' and '.' in api['name']:
        owners.add(api['name'].rsplit('.', 1)[0].rsplit('.', 1)[-1])
    return owner.rsplit('.', 1)[-1] in owners


def _source_operations(syntax):
    operations = list(syntax['operations'])
    for registration in syntax['registrations']:
        operations.append({'kind': 'registration', 'name': registration['label'],
                           'target': registration['label'], 'receiver': None, 'receiver_producer': None,
                           'scope': None, 'owner': None, 'arguments': [],
                           'start': registration['start'], 'end': registration['end'],
                           'unit_start': registration['start'], 'unit_end': registration['end']})
    for literal in syntax['literals']:
        # These are source-input hints with an explicit unknown, never calls
        # attributed to the host language or claimed to have executed.
        for name in sorted(set(re.findall(r'\b([A-Za-z_$][\w$]*)\s*\(', literal['value']))):
            operations.append({'kind': 'input_operation', 'name': name, 'target': name,
                               'receiver': None, 'receiver_producer': None, 'arguments': [],
                               **{key: literal[key] for key in ('scope', 'owner', 'start', 'end', 'unit_start', 'unit_end')}})
    return operations


def _declaration_row(source, declaration, aliases):
    owner = declaration['owner']
    target = declaration['name'] if owner is None else owner + '.' + declaration['name']
    support = [source['id'], declaration['start'], declaration['end']]
    slots = []
    if declaration['method'] and owner is not None:
        slots.append({'role': 'receiver', 'direction': 'input', 'range': support[1:], 'binding': None,
                      'producers': [], 'types': _types({owner}, aliases, support),
                      'unknowns': ['receiver_dispatch_not_established']})
    for parameter in declaration['parameters']:
        slots.append({'role': 'argument:' + str(parameter['role']), 'direction': 'input',
                      'range': [parameter['start'], parameter['end']],
                      'binding': {'source': source['id'], 'scope': declaration['start'], 'name': parameter['name']},
                      'producers': [], 'types': _types(parameter['types'], aliases, support),
                      'unknowns': ['invocation_not_established']})
    api = _api(target, aliases)
    slots.append({'role': 'result', 'direction': 'output', 'range': support[1:], 'binding': None,
                  'producers': [{**api, 'support': support, 'basis': 'declaration_signature'}],
                  'types': _types(declaration['returns'], aliases, support, owner),
                  'unknowns': ['invocation_not_established', 'declaration_correspondence_not_established']})
    return {'source': source['id'], 'path': source['path'], 'context': source['context'],
            'kind': 'declaration', **{key: declaration[key] for key in ('start', 'end', 'unit_start', 'unit_end', 'name')},
            'target': api, 'scope': declaration['start'], 'slots': slots}


def _operation_row(source, operation, syntax, aliases, api, signature_types, origin_cache):
    location = {key: operation[key] for key in ('start', 'end', 'unit_start', 'unit_end', 'kind', 'name')}
    row = {'source': source['id'], 'path': source['path'], 'context': source['context'],
           **location, 'target': api, 'scope': operation['scope'], 'slots': []}

    def input_slot(role, name, start, end, producer=None):
        key = name, operation['scope'], operation['start']
        if key not in origin_cache:
            origin_cache[key] = _origins(syntax, name, operation['scope'], operation['start'], aliases)
        origins = origin_cache[key]
        producers, types = [], []
        for origin in origins:
            support = [source['id'], origin['start']]
            types.extend(_types(origin['types'], aliases, support))
            if origin['kind'] in {'call_result', 'constructed_value'} and origin['target'] is not None:
                producers.append({**_origin_api(origin['target'], aliases), 'support': support,
                                  'basis': origin['kind']})
                if origin['kind'] == 'constructed_value':
                    types.extend(_types({origin['target']}, {}, support))
        if producer is not None:
            producers.append({**_api(producer, aliases), 'support': [source['id'], start, end],
                              'basis': 'direct_producer'})
        for origin in producers:
            types.extend(signature_types(origin, ()))
            # The constructor spelling is a carrier candidate, not proof of
            # allocation or dispatch. Lowercase factories use signatures.
            if origin['leaf'][:1].isupper():
                types.append({**origin, 'basis': 'constructor_spelling'})
            elif origin['leaf'] == 'new' and '.' in origin['name']:
                types.append({**_api(origin['name'].rsplit('.', 1)[0], {}),
                              'support': origin['support'], 'basis': 'constructor_spelling'})
        if role == 'receiver' and name in {'self', 'cls', 'this'} and operation['owner'] is not None:
            types.extend(_types({operation['owner']}, aliases, [source['id'], operation['scope']]))
        slot = {'role': role, 'direction': 'input', 'range': [start, end],
                'binding': {'source': source['id'], 'scope': operation['scope'], 'name': name,
                            'origins': [{**origin, 'types': sorted(origin['types'])} for origin in origins]},
                'producers': _unique(producers), 'types': _unique(types), 'unknowns': []}
        if not producers and not types:
            slot['unknowns'].append('carrier_not_established')
        if len(origins) > 1:
            slot['unknowns'].append('reaching_definition_not_established')
        if any(origin['scope'] != operation['scope'] for origin in origins):
            slot['unknowns'].append('capture_runtime_lifetime_not_established')
        row['slots'].append(slot)

    if operation['receiver'] is not None or operation['receiver_producer'] is not None:
        input_slot('receiver', operation['receiver'], operation['start'], operation['end'],
                   operation['receiver_producer'])
    for number, name, start, end, producer in operation['arguments']:
        input_slot('argument:' + str(number), name, start, end, producer)
    for role, name, start, end, producer in operation.get('property_ports', ()):
        input_slot(role, name, start, end, producer)
    for number, name, start, end, producer in operation.get('children_ports', ()):
        input_slot('child:' + str(number), name, start, end, producer)
    receiver_types = [t for slot in row['slots'] if slot['role'] == 'receiver' for t in slot['types']]
    result_types = []
    result_types.extend(signature_types(api, receiver_types))
    if operation['kind'] in {'call', 'jsx_element'}:
        if api['leaf'][:1].isupper():
            result_types.append({**api, 'support': [source['id'], operation['start'], operation['end']],
                                 'basis': 'constructor_spelling'})
        elif api['leaf'] == 'new' and '.' in api['name']:
            result_types.extend(_types({api['name'].rsplit('.', 1)[0]}, {},
                                       [source['id'], operation['start'], operation['end']]))
    row['slots'].append({'role': 'result', 'direction': 'output',
                         'range': [operation['start'], operation['end']],
                         'binding': None,
                         'producers': [{**api, 'support': [source['id'], operation['start'], operation['end']],
                                        'basis': 'operation_result'}],
                         'types': _unique(result_types), 'unknowns': ['runtime_result_not_established']})
    row['slots'].append({'role': 'exception', 'direction': 'output',
                         'range': [operation['start'], operation['end']], 'binding': None,
                         'producers': [], 'types': [], 'unknowns': ['exception_binding_not_extracted']})
    if operation['kind'] == 'input_operation':
        row['slots'].append({'role': 'source_input', 'direction': 'input',
                             'range': [operation['start'], operation['end']], 'binding': None,
                             'producers': [], 'types': [],
                             'unknowns': ['embedded_language_operation_not_parsed', 'execution_not_established']})
    for registration in syntax['registrations']:
        if operation['start'] <= registration['start'] and registration['end'] <= operation['end']:
            row['slots'].append({'role': 'registration', 'direction': 'registration',
                                 'range': [registration['start'], registration['end']], 'binding': None,
                                 'label': registration['label'],
                                 'producers': [{**_api(registration['target'], aliases),
                                                'support': [source['id'], registration['start'], registration['end']],
                                                'basis': 'explicit_registration'}],
                                 'types': [], 'unknowns': ['callback_execution_not_established']})
    return row


def _carrier_bounds(syntax, aliases, signature_leaves):
    """Conservative B-port leaves, shared by identical source contents.

    All assignments in each lexical ancestor are included, without the source
    position or nearest-definition restrictions used by ``_origins``. Alias
    cycles terminate through visited lexical names. Signature returns ignore
    method-owner restrictions here. Thus these bounds can admit extra work,
    while every carrier in an enriched operation is included.
    """
    origins, operations = {}, {}

    def produced(api, producers, types):
        producers.add(api['leaf'])
        types.update(signature_leaves[api['leaf']])
        if api['leaf'][:1].isupper():
            types.add(api['leaf'])
        elif api['leaf'] == 'new' and '.' in api['name']:
            types.add(api['name'].rsplit('.', 1)[0].rsplit('.', 1)[-1])

    def binding(name, scope):
        key = scope, name
        if key not in origins:
            producers, types, visited = set(), set(), set()
            pending = [key]
            while pending:
                current, name = pending.pop()
                if (current, name) in visited or name is None or not IDENTIFIER.fullmatch(name):
                    continue
                visited.add((current, name))
                while True:
                    for row in syntax['bindings'].get((current, name), ()):
                        types.update(t['leaf'] for t in _types(row['types'], aliases, ()))
                        if row['kind'] in {'call_result', 'constructed_value'} and row['target'] is not None:
                            target = _canonical(row['target'], aliases)
                            produced(_origin_api(target, aliases), producers, types)
                            if row['kind'] == 'constructed_value':
                                types.update(t['leaf'] for t in _types({target}, {}, ()))
                        if row['kind'] == 'alias':
                            pending.append((current, row['target']))
                    if current is None:
                        break
                    current = syntax['scopes'][current]
            origins[key] = producers, types
        return origins[key]

    def operation(operation, api):
        key = operation['start'], operation['end'], operation['kind'], operation['name']
        if key in operations:
            return operations[key]
        input_producers, input_types = set(), set()
        ports = [('receiver', operation['receiver'], operation['receiver_producer'])]
        ports.extend(('argument', name, producer) for _, name, _, _, producer in operation['arguments'])
        ports.extend((role, name, producer) for role, name, _, _, producer in operation.get('property_ports', ()))
        ports.extend(('child', name, producer) for _, name, _, _, producer in operation.get('children_ports', ()))
        for role, name, producer in ports:
            producers, types = binding(name, operation['scope'])
            input_producers.update(producers)
            input_types.update(types)
            if producer is not None:
                produced(_api(producer, aliases), input_producers, input_types)
            if role == 'receiver' and name in {'self', 'cls', 'this'} and operation['owner'] is not None:
                input_types.update(t['leaf'] for t in _types({operation['owner']}, aliases, ()))
        output_types = set(signature_leaves[api['leaf']])
        if operation['kind'] in {'call', 'jsx_element'}:
            if api['leaf'][:1].isupper():
                output_types.add(api['leaf'])
            elif api['leaf'] == 'new' and '.' in api['name']:
                output_types.add(api['name'].rsplit('.', 1)[0].rsplit('.', 1)[-1])
        operations[key] = ({'producers': input_producers, 'types': input_types},
                           {'producers': {api['leaf']}, 'types': output_types})
        return operations[key]

    return operation


def search_skeletons(sources, agents, *, mode='directed', endpoint_expansion='selective'):
    """Return complete counterpart domains before any supplemental F work.

    Agents are ``{id, source, ranges: [[start,end],...]}``, with normalized UTF-8
    coordinates. Operations retain A and admitted B occurrences with complete
    slot evidence. ``endpoint_expansion='all'`` enriches all parsed occurrences
    before the same domain rules, for an explicit cost/equality comparison.
    A request
    retains every supporting Agent; a binding's ``b`` pairs reference operation
    and slot IDs. Expanding these domains recovers concrete A/B choices, without
    allocating a dictionary for every role alternative.
    """
    assert mode in {'directed', 'eager'}
    assert endpoint_expansion in {'selective', 'all'}
    started = perf_counter()
    by_source = {source['id']: source for source in sources}
    metadata, contents, syntax_cache, parsed, shallow_operations = {}, {}, {}, {}, {}
    aliases_by_content, operations_by_content, operation_lookup, target_apis = {}, {}, {}, {}
    origins_by_content = {}
    scanned_bytes = parsed_bytes = parse_seconds = 0
    for source in sources:
        grammar = _grammar(source['path'])
        key = grammar, hashlib.sha256(source['raw']).hexdigest()
        metadata[source['id']] = key
        if key not in contents:
            contents[key] = set(IDENTIFIER.findall(source['raw'].decode())) if grammar is not None else set()
            scanned_bytes += len(source['raw']) if grammar is not None else 0

    def parse(source):
        nonlocal parsed_bytes, parse_seconds
        if source['id'] in parsed:
            return
        key = metadata[source['id']]
        if key[0] is None:
            return
        if key not in syntax_cache:
            before = perf_counter()
            syntax_cache[key] = _shallow(key[0], source['raw'])
            parse_seconds += perf_counter() - before
            parsed_bytes += len(source['raw'])
            aliases_by_content[key] = _aliases(syntax_cache[key]['imports'])
            operations_by_content[key] = _source_operations(syntax_cache[key])
            operation_lookup[key] = {(op['start'], op['end'], op['kind'], op['name']): op
                                     for op in operations_by_content[key]}
            target_apis[key] = {}
            origins_by_content[key] = {}
        parsed[source['id']] = syntax_cache[key]
        shallow_operations[source['id']] = operations_by_content[key]

    def target_api(source_id, operation):
        key = metadata[source_id]
        position = operation['start'], operation['end'], operation['kind'], operation['name']
        if position not in target_apis[key]:
            target_apis[key][position] = _target_api(operation, parsed[source_id], aliases_by_content[key])
        return target_apis[key][position]

    supports = defaultdict(set)
    for agent in agents:
        source = by_source[agent['source']]
        parse(source)
        if source['id'] not in parsed:
            continue
        for op in shallow_operations[source['id']]:
            if any(start <= op['start'] and op['end'] <= end for start, end in agent['ranges']):
                supports[source['id'], op['start'], op['end'], op['kind'], op['name']].add(agent['id'])
    tokens, seed_apis, seed_types = set(), [], []
    for (source_id, start, end, kind, name), _ in supports.items():
        syntax = parsed[source_id]
        aliases = aliases_by_content[metadata[source_id]]
        op = operation_lookup[metadata[source_id]][start, end, kind, name]
        seed_apis.append(target_api(source_id, op))
        names = [(op['receiver'], op['receiver_producer'])]
        names.extend((name, producer) for _, name, _, _, producer in op['arguments'])
        names.extend((name, producer) for _, name, _, _, producer in op.get('property_ports', ()))
        for name, producer in names:
            if producer is not None:
                seed_apis.append(_api(producer, aliases))
            for origin in _origins(syntax, name, op['scope'], start, aliases):
                seed_types.extend(_types(origin['types'], aliases, [source_id, origin['start']]))
                if origin['target'] is not None and origin['kind'] in {'call_result', 'constructed_value'}:
                    origin_api = _origin_api(origin['target'], aliases)
                    seed_apis.append(origin_api)
                    if origin_api['leaf'][:1].isupper():
                        seed_types.append(origin_api)
        tokens.add(op['name'])
    tokens.update(token for row in seed_apis + seed_types for token in IDENTIFIER.findall(row['name']))
    seed_apis = list({(row['name'], row['status'], row['basis']): row for row in seed_apis}.values())
    seed_types = list({(row['name'], row['status']): row for row in seed_types}.values())
    if mode == 'eager':
        for source in sources:
            parse(source)
    # Only A's direct APIs and their signature carriers grow the scan. An
    # owner's member list never becomes an independent name request.
    while True:
        type_identities_before = {(row['name'], row['status']) for row in seed_types}
        for source in sources:
            if source['id'] not in parsed and tokens & contents[metadata[source['id']]]:
                parse(source)
        additions = set()
        for source in sources:
            if source['id'] not in parsed:
                continue
            syntax = parsed[source['id']]
            aliases = aliases_by_content[metadata[source['id']]]
            for declaration in syntax['declarations']:
                if any(_signature_matches(api, declaration, seed_types) for api in seed_apis):
                    rows = _types(declaration['returns'] | declaration['inputs'], aliases,
                                  [source['id'], declaration['start'], declaration['end']], declaration['owner'])
                    additions.update(row['leaf'] for row in rows)
                    known = {(row['name'], row['status']) for row in seed_types}
                    seed_types.extend(row for row in rows if (row['name'], row['status']) not in known)
            for registration in syntax['registrations']:
                if any(api['leaf'] == registration['label'] for api in seed_apis):
                    target = _api(registration['target'], aliases)
                    additions.update(IDENTIFIER.findall(target['name']))
        type_identities_after = {(row['name'], row['status']) for row in seed_types}
        if additions <= tokens and type_identities_after == type_identities_before:
            break
        tokens.update(additions)
    query_done = perf_counter()
    signatures, signature_leaves = defaultdict(list), defaultdict(set)
    for source in sources:
        if source['id'] in parsed:
            for declaration in parsed[source['id']]['declarations']:
                returns = _types(declaration['returns'], aliases_by_content[metadata[source['id']]],
                                 [source['id'], declaration['start'], declaration['end']], declaration['owner'])
                signatures[declaration['name']].append((declaration, returns))
                signature_leaves[declaration['name']].update(row['leaf'] for row in returns)
    signature_cache = {}

    def signature_types(api, carriers):
        key = api['name'], api['status'], api['basis'], frozenset(row['leaf'] for row in carriers)
        if key not in signature_cache:
            signature_cache[key] = [row for declaration, rows in signatures[api['leaf']]
                                    if _signature_matches(api, declaration, carriers) for row in rows]
        return signature_cache[key]

    signatures_done = perf_counter()
    a_rows = {}
    for code in supports:
        source_id, start, end, kind, name = code
        operation = operation_lookup[metadata[source_id]][start, end, kind, name]
        a_rows[code] = _operation_row(by_source[source_id], operation, parsed[source_id],
                                    aliases_by_content[metadata[source_id]], target_api(source_id, operation),
                                    signature_types, origins_by_content[metadata[source_id]])
    a_ports_done = perf_counter()
    wanted_inputs, wanted_outputs = [defaultdict(set) for _ in range(2)]
    wanted_same, wanted_callbacks = set(), set()
    registration_callbacks = defaultdict(list)
    for source_id, syntax in parsed.items():
        aliases = aliases_by_content[metadata[source_id]]
        for registration in syntax['registrations']:
            registration_callbacks[registration['label']].append(_api(registration['target'], aliases))
    for label, rows in registration_callbacks.items():
        registration_callbacks[label] = list(_semantic(rows))
    for a in a_rows.values():
        wanted_same.add((a['kind'], a['name']))
        wanted_callbacks.update(row['leaf'] for row in registration_callbacks[a['target']['leaf']])
        for slot in a['slots']:
            if slot['direction'] == 'registration':
                wanted_callbacks.update(row['leaf'] for row in slot['producers'])
                continue
            for kind in ('producers', 'types'):
                leaves = {row['leaf'] for row in slot[kind]}
                if slot['direction'] == 'output' or slot['role'] == 'receiver':
                    wanted_inputs[kind].update(leaves)
                if slot['direction'] == 'input':
                    wanted_outputs[kind].update(leaves)
    bounds = {key: _carrier_bounds(syntax, aliases_by_content[key], signature_leaves)
              for key, syntax in syntax_cache.items()}
    prefilter_seconds = b_port_seconds = 0
    available_operations = full_b_expansions = 0
    operations, operation_ids = [], {}
    for source in sources:
        if source['id'] not in parsed:
            continue
        source_id = source['id']
        syntax = parsed[source_id]
        key = metadata[source_id]
        for op in shallow_operations[source['id']]:
            available_operations += 1
            code = source_id, op['start'], op['end'], op['kind'], op['name']
            if code in a_rows:
                row = a_rows[code]
            else:
                before = perf_counter()
                api = target_api(source_id, op)
                expand = endpoint_expansion == 'all' or (op['kind'], op['name']) in wanted_same or api['leaf'] in wanted_callbacks
                if not expand:
                    input_leaves, output_leaves = bounds[key](op, api)
                    expand = any(input_leaves[kind] & wanted_inputs[kind] or output_leaves[kind] & wanted_outputs[kind]
                                 for kind in ('producers', 'types'))
                prefilter_seconds += perf_counter() - before
                if not expand:
                    continue
                before = perf_counter()
                row = _operation_row(source, op, syntax, aliases_by_content[key], api, signature_types,
                                     origins_by_content[key])
                b_port_seconds += perf_counter() - before
                full_b_expansions += 1
            identity = len(operations)
            operation_ids[code] = identity
            operations.append(row)
        for declaration in syntax['declarations']:
            available_operations += 1
            before = perf_counter()
            aliases = aliases_by_content[key]
            owner = declaration['owner']
            target = declaration['name'] if owner is None else owner + '.' + declaration['name']
            api = _api(target, aliases)
            expand = endpoint_expansion == 'all' or ('call', declaration['name']) in wanted_same or api['leaf'] in wanted_callbacks
            if not expand:
                inputs = set().union(*(parameter['types'] for parameter in declaration['parameters']))
                if declaration['method'] and owner is not None:
                    inputs.add(owner)
                expand = bool(
                    {row['leaf'] for row in _types(inputs, aliases, ())} & wanted_inputs['types']
                    or {row['leaf'] for row in _types(declaration['returns'], aliases, (), owner)} & wanted_outputs['types']
                    or api['leaf'] in wanted_outputs['producers'])
            prefilter_seconds += perf_counter() - before
            if expand:
                before = perf_counter()
                operations.append(_declaration_row(source, declaration, aliases))
                b_port_seconds += perf_counter() - before
                full_b_expansions += 1
    ports_done = perf_counter()
    same, inputs, receivers, outputs, callbacks = [defaultdict(list) for _ in range(5)]
    receiver_types = []
    evidence_carriers = semantic_carriers = carrier_postings = 0
    for identity, op in enumerate(operations):
        same['call' if op['kind'] == 'declaration' else op['kind'], op['name']].append(identity)
        callbacks[op['target']['leaf']].append(identity)
        receiver_types.append(list(_semantic(t for slot in op['slots'] if slot['role'] == 'receiver'
                                             for t in slot['types'])))
        for slot_id, slot in enumerate(op['slots']):
            for kind in ('producers', 'types'):
                evidence_carriers += len(slot[kind])
                carriers = list(_semantic(slot[kind]))
                semantic_carriers += len(carriers)
                for carrier in carriers:
                    posting = identity, slot_id, carrier
                    if slot['direction'] == 'input':
                        inputs[kind, carrier['leaf']].append(posting)
                        carrier_postings += 1
                        if slot['role'] == 'receiver':
                            receivers[kind, carrier['leaf']].append(posting)
                            carrier_postings += 1
                    elif slot['direction'] == 'output':
                        outputs[kind, carrier['leaf']].append(posting)
                        carrier_postings += 1
    postings_done = perf_counter()
    requests, bindings, unresolved = [], [], []
    concrete_pairs, selected_b, selected_units = 0, set(), set()
    unit_domains, unit_codes = defaultdict(int), {}
    route_pairs = defaultdict(int)
    seed_supported_pairs = carrier_comparisons = 0
    for code, agent_ids in supports.items():
        aid = operation_ids[code]
        a = operations[aid]
        request_id = len(requests)
        unknowns = ['api_correspondence_not_established'] if a['target']['status'] == 'nominal' else []
        requests.append({'id': request_id, 'a': aid, 'agents': sorted(agent_ids, key=str),
                         'slots': list(range(len(a['slots']))), 'unknowns': unknowns})
        domains = defaultdict(set)
        for callback in registration_callbacks[a['target']['leaf']]:
            for bid in callbacks[callback['leaf']]:
                if _compatible(callback, operations[bid]['target']):
                    domains['registration', -1].add((bid, -1))
        acarriers = receiver_types[aid]
        for bid in same[a['kind'], a['name']]:
            b = operations[bid]
            if not _compatible(a['target'], b['target']):
                continue
            bcarriers = receiver_types[bid]
            if acarriers and bcarriers and not any(_compatible(x, y) for x in acarriers for y in bcarriers):
                continue
            domains['same_operation', -1].add((bid, -1))
        for slot_id, slot in enumerate(a['slots']):
            if slot['unknowns']:
                unresolved.append({'request': request_id, 'slot': slot_id, 'reasons': slot['unknowns']})
            if slot['direction'] == 'registration':
                for carrier in _semantic(slot['producers']):
                    for bid in callbacks[carrier['leaf']]:
                        if _compatible(carrier, operations[bid]['target']):
                            domains['registration', slot_id].add((bid, -1))
                continue
            for kind in ('producers', 'types'):
                for carrier in _semantic(slot[kind]):
                    if slot['direction'] == 'output':
                        route, postings = 'consumer_of', inputs[kind, carrier['leaf']]
                    else:
                        route, postings = 'producer_of', outputs[kind, carrier['leaf']]
                    carrier_comparisons += len(postings)
                    for bid, bslot, other in postings:
                        if _compatible(carrier, other):
                            domains[route, slot_id].add((bid, bslot))
                    if slot['role'] == 'receiver':
                        carrier_comparisons += len(receivers[kind, carrier['leaf']])
                        for bid, bslot, other in receivers[kind, carrier['leaf']]:
                            if _compatible(carrier, other):
                                domains['operation_on', slot_id].add((bid, bslot))
        request_pairs, request_routes = set(), defaultdict(set)
        for (route, slot_id), candidates in sorted(domains.items()):
            if not candidates:
                continue
            bindings.append({'request': request_id, 'route': route, 'a_slot': slot_id,
                             'b': [list(pair) for pair in sorted(candidates)],
                             'holes': ['binding', 'placement', 'observation_cut'] if route != 'same_operation'
                             else ['input_value', 'presence', 'placement'],
                             'unknowns': ['new_connection_not_established', 'runtime_identity_not_established',
                                          'expected_value_requires_independent_basis'] if route != 'same_operation'
                             else ['api_correspondence_requires_alignment']})
            for bid, _ in candidates:
                b = operations[bid]
                request_pairs.add(bid)
                request_routes[route].add(bid)
                selected_b.add(bid)
                bu = b['source'], b['unit_start'], b['unit_end']
                selected_units.add(bu)
                unit_code = unit_codes.setdefault(bu, len(unit_codes))
                unit_domains[a['source'], a['unit_start'], a['unit_end']] |= 1 << unit_code
        concrete_pairs += len(request_pairs)
        for route, bids in request_routes.items():
            route_pairs[route] += len(bids)
        seed_supported_pairs += len(request_pairs) * len(agent_ids)
    issues = [{'source': source_id, **issue} for source_id, syntax in parsed.items() for issue in syntax['issues']]
    issues.extend({'source': agent['source'], 'kind': 'unsupported_agent_source'} for agent in agents
                  if metadata[agent['source']][0] is None)
    expanded_operations = len(operations)
    retained = sorted(selected_b | {request['a'] for request in requests})
    remap = {old: new for new, old in enumerate(retained)}
    operations = [operations[identity] for identity in retained]
    for request in requests:
        request['a'] = remap[request['a']]
    for binding in bindings:
        binding['b'] = [[remap[bid], slot] for bid, slot in binding['b']]
    return {'operations': operations, 'requests': requests, 'bindings': bindings,
            'unresolved': unresolved, 'issues': issues,
            'metrics': {'mode': mode, 'endpoint_expansion': endpoint_expansion,
                        'agents': len(agents), 'a_operations': len(supports),
                        'operation_agent_supports': sum(len(rows) for rows in supports.values()),
                        'source_versions': len(sources), 'parsed_source_versions': len(parsed),
                        'parsed_contents': len(syntax_cache), 'parsed_bytes': parsed_bytes,
                        'parse_seconds': parse_seconds, 'scanned_bytes': scanned_bytes,
                        'query_seconds': query_done - started,
                        'signature_index_seconds': signatures_done - query_done,
                        'a_port_expansion_seconds': a_ports_done - signatures_done,
                        'b_prefilter_seconds': prefilter_seconds,
                        'b_port_expansion_seconds': b_port_seconds,
                        'port_expansion_seconds': ports_done - query_done,
                        'posting_seconds': postings_done - ports_done,
                        'domain_seconds': perf_counter() - postings_done,
                        'evidence_carriers': evidence_carriers,
                        'semantic_carriers': semantic_carriers,
                        'carrier_postings': carrier_postings,
                        'carrier_comparisons': carrier_comparisons,
                        'available_operations': available_operations,
                        'expanded_operations': expanded_operations,
                        'b_operations_expanded': full_b_expansions,
                        'operations_not_expanded': available_operations - expanded_operations,
                        'returned_operations': len(operations),
                        'matched_b_operations': len(selected_b), 'matched_b_units': len(selected_units),
                        'concrete_operation_pairs': concrete_pairs,
                        'concrete_unit_pairs': sum(domain.bit_count() for domain in unit_domains.values()),
                        'seed_supported_operation_pairs': seed_supported_pairs,
                        'route_operation_pairs': dict(sorted(route_pairs.items())),
                        'binding_domains': len(bindings), 'unresolved_slots': len(unresolved),
                        'elapsed_seconds': perf_counter() - started}}
