"""Operation-centred S/I/O views on the existing, versioned slice graph.

Roles may overlap. Unclassified slice nodes remain readable; a role label is
never used to remove source. The signatures share structural comparison work,
not claims about equivalent executions or correct historical assertions.
"""
from collections import defaultdict
import hashlib
from .alignment import TermIndex
from .anchors import js_test_registration
from .relational_alignment import digest
from .slice_behavior import indexes


def _ports(operation):
    return ([operation['receiver']] if operation['receiver'] is not None else []) + operation['arguments']


def _phase(operation):
    return [[f['kind'], f.get('branch'), f.get('mode'), f.get('invocation')]
            for f in operation['frames']]


def _tokens(port):
    tokens = set()
    for read in [port, *port['reads']]:
        if read['value_identity'] is not None:
            tokens.add(('value', read['value_identity']))
        elif read['binding'] is not None:
            tokens.add(('cell', *read['binding']))
    return tokens


def _syntax(term, names, *, parameters=False):
    result, pending = [], [term]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            result.append(item)
            continue
        value = item.value
        if item.kind == 'reference':
            value = names.setdefault(value, len(names))
        elif parameters and item.kind in {
            'integer', 'float', 'integer_literal', 'float_literal', 'number',
            'string', 'string_literal', 'raw_string_literal', 'interpreted_string_literal',
        }:
            value = '<value>'
        result.append([item.kind, value, len(item.children)])
        for role, child in reversed(item.children):
            pending.extend((child, role))
    return result


def operations_for_view(graph, selected_nodes):
    behavior, _ = indexes(graph)
    selected = set(selected_nodes)
    return [op for op in behavior.operations if op['statement'] in selected]


class ProjectionIndex:
    """Reuse behavior/flow indices for all criteria in one source version."""

    def __init__(self, graph):
        self.graph = graph
        self.behavior, self.relations = indexes(graph)
        self.terms = TermIndex(graph)
        self.operations = {op['id']: op for op in self.behavior.operations}
        self.definitions = {d['id']: d for d in self.behavior.definitions}
        self.domains = {}
        self.projection_bodies = {}
        self.incoming, self.outgoing = defaultdict(list), defaultdict(list)
        for edge in self.relations.edges:
            self.incoming[edge['to']].append(edge)
            self.outgoing[edge['from']].append(edge)
        observed_scopes = {op['scope'] for op in self.operations.values()
                           if op['observation'] is not None}
        self.observers = {op['id'] for op in self.operations.values()
                          if op['observation'] is not None or op['name'] in {
                              'equal', 'notEqual', 'strictEqual', 'deepEqual', 'assertEquals'} or any(
                              target['scope'] in observed_scopes for target in op['targets'])}
        self.wrappers = {op['id'] for op in self.operations.values() if op['kind'] == 'call'
                         and js_test_registration(graph.raw, graph.root.descendant_for_byte_range(
                             op['expression_range'][0], op['expression_range'][1]-1)) is not None}

    def _domain(self, selected):
        key = tuple(sorted(selected))
        if key not in self.domains:
            visible_ops = {k for k, op in self.operations.items() if op['statement'] in selected}
            visible_defs = {k for k, d in self.definitions.items() if d['statement'] in selected}
            cells = {edge['to'] for k in visible_defs for edge in self.outgoing[k]
                     if edge['kind'] == 'lexical_cell_definition'}
            identities, values, bindings = [], {}, {}
            for k in sorted(visible_ops, key=lambda k: (self.operations[k]['expression_range'], k)):
                for port in _ports(self.operations[k]):
                    for read in [port, *port['reads']]:
                        value, binding = read['value_identity'], read['binding']
                        identities.append({
                            'operation': k, 'role': port['role'], 'range': read['range'],
                            'cell': None if binding is None else bindings.setdefault(tuple(binding), len(bindings)),
                            'value': None if value is None else values.setdefault(value, len(values)),
                            'kind': read['identity_kind'], 'captured': 'lexical_cell' in read,
                            'unknowns': read['unknowns']})
            topology = [[r['role'], r['cell'], r['value'], r['kind'], r['captured']] for r in identities]
            self.domains[key] = {
                'nodes': [{'id': n, 'ranges': self.graph.nodes[n]['ranges']} for n in key],
                'identity': identities, 'identity_topology': digest(topology),
                'operations': visible_ops, 'definitions': visible_defs, 'cells': cells}
        return self.domains[key]

    def _syntax_span(self, span, names, *, parameters=False):
        term = self.terms.term(span)
        if term.kind != 'source_interval':
            return _syntax(term, names, parameters=parameters)
        # F excludes nested bodies from a declaration's retained ranges. The
        # resulting header interval is not itself an AST node; normalize its
        # contained tokens rather than treating variable names as opaque text.
        start, end = span
        pending = [self.graph.root.descendant_for_byte_range(start, end - 1)]
        pieces = []
        while pending:
            node = pending.pop()
            if node.end_byte <= start or end <= node.start_byte:
                continue
            if start <= node.start_byte and node.end_byte <= end:
                pieces.append(self.terms.term([node.start_byte, node.end_byte]))
            else:
                pending.extend(reversed(node.children))
        return ['source_interval_tokens', *[_syntax(piece, names, parameters=parameters) for piece in pieces]]

    def _walk(self, seeds, adjacency, visible, *, stop=()):
        seen, pending = set(), list(seeds)
        stop = set(stop)
        while pending:
            item = pending.pop()
            if item in seen or item not in visible:
                continue
            seen.add(item)
            if item in stop:
                continue
            for edge in adjacency[item]:
                pending.append(edge['from'] if adjacency is self.incoming else edge['to'])
        return seen

    def _observation(self, op, root):
        graph = self.graph
        span = op['expression_range']
        ast = graph.root.descendant_for_byte_range(span[0], span[1] - 1)
        observed, expected, predicate = [], [], None
        args = op['arguments']
        if op['ast_type'] == 'macro_invocation' and not args:
            arguments = next(n for n in ast.named_children if n.type == 'token_tree')
            parts, start = [], arguments.start_byte + 1
            for child in arguments.children[1:-1]:
                if graph.text(child) == ',':
                    parts.append([start, child.start_byte])
                    start = child.end_byte
            parts.append([start, arguments.end_byte - 1])
            for part in parts:
                while part[0] < part[1] and graph.raw[part[0]:part[0]+1].isspace():
                    part[0] += 1
                while part[0] < part[1] and graph.raw[part[1]-1:part[1]].isspace():
                    part[1] -= 1
            parts = [part for part in parts if part[0] < part[1]]
            observed, expected = parts[:1], parts[1:2] if op['name'] in {'assert_eq', 'assert_ne'} else []
            predicate = op['name']
        elif op['kind'] == 'assert':
            expression = ast.named_children[0]
            children = expression.named_children
            operator = expression.child_by_field_name('operator')
            if expression.type == 'comparison_operator' or (
                    operator is not None and graph.text(operator) in {'==', '!=', '===', '!==', '<', '<=', '>', '>='}):
                observed = [[children[0].start_byte, children[0].end_byte]]
                expected = [[child.start_byte, child.end_byte] for child in children[1:]]
                predicate = (graph.text(operator) if operator is not None else
                             graph.raw[children[0].end_byte:children[1].start_byte].decode().strip())
            else:
                observed = [[expression.start_byte, expression.end_byte]]
                predicate = 'truthy'
        elif op['name'] in {'toBe', 'toEqual', 'toStrictEqual', 'toThrow'} and op['receiver'] is not None:
            receiver = op['receiver']['range']
            receiver_ast = graph.root.descendant_for_byte_range(receiver[0], receiver[1] - 1)
            operands = receiver_ast.child_by_field_name('arguments')
            if operands is not None:
                observed = [[n.start_byte, n.end_byte] for n in operands.named_children]
            else:
                observed = [list(receiver)]
            expected = [p['range'] for p in args]
            predicate = op['name']
        elif op['name'] in {'Equal', 'NotEqual'} and len(args) >= 3:
            observed, expected, predicate = [args[2]['range']], [args[1]['range']], op['name']
        elif op['name'] in {'equal', 'notEqual', 'strictEqual', 'deepEqual', 'assertEquals'} and len(args) >= 2:
            observed, expected, predicate = [args[0]['range']], [args[1]['range']], op['name']
        else:
            observed = [p['range'] for p in args]
            predicate = op['name']
        if op['scope'] != root['scope']:
            position = 'different_frame'
        elif span[1] <= root['expression_range'][0]:
            position = 'source_before_root'
        elif span[0] >= root['expression_range'][1]:
            position = 'source_after_root'
        else:
            position = 'contains_root'
        return {'operation': op['id'], 'range': span, 'q': observed, 'p': predicate,
                'e': expected, 'phase': _phase(op), 'position': position,
                'activation': 'not_established',
                'kind': 'source_observation' if op['observation'] is not None else 'callee_observation_candidate'}

    def project(self, selected_nodes, root_operation, *, view_id=None, context=None):
        """Share one immutable graph projection across historical contexts."""
        selected = tuple(sorted(set(selected_nodes)))
        key = selected, root_operation
        if key not in self.projection_bodies:
            self.projection_bodies[key] = self._project(selected, root_operation)
        return {**self.projection_bodies[key], 'id': view_id, 'context': context}

    def _project(self, selected_nodes, root_operation):
        graph = self.graph
        selected = set(selected_nodes)
        root = self.operations[root_operation]
        assert root['statement'] in selected, 'A projection criterion must belong to its slice'
        domain = self._domain(selected)
        visible_ops, visible_defs, cells = domain['operations'], domain['definitions'], domain['cells']
        visible = visible_ops | visible_defs | cells
        root_ports = _ports(root)
        input_seeds = {d for p in root_ports for read in [p, *p['reads']]
                       for d in read['definition_versions']}
        input_seeds.update(producer for p in root_ports for producer in p.get('producer_operations', []))
        input_entities = self._walk(input_seeds, self.incoming, visible)
        root_tokens = set().union(*(_tokens(p) for p in root_ports)) if root_ports else set()
        root_tokens.add(('value', root['result']['id']))
        root_tokens.update(('value', self.definitions[d]['value_identity'])
                           for d in root['result']['definitions']
                           if self.definitions[d]['value_identity'] is not None)
        forward = self._walk([root_operation, *root['result']['definitions']], self.outgoing, visible)
        observations = []
        for key in sorted(visible_ops & self.observers,
                          key=lambda k: self.operations[k]['expression_range']):
            op = self.operations[key]
            tokens = set().union(*(_tokens(p) for p in _ports(op))) if _ports(op) else set()
            macro_state = (op['ast_type'] == 'macro_invocation' and
                           root['statement'] in graph.nodes[op['statement']]['state'])
            if key == root_operation or key in forward or tokens & root_tokens or macro_state:
                observation = self._observation(op, root)
                observation['connection_basis'] = ('statement_state_dependency' if macro_state else
                                                    'result_flow' if key in forward else 'shared_value_or_cell')
                observations.append(observation)
        observation_entities = self._walk([o['operation'] for o in observations], self.incoming,
                                          visible, stop=input_seeds | {root_operation})
        input_nodes = {self.operations[k]['statement'] if k in self.operations else
                       self.definitions[k]['statement'] for k in input_entities if k not in cells}
        if root_ports:
            input_nodes.add(root['statement'])
        setup_nodes, pending = set(), list(graph.nodes[root['statement']]['data'] |
                                           graph.nodes[root['statement']]['state'] |
                                           graph.nodes[root['statement']]['control'])
        while pending:
            node = pending.pop()
            if node in setup_nodes or node not in selected:
                continue
            setup_nodes.add(node)
            pending.extend(graph.nodes[node]['data'] | graph.nodes[node]['state'] |
                           graph.nodes[node]['control'])
        observation_nodes = {self.operations[k]['statement'] if k in self.operations else
                             self.definitions[k]['statement'] for k in observation_entities if k not in cells}
        role_nodes = {'setup': sorted(setup_nodes), 'input': sorted(input_nodes),
                      'observation': sorted(observation_nodes)}
        role_nodes['unclassified'] = sorted(selected - set().union(*(set(v) for v in role_nodes.values())))
        ports = []
        for port in root_ports:
            starts = {d for read in [port, *port['reads']] for d in read['definition_versions']}
            starts.update(port.get('producer_operations', []))
            reached = self._walk(starts, self.incoming, visible)
            ports.append({**port, 'producer_names': sorted({self.operations[k]['name'] for k in reached
                                                           if k in self.operations and self.operations[k]['name']}),
                          'visible_definitions': sorted(starts & visible_defs)})
        names = {}
        for port in root_ports:
            for read in [port, *port['reads']]:
                if read['binding'] is not None:
                    binding = read['binding']
                    names.setdefault(str(binding[0]) + ':' + binding[1], len(names))
        facts, shape_facts = {}, {}

        def fact(address, spans, extra=()):
            facts[address] = digest([extra, [self._syntax_span(span, names) for span in spans]])
            shape_facts[address] = digest([extra, [self._syntax_span(span, names, parameters=True) for span in spans]])

        for port in ports:
            fact('input:' + port['role'], [port['range']])
        for role in ('setup', 'input'):
            for number, node in enumerate(role_nodes[role]):
                fact(role + ':node:' + str(number), graph.nodes[node]['ranges'])
        for number, observation in enumerate(observations):
            extra = [observation['p'], observation['phase'], observation['position']]
            fact('observation:' + str(number), observation['q'] + observation['e'], extra)
        identities = domain['identity']
        facts['identity_topology'] = shape_facts['identity_topology'] = domain['identity_topology']
        facts['phase'] = shape_facts['phase'] = digest(_phase(root))
        external_conditions = []
        for number, guard in enumerate(root['guards']):
            if guard['statement'] in selected:
                fact('guard:' + str(number), [guard['range']], [guard['polarity']])
            else:
                external_conditions.append({'kind': 'guard', 'source': graph.source['id'],
                                            'range': guard['range'], 'polarity': guard['polarity'],
                                            'basis': 'outside_selected_slice'})
        relations = [number for number, edge in enumerate(self.relations.edges)
                     if edge['from'] in visible and edge['to'] in visible]
        relevant = input_entities | observation_entities | forward | {root_operation}
        outside = [number for number, edge in enumerate(self.relations.edges)
                   if ((edge['from'] in visible) != (edge['to'] in visible))
                   and (edge['from'] in relevant or edge['to'] in relevant)]
        query_ops = {self.operations[k]['name'] for k in visible_ops if self.operations[k]['name']
                     and self.operations[k]['kind'] in {'call', 'jsx_element'}
                     and k not in self.observers | self.wrappers}
        callee_ranges = {tuple(self.operations[k]['callee']['range']) for k in visible_ops
                         if self.operations[k]['callee'] is not None}
        fields = {self.operations[k]['name'] for k in visible_ops
                  if self.operations[k]['kind'].startswith(('member_', 'subscript_'))
                  and tuple(self.operations[k]['expression_range']) not in callee_ranges}
        fields.update(port['role'].split(':', 2)[2] for k in visible_ops
                      if self.operations[k]['kind'] == 'jsx_element'
                      for port in self.operations[k]['arguments'] if port['role'].startswith('property:'))
        symbols = {read['binding'][1] for k in visible_ops for p in _ports(self.operations[k])
                   for read in [p, *p['reads']] if read['binding'] is not None}
        result = {'source': graph.source['id'], 'path': graph.source['path'],
                  'mode': 'program', 'root': root_operation,
                  'operation': {'id': root_operation, 'kind': root['kind'], 'name': root['name'],
                                'range': root['expression_range'], 'scope': root['scope'],
                                'result': root['result'], 'ports': ports, 'phase': _phase(root),
                                'callback_values': root['callback_values'], 'targets': root['targets']},
                  'nodes': domain['nodes'],
                  'roles': role_nodes, 'observations': observations, 'identity': identities,
                  'relation_ids': relations, 'external_relation_ids': outside,
                  'external_conditions': external_conditions,
                  'facts': facts, 'shape_facts': shape_facts,
                  'query_terms': {'operations': sorted(query_ops), 'fields': sorted(fields),
                                  'constructors': sorted({name for p in ports for name in p['producer_names']}),
                                  'symbols': sorted(symbols)},
                  'unknowns': sorted({u for k in visible_ops for u in self.operations[k]['unknowns']} |
                                     {u for row in identities for u in row['unknowns']})}
        result['signature'] = digest([root['kind'], root['name'], shape_facts])
        result['exact_signature'] = digest([root['kind'], root['name'], facts])
        return result


def project_view(graph, selected_nodes, root_operation, *, view_id=None, context=None):
    return ProjectionIndex(graph).project(selected_nodes, root_operation, view_id=view_id, context=context)


def project_input(source, span=None, *, view_id=None):
    span = [0, len(source['raw'])] if span is None else list(span)
    signature = digest(['source_input', hashlib.sha256(source['raw'][span[0]:span[1]]).hexdigest()])
    return {'id': view_id, 'source': source['id'], 'path': source['path'],
            'context': source['context'], 'origin': source['origin'], 'mode': 'source_input',
            'ranges': [span], 'roles': {'input': [span]}, 'execution': 'not_established',
            'query_terms': {'operations': [], 'fields': [], 'constructors': [], 'symbols': []},
            'signature': signature, 'exact_signature': signature}


def same_operation_difference(left, right):
    a, b = left['operation'], right['operation']
    assert (a['kind'], a['name']) == (b['kind'], b['name']), 'Different APIs require a carrier connection'
    addresses = sorted(left['facts'].keys() | right['facts'].keys())
    changed = [key for key in addresses if left['facts'].get(key) != right['facts'].get(key)]
    exact = [[key, left['facts'].get(key), right['facts'].get(key)] for key in changed]
    shape = [[key, left['shape_facts'].get(key), right['shape_facts'].get(key)] for key in changed]
    return {'left': left['id'], 'right': right['id'], 'operation': [a['kind'], a['name']],
            'changed': changed, 'bundle': exact, 'signature': digest(shape),
            'parameter_only': bool(changed) and all(x[1] == x[2] for x in shape),
            'observation_only': bool(changed) and all(key.startswith('observation:') for key in changed)}


def carrier_connections(left, right):
    """Existing static value/cell connections, never a same-type-name proof."""
    if left['source'] != right['source'] or left['context'] != right['context']:
        return []
    producer, consumer = left['operation'], right['operation']
    outputs = set(producer['result']['definitions'])
    rows = []
    for port in consumer['ports']:
        if producer['id'] in port.get('producer_operations', []) or outputs & set(port['visible_definitions']):
            rows.append({'producer': producer['id'], 'consumer': consumer['id'],
                         'port': port['role'], 'kind': 'result_to_port',
                         'basis': 'static_definition_or_expression', 'execution': 'not_established'})
    if producer['kind'] in {'member_write', 'subscript_write'}:
        writes = [_tokens(p) for p in producer['ports'] if p['role'] == 'receiver']
        for port in consumer['ports']:
            if any(tokens & _tokens(port) for tokens in writes):
                rows.append({'producer': producer['id'], 'consumer': consumer['id'],
                             'port': port['role'], 'kind': 'shared_state_candidate',
                             'basis': 'same_source_cell_or_symbolic_value', 'execution': 'not_established',
                             'unknowns': [] if consumer['kind'] in {'member_read', 'subscript_read'}
                             and producer['name'] == consumer['name'] else ['consumer_read_of_written_field_not_established']})
    return rows


def cluster_packages(packages, projections):
    """Share query patterns while retaining each original material package."""
    groups = {}
    for package in packages:
        patterns = sorted(fact for fact in package['facts'] if not fact.startswith('exact:'))
        key = digest([sorted(projections[p]['signature'] for p in package['projections']), patterns])
        if key not in groups:
            groups[key] = {'signature': key, 'packages': []}
        groups[key]['packages'].append({'id': package['id'], 'materials': package['materials'],
                                        'projections': package['projections'], 'facts': package['facts'],
                                        'variant': digest([sorted(projections[p]['exact_signature']
                                                                 for p in package['projections']),
                                                           sorted(package['facts'])])})
    return list(groups.values())


def select_representatives(cluster, required_facts=()):
    """Only a single package's jointly supported facts satisfy a request."""
    required = set(required_facts)
    eligible = [p for p in cluster['packages'] if required <= set(p['facts'])]
    unique = {}
    for package in sorted(eligible, key=lambda p: (len(p['materials']), p['id'])):
        key = package['variant'], tuple(sorted(package['materials'])), tuple(sorted(package['facts']))
        if key not in unique:
            unique[key] = package
    return list(unique.values())
