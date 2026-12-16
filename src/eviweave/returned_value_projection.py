"""Owned Go return values and their existing F consumer input relations.

This is a bounded material projection, not a second call or host-flow model.
Calls bind only through F targets or recovered source-return edges. Callable
captures retain existing F lexical cells and explicit unknown invocation.
"""
from collections import defaultdict

from .source_return_shapes import _ports, _read_refs


def _span(ast):
    return [ast.start_byte, ast.end_byte]


class ReturnedValueProjection:
    def __init__(self, shapes, recovery, owned_source):
        self.shapes, self.bridge, self.owned_source = shapes, shapes.bridge, owned_source
        self.cache, self.projections, self.unresolved = {}, [], []
        self.return_calls = defaultdict(list)
        for graph in recovery['state_graphs']:
            for edge in graph['edges']:
                key = edge['call']['source'], tuple(edge['call']['range'])
                if edge['callee'] not in self.return_calls[key]:
                    self.return_calls[key].append(edge['callee'])

    def _declaration(self, source, scope, package):
        graph = self.bridge.source_graph(source)
        return {'source': source, 'path': self.bridge.sources[source]['path'],
                'sha256': self.bridge.sources[source]['sha256'], 'range': _span(scope['ast']),
                'package': package, 'owner': '', 'name': scope['name']}

    def _target(self, source, operation, package):
        recovered = self.return_calls[source, tuple(operation['expression_range'])]
        if recovered:
            return recovered[0] if len(recovered) == 1 else None
        graph = self.bridge.source_graph(source)
        targets = operation['targets']
        if len(targets) != 1:
            return None
        return self._declaration(source, graph.scopes[targets[0]['scope']], package)

    def project(self, program, declaration, output_slot):
        key = program['id'], declaration['source'], tuple(declaration['range']), output_slot
        if key in self.cache:
            return self.cache[key]
        references = defaultdict(lambda: defaultdict(set))
        unknown, active = [], set()
        environments, value_active = {}, set()

        def resolve(term, environment):
            if not isinstance(term, tuple):
                return term
            if term and term[0] == 'formal':
                return environment.get(term[1], ('source_formal', term[1]))
            if term and term[0] in {'captured_value', 'captured_callable'}:
                return 'source_capture' if term[0] == 'captured_value' else 'source_callable_target', term[1]
            return tuple(resolve(child, environment) for child in term)

        def own(source, kind, refs):
            supplied = self.owned_source(program, source)[kind]
            refs = set(refs)
            if not refs <= supplied:
                unknown.append({'reason': 'provider_fact_not_supplied_by_B', 'source': source,
                                'kind': kind, 'refs': sorted(refs - supplied)})
                return False
            references[source][kind].update(refs)
            return True

        def scope_owned(receipt):
            _, scope = self.shapes._scope(receipt)
            return own(receipt['source'], 'scope_refs', [scope['id']])

        def context(receipt, slot, captures=(), expressions=(), extra_statements=()):
            if not scope_owned(receipt):
                return None
            source = receipt['source']
            result = self.shapes.project(receipt, slot, captures=dict(captures), expressions=expressions,
                                         extra_statements=extra_statements)
            if result is None:
                unknown.append({'reason': 'provider_output_slot_not_projected', 'declaration': receipt,
                                'output_slot': slot})
                return None
            statements = {s for path in result['return_paths'] for s in path['statement_refs']}
            statements.update(result['dependency_statement_refs'])
            statements.update(extra_statements)
            definitions = result['dependency_definition_refs']
            if not (own(source, 'statement_refs', statements)
                    and own(source, 'definition_refs', definitions)):
                return None
            unknown.extend({'reason': reason, 'declaration': receipt}
                           for reason in result['unresolved_syntax'])
            return result

        def expression(receipt, ast, captures=()):
            result = context(receipt, 0, captures, [ast])
            scope = self.shapes._scope(receipt)[1]
            environment = environments.get((receipt['source'], scope['id']), {})
            return None if result is None else resolve(result['expression_shapes'][0], environment)

        def lexical_captures(receipt):
            source = receipt['source']
            graph, scope = self.shapes._scope(receipt)
            shared, _, definitions, _ = self.shapes._facts(source)
            captures, bindings = [], {}
            used_cells = []
            for cell in shared['behavior']['cells']:
                uses = [u for u in cell['uses'] if receipt['range'][0] <= u['range'][0]
                        < u['range'][1] <= receipt['range'][1]]
                binding = tuple(cell['binding'])
                control_use = any(binding in node['uses'] for node in graph.nodes if node['scope'] == scope['id'])
                if not (uses or control_use) or binding[0] in {0, scope['id']}:
                    continue
                used_cells.append(cell)
            captured_bindings = {tuple(cell['binding']) for cell in used_cells}
            for cell in used_cells:
                binding = tuple(cell['binding'])
                owner = graph.scopes[binding[0]]
                owner_receipt = self._declaration(source, owner, receipt['package'])
                parameters = [graph.text(n) for p in owner['ast'].child_by_field_name('parameters').named_children
                              for n in p.children_by_field_name('name')]
                matching = [definitions[d] for d in cell['definitions']]
                if binding[1] in parameters:
                    i = parameters.index(binding[1])
                    nominal = environments.get((source, owner['id']), {}).get(i, ('source_formal', i))
                else:
                    relevant = {d['statement'] for d in definitions.values()
                                if tuple(d['binding']) in captured_bindings}
                    local = self.shapes.local_bindings(source, binding[0], relevant, bindings=captured_bindings)
                    if local is None:
                        unknown.append({'reason': 'provider_capture_local_position_unresolved',
                                        'source': source, 'binding': binding})
                        return None, None
                    nominal = ('lexical_local', local.index(binding)) if binding in local else ('lexical_unknown',)
                if not own(source, 'definition_refs', [d['id'] for d in matching]):
                    return None, None
                values = []
                for definition in matching:
                    if definition['value_range'] is None:
                        if definition['value_kind'] != 'parameter':
                            statement = graph.nodes[definition['statement']]['ast']
                            declared = context(owner_receipt, 0, expressions=[statement],
                                               extra_statements=[definition['statement']])
                            if declared is None:
                                return None, None
                            values.append(declared['expression_shapes'][0])
                        continue
                    a, b = definition['value_range']
                    ast = graph.root.descendant_for_byte_range(a, b - 1)
                    part = value(owner_receipt, ast)
                    if part is None:
                        return None, None
                    values.append(part)
                captured = ('lexical_cell_may_values', nominal, tuple(sorted(set(values), key=repr))) if values else nominal
                bindings[binding] = captured
                captures.append(captured)
            return tuple(sorted(captures, key=repr)), bindings

        def returned(receipt, slot, environment=None):
            state = receipt['source'], tuple(receipt['range']), slot
            if state in active:
                unknown.append({'reason': 'provider_return_cycle', 'declaration': receipt, 'output_slot': slot})
                return None
            active.add(state)
            graph, scope = self.shapes._scope(receipt)
            environment_key = receipt['source'], scope['id']
            previous = environments.get(environment_key)
            environments[environment_key] = {} if environment is None else environment
            result = context(receipt, slot)
            if result is None:
                active.remove(state)
                if previous is None:
                    del environments[environment_key]
                else:
                    environments[environment_key] = previous
                return None
            source, alternatives = receipt['source'], []
            for path, pieces in zip(result['return_paths'], result['path_shapes'], strict=True):
                a, b = path['value_range']
                ast = graph.root.descendant_for_byte_range(a, b - 1)
                part = value(receipt, ast, slot)
                if part is not None:
                    conditions = tuple(resolve(piece, environments[environment_key])
                                       for statement, piece in zip(path['statement_refs'], pieces, strict=True)
                                       if statement != path['return_statement'])
                    alternatives.append(('source_value_conditions', conditions, part) if conditions else part)
            active.remove(state)
            if previous is None:
                del environments[environment_key]
            else:
                environments[environment_key] = previous
            if not alternatives:
                return None
            values = []
            for part in alternatives:
                values.extend(part[1] if part[0] == 'may_return_values' else [part])
            return 'may_return_values', tuple(sorted(set(values), key=repr))

        def value(receipt, ast, slot=0):
            source = receipt['source']
            graph, scope = self.shapes._scope(receipt)
            _, _, definitions, operations = self.shapes._facts(source)
            syntax = expression(receipt, ast)
            if syntax is None:
                return None
            if ast.type == 'composite_literal':
                entries = []
                for member in ast.child_by_field_name('body').named_children:
                    if member.type != 'keyed_element':
                        continue
                    key_ast = member.child_by_field_name('key').named_children[0]
                    child = member.child_by_field_name('value').named_children[0]
                    if key_ast.type not in {'interpreted_string_literal', 'raw_string_literal'}:
                        continue
                    part = value(receipt, child)
                    if part is not None:
                        entries.append((key_ast.type, graph.text(key_ast), part))
                declared = expression(receipt, ast.child_by_field_name('type'))
                return ('literal_members', declared, tuple(entries)) if entries else None
            if ast.type == 'func_literal':
                literal_scope = next(s for s in graph.scopes if _span(s['ast']) == _span(ast))
                literal = self._declaration(source, literal_scope, receipt['package'])
                captures, bindings = lexical_captures(literal)
                if bindings is None:
                    return None
                body = context(literal, 0, bindings.items())
                if body is None:
                    return None
                formals = [n for p in literal_scope['ast'].child_by_field_name('parameters').named_children
                           for n in p.children_by_field_name('name')]
                inputs = {i: ('callable_input', i) for i in range(len(formals))}
                return ('callable_value', resolve(body['shape'], inputs), captures, 'invocation_not_established')
            if ast.type == 'call_expression':
                operation = operations[tuple(_span(ast))]
                if not own(source, 'operation_refs', [operation['id']]):
                    return None
                target = self._target(source, operation, receipt['package'])
                if target is None:
                    unknown.append({'reason': 'provider_call_target_not_source_bound',
                                    'source': source, 'operation': operation['id']})
                    return None
                target_graph, target_scope = self.shapes._scope(target)
                names = [target_graph.text(n) for p in target_scope['ast'].child_by_field_name('parameters').named_children
                         for n in p.children_by_field_name('name')]
                _, _, target_defs, _ = self.shapes._facts(target['source'])
                arguments = {}
                for i, port in enumerate(operation['arguments']):
                    if i >= len(names):
                        unknown.append({'reason': 'provider_variadic_arguments_not_instantiated',
                                        'source': source, 'operation': operation['id']})
                        return None
                    formal, = [d for d in target_defs.values() if d['value_kind'] == 'parameter'
                               and d['binding'] == [target_scope['id'], names[i]]]
                    if not (own(target['source'], 'definition_refs', [formal['id']])
                            and own(source, 'port_refs', [(operation['id'], port['role'])])):
                        return None
                    actual_ast = graph.root.descendant_for_byte_range(port['range'][0], port['range'][1] - 1)
                    actual = value(receipt, actual_ast)
                    arguments[i] = expression(receipt, actual_ast) if actual is None else actual
                return returned(target, slot, arguments)
            if ast.type == 'identifier':
                reads = [r for op in operations.values() for _, r in _read_refs(op) if r['range'] == _span(ast)]
                versions = {d for read in reads for d in read['definition_versions']}
                candidates = [definitions[d] for d in versions]
                if not candidates:
                    binding = list(graph._binding(scope['id'], graph.text(ast)))
                    candidates = [d for d in definitions.values() if d['binding'] == binding]
                parts = []
                for definition in candidates:
                    if not own(source, 'definition_refs', [definition['id']]):
                        return None
                    if definition['value_range'] is not None:
                        if definition['id'] in value_active:
                            unknown.append({'reason': 'provider_value_definition_cycle',
                                            'source': source, 'definition': definition['id']})
                            continue
                        value_active.add(definition['id'])
                        a, b = definition['value_range']
                        part = value(receipt, graph.root.descendant_for_byte_range(a, b - 1))
                        value_active.remove(definition['id'])
                    else:
                        scopes = [s for s in graph.scopes if definition['value_kind'] != 'parameter'
                                  and _span(s['ast']) == definition['range']
                                  and s['ast'].type == 'function_declaration']
                        body = (context(self._declaration(source, scopes[0], receipt['package']), 0)
                                if len(scopes) == 1 else None)
                        formals = ([] if not scopes else [n for p in scopes[0]['ast'].child_by_field_name('parameters').named_children
                                                         for n in p.children_by_field_name('name')])
                        inputs = {i: ('callable_input', i) for i in range(len(formals))}
                        part = ('named_callable_value', resolve(body['shape'], inputs)) if body is not None else None
                    if part is not None:
                        parts.append(part)
                if parts:
                    return ('bound_callable_value', tuple(sorted(set(parts), key=repr)))
            return syntax

        shape = returned(declaration, output_slot)
        def callable_content(part):
            return (isinstance(part, tuple) and (part and isinstance(part[0], str)
                    and part[0] in {'callable_value', 'named_callable_value'}
                    or any(callable_content(child) for child in part)))
        ref = None
        if shape is not None and callable_content(shape):
            ref = len(self.projections)
            self.projections.append({'A_independent': True, 'B': program['id'],
                'declaration': declaration, 'output_slot': output_slot, 'shape': shape,
                'references': {s: {k: sorted(v) for k, v in kinds.items()} for s, kinds in references.items()},
                'unknowns': unknown, 'certainty': 'owned_source_values_not_execution_or_difference'})
        self.cache[key] = ref
        self.unresolved.extend({'B': program['id'], **row} for row in unknown)
        return ref

    def consumer_inputs(self, program, call, output_slot, owned):
        """Use F's exact result definition versions; never reconstruct host flow."""
        source = call['source']
        shared, _, definitions, operations = self.shapes._facts(source)
        operation = operations.get(tuple(call['range']))
        if operation is None or operation['kind'] != 'call' or operation['id'] not in owned['operation_refs']:
            return {'consumers': [], 'reason': 'provider_A_call_not_owned_or_not_indexed'}
        versions = operation['result']['definitions']
        if output_slot != 0 or len(versions) != 1:
            return {'consumers': [], 'reason': 'provider_result_slot_definition_unresolved'}
        definition = definitions[versions[0]]
        if definition['id'] not in owned['definition_refs']:
            return {'consumers': [], 'reason': 'provider_A_result_definition_not_owned'}
        consumers = []
        for consumer in shared['behavior']['operations']:
            if consumer['kind'] != 'call' or consumer['id'] not in owned['operation_refs']:
                continue
            for port in _ports(consumer):
                if (consumer['id'], port['role']) in owned['port_refs'] and port['definition_versions'] == versions:
                    consumers.append({'operation': consumer['id'], 'input_slot': port['role'],
                                      'definition': definition['id'], 'range': port['range']})
        return {'producer_operation': operation['id'], 'result': operation['result']['id'],
                'output_slot': output_slot, 'definition': definition['id'], 'consumers': consumers,
                'certainty': 'existing_F_source_definition_to_input_not_invocation'}
