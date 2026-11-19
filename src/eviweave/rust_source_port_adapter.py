"""Candidate-only Rust source connections anchored to existing public ports.

Source helper closures do not enter ``program_profile``: they retain their
original source coordinates. This adapter uses their declared call paths to
offer an existing B input condition at an existing A public input port. A
shared exact consumer parameter is a compatibility candidate, not a def-use,
execution, equivalence, or oracle assertion.
"""
from collections import defaultdict, deque

from .anchors import _parser
from .directed_index import _grammar


def freeze(value):
    return tuple(freeze(x) for x in value) if isinstance(value, (list, tuple)) else value


def source_key(receipt):
    return receipt['source'], receipt['start'], receipt['end']


def closed_span(program, receipt):
    offset = 0
    for start, end in program['ranges']:
        if start <= receipt['start'] < receipt['end'] <= end:
            return offset + receipt['start'] - start, offset + receipt['end'] - start
        offset += end - start + 1
    raise ValueError('Source entry call lies outside its named program')


def _nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


class FormalOccurrenceIndex:
    """Conservative, explicit syntactic forwarding; no implicit def-use.

An exact argument identifier (optionally borrowed) can name an incoming
formal. Declarations that might shadow that name conservatively stop this
route. Expressions, destructuring, local aliases and dispatch are unresolved.
"""
    def __init__(self, sources):
        self.sources = sources
        self.trees = {}

    def node(self, receipt):
        sid = receipt['source']
        if sid not in self.trees:
            raw = self.sources[sid]['text'].encode()
            self.trees[sid] = _parser(_grammar(self.sources[sid]['path'])).parse(raw).root_node
        return self.trees[sid].descendant_for_byte_range(receipt['start'], receipt['end'] - 1)

    def formal_name(self, receipt):
        node = self.node(receipt)
        if node.type == 'self_parameter':
            return 'self'
        if node.type != 'parameter':
            return None
        pattern = node.child_by_field_name('pattern')
        return pattern.text.decode() if pattern is not None and pattern.type == 'identifier' else None

    def argument_name(self, receipt, caller):
        node = self.node(receipt)
        while node.type == 'reference_expression':
            node = node.child_by_field_name('value')
        if node.type not in {'identifier', 'self'}:
            return None
        name = node.text.decode()
        definition = self.node(caller)
        for declaration in _nodes(definition):
            if declaration.start_byte >= receipt['start']:
                continue
            if declaration.type in {'let_declaration', 'closure_parameters', 'for_expression',
                                    'match_arm', 'let_condition'}:
                pattern = declaration.child_by_field_name('pattern')
                # Closure parameter syntax differs from function parameters.
                pattern = declaration if declaration.type == 'closure_parameters' else pattern
                if pattern is not None and any(part.type == 'identifier' and part.text.decode() == name
                                               for part in _nodes(pattern)):
                    return None
        return name


def source_paths(connection, occurrences):
    """Recover shortest declared call paths from each exact program entry."""
    entries = connection['entry_calls']
    edges = [*connection['internal_edges'], *connection['public_leaf_calls'],
             *connection['public_leaf_declared_calls']]
    definitions = {edge['definition']['id']: edge['definition'] for edge in [*entries, *edges]}
    outgoing = defaultdict(list)
    unresolved = []
    for edge in edges:
        # The shared Rust resolver names callers by definition ID. Resolve that
        # identity against this recorded call graph, retaining its exact source.
        owner = definitions[edge['caller']]
        outgoing[source_key(owner)].append(edge)
    answer = []
    for entry in entries:
        initial = {source_key(binding['parameter']): binding['argument_position']
                   for binding in entry['ports']['bindings'] if binding['slot'] != 'receiver'}
        pending = deque([(entry, [entry], initial)])
        seen = set()
        while pending:
            edge, path, forwarding = pending.popleft()
            identity = source_key(edge['definition'])
            if identity in seen:
                continue
            seen.add(identity)
            for binding in edge['ports']['bindings']:
                if binding['slot'] == 'receiver':
                    continue
                answer.append({'entry': entry, 'edges': path,
                    'consumer': edge['definition'], 'consumer_parameter': binding['parameter'],
                    'consumer_slot': binding['slot'],
                    'entry_argument_position': forwarding.get(source_key(binding['parameter'])),
                    'forwarding_basis': 'direct_unshadowed_formal_spelling_occurrence'
                        if source_key(binding['parameter']) in forwarding else
                        'call_path_only_input_value_unresolved'})
            incoming_names = {occurrences.formal_name(binding['parameter']): forwarding[source_key(binding['parameter'])]
                              for binding in edge['ports']['bindings']
                              if source_key(binding['parameter']) in forwarding
                              and occurrences.formal_name(binding['parameter']) is not None}
            for child in outgoing[identity]:
                propagated = {}
                for binding in child['ports']['bindings']:
                    name = occurrences.argument_name(binding['argument'], edge['definition'])
                    if name in incoming_names:
                        propagated[source_key(binding['parameter'])] = incoming_names[name]
                pending.append((child, [*path, child], propagated))
    return answer, unresolved


def _input_roots(row, input_port):
    """Map an actual entry argument onto roots already present in projection."""
    for target in row['targets']:
        if target == row['api']:
            yield target, input_port, {'basis': 'same_public_operation_argument', 'source_port': input_port}
        elif row['target_bindings'].get(target):
            for binding in row['target_bindings'][target]:
                yield target, binding['root_port'], binding
        elif target[0] == 'public_option':
            for source in row['receipt'].get('public_option_sources', ()):
                if source['option'] == target[1] and source['port'] == input_port:
                    yield target, source['port'], {'basis': 'public_option_source', 'source': source}
        elif target[0] == 'public_field':
            for source in row['receipt'].get('public_field_sources', ()):
                if source['field'] == target[1] and source['port'] == input_port:
                    yield target, source['port'], {'basis': 'public_field_source', 'source': source}


def prepare_rust_source_ports(programs, projection, connections, sources):
    """Return source paths, existing-root routes, and supplied donor facts.

All repeated receipts are table references. No helper is made a new program,
target, operation profile, observer, or implicit second B endpoint.
"""
    indices = {program['id']: index for index, program in enumerate(programs)}
    occurrences = FormalOccurrenceIndex(sources)
    paths, routes, donor_facts, issues, implementation_support = [], [], [], [], []
    supported_implementations = set()
    for connection in connections:
        if connection['program'] not in indices:
            continue
        index = indices[connection['program']]
        program = programs[index]
        located = defaultdict(list)
        for rows in projection['programs'][index].values():
            for row in rows:
                for span in row['receipt']['operation_ranges']:
                    located[tuple(span)].append(row)
        recovered, unresolved = source_paths(connection, occurrences)
        issues.extend({'program': program['id'], **issue} for issue in unresolved)
        entry_rows = {}
        facts_for_row = {}
        for path in recovered:
            entry = path['entry']
            span = closed_span(program, entry['call'])
            if span not in entry_rows:
                entry_rows[span] = located[span]
                if not located[span]:
                    issues.append({'program': program['id'], 'reason': 'entry_profile_unresolved',
                                   'source_call': entry['call'], 'closed_range': span})
            path_index = len(paths)
            paths.append({'program': index, 'entry_closed_range': span, **path})
            consumer = path['consumer']['id'], source_key(path['consumer_parameter'])
            for row in entry_rows[span]:
                row_key = row['api'], row['profile']
                for binding in entry['ports']['bindings']:
                    if binding['slot'] == 'receiver':
                        continue
                    entry_port = 'arg' + str(binding['argument_position'])
                    for target, root, root_binding in _input_roots(row, entry_port):
                        key = index, span, path['consumer']['id'], freeze(target), root
                        if key not in supported_implementations:
                            supported_implementations.add(key)
                            implementation_support.append({'program': index, 'path': path_index,
                                'target': target, 'port': root, 'root_binding': root_binding,
                                'status': 'declared_implementation_path_material',
                                'not_claimed': 'A typed observer, data-flow link, or executed behavior.'})
                if row_key not in facts_for_row:
                    facts_for_row[row_key] = []
                    supports = {freeze(fact): freeze(spans) for fact, spans in
                                [*row['receipt']['input_sources'], *row['receipt']['embedded_sources']]}
                    for port, atoms in row['ports']:
                        for atom in atoms:
                            if atom[0] != 'condition' or not supports.get(freeze(atom[1])):
                                continue
                            fact_index = len(donor_facts)
                            donor_facts.append({'program': index, 'api': row['api'], 'profile': row['profile'],
                                'port': port, 'atom': atom, 'support_ranges': supports[freeze(atom[1])],
                                'operation_ranges': row['receipt']['operation_ranges']})
                            facts_for_row[row_key].append(fact_index)
                paths[path_index].setdefault('donor_fact_indices', []).extend(facts_for_row[row_key])
                position = path['entry_argument_position']
                if position is None:
                    continue
                port = 'arg' + str(position)
                for target, root, binding in _input_roots(row, port):
                    routes.append({'program': index, 'path': path_index, 'consumer': consumer,
                        'target': target, 'port': root, 'entry_port': port,
                        'entry_profile': row['receipt'], 'root_binding': binding})
    return {'paths': paths, 'routes': routes, 'donor_facts': donor_facts, 'unresolved': issues,
            'implementation_support': implementation_support,
            'scope': 'source input compatibility candidates; no def-use or execution assertion'}


def rust_source_candidate_pairs(prepared, agent_indices):
    """Offer one concrete B through a shared exact consumer parameter.

The A root needs explicit formal-spelling forwarding. The B input retains its
original literal support and declared call path; any missing value forwarding
is exposed. Returned atoms can be passed to the existing external relation
adapter without introducing a source-specific target or objective group.
"""
    agents = set(agent_indices)
    donors = defaultdict(list)
    for index, path in enumerate(prepared['paths']):
        if path.get('donor_fact_indices'):
            consumer = path['consumer']['id'], source_key(path['consumer_parameter'])
            donors[consumer].append(index)
    pairs = defaultdict(list)
    unique = set()
    for route_index, route in enumerate(prepared['routes']):
        a = route['program']
        if a not in agents:
            continue
        for donor_path_index in donors[route['consumer']]:
            donor_path = prepared['paths'][donor_path_index]
            b = donor_path['program']
            if a == b:
                continue
            for fact_index in donor_path['donor_fact_indices']:
                fact = prepared['donor_facts'][fact_index]
                donor_position = donor_path['entry_argument_position']
                if donor_position is not None and fact['port'] != 'arg' + str(donor_position):
                    continue
                key = a, b, freeze(route['target']), route['port'], route['consumer'], freeze(fact['atom'])
                if key in unique:
                    continue
                unique.add(key)
                pairs[a, b].append({'target': route['target'], 'port': route['port'],
                    'atom': ('source_input_candidate', route['consumer'], freeze(fact['atom'])),
                    'receipt': {'A_route': route_index, 'B_path': donor_path_index, 'B_fact': fact_index,
                        'status': 'candidate_input_binding',
                        'donor_forwarding': donor_path['forwarding_basis'],
                        'not_claimed': 'Input value identity, executable substitution, lifecycle equality and oracle correctness.'}})
    return pairs
