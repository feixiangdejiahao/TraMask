"""Shared source/scope return-path normalization for supplied Go materials.

Source positions and F references remain receipts. Shape preserves nominal
nonlocal declarations and types, and only alpha-renames bound local values.
"""
from collections import defaultdict

from .program_bindings import GoBindings
from .source_parameter_relations import _nodes
from .source_return_ports import SCALARS


def _ports(operation):
    return [*operation['arguments'], *([operation['receiver']] if operation['receiver'] else []),
            *([operation['callee']] if operation['callee'] else [])]


def _read_refs(operation):
    for port in _ports(operation):
        if port['binding'] is not None:
            yield port['role'], port
        for read in port['reads']:
            yield port['role'], read


def _reads(operation):
    for _, read in _read_refs(operation):
        yield read


class SourceReturnShapes:
    def __init__(self, bridge):
        self.bridge = bridge
        self._source_facts, self._type_indices = {}, {}
        self.unresolved = []

    def local_bindings(self, source, scope, statements, *, bindings=None):
        graph = self.bridge.source_graph(source)
        _, _, definitions, _ = self._facts(source)
        positions = {}
        for definition in definitions.values():
            binding = tuple(definition['binding'])
            if (definition['statement'] not in statements or binding[0] != scope
                    or definition['value_kind'] == 'parameter'
                    or bindings is not None and binding not in bindings):
                continue
            ast = graph.nodes[definition['statement']]['ast']
            points = [n.start_byte for n in _nodes(ast) if n.type == 'identifier'
                      and definition['range'][0] <= n.start_byte < n.end_byte <= definition['range'][1]
                      and graph.text(n) == binding[1]
                      and graph._binding(scope, graph.text(n)) == binding]
            if not points:
                self.unresolved.append({'reason': 'local_definition_identifier_position_unresolved',
                                        'source': source, 'definition': definition['id']})
                return None
            positions[binding] = min(positions.get(binding, min(points)), min(points))
        return sorted(positions, key=positions.__getitem__)

    def _facts(self, source):
        if source not in self._source_facts:
            shared = self.bridge.shared_source(source)
            operations = shared['behavior']['operations']
            by_statement = defaultdict(list)
            for operation in operations:
                by_statement[operation['statement']].append(operation)
            self._source_facts[source] = (shared, by_statement,
                {d['id']: d for d in shared['behavior']['definitions']},
                {tuple(o['expression_range']): o for o in operations})
        return self._source_facts[source]

    def _scope(self, declaration):
        graph = self.bridge.source_graph(declaration['source'])
        return graph, next(scope for scope in graph.scopes
                           if [scope['ast'].start_byte, scope['ast'].end_byte] == declaration['range'])

    def _types(self, source):
        if source not in self._type_indices:
            graph = self.bridge.source_graph(source)
            bindings = GoBindings(graph.raw, graph.root)
            specs = {}
            for ast in _nodes(graph.root):
                if ast.type in {'type_spec', 'type_alias'}:
                    name = ast.child_by_field_name('name')
                    specs[bindings.key(graph.text(name), name, declaration=True)] = ast
            self._type_indices[source] = bindings, specs
        return self._type_indices[source]

    def _slots(self, declaration):
        _, scope = self._scope(declaration)
        result = scope['ast'].child_by_field_name('result')
        if result is None:
            return range(0)
        if result.type != 'parameter_list':
            return range(1)
        return range(sum(max(1, len(p.children_by_field_name('name'))) for p in result.named_children
                         if p.type in {'parameter_declaration', 'variadic_parameter_declaration'}))

    def receiver(self, declaration, slot):
        return self.project(declaration, slot, require_receiver=True)

    def project(self, declaration, slot, *, require_receiver=False, captures=None, expressions=(),
                extra_statements=()):
        graph, scope = self._scope(declaration)
        shared, by_statement, definitions, operations_at = self._facts(declaration['source'])
        receiver = scope['ast'].child_by_field_name('receiver')
        names = [] if receiver is None else [n for p in receiver.named_children
                                             for n in p.children_by_field_name('name')]
        if require_receiver and not names:
            return None
        receiver_name = graph.text(names[0]) if names else None
        parameter = (next(d for d in definitions.values() if d['value_kind'] == 'parameter'
                          and d['binding'] == [scope['id'], receiver_name]) if names else None)
        captures = {} if captures is None else captures
        formals = [graph.text(n) for p in scope['ast'].child_by_field_name('parameters').named_children
                   for n in p.children_by_field_name('name')]
        locals_here = {}
        unresolved_syntax = set()
        dependency_statements, dependency_definitions = set(), set()

        def syntax(ast, ranges):
            if ast.type == 'comment' or not any(a < ast.end_byte and ast.start_byte < b for a, b in ranges):
                return None
            if ast.type in {'type_identifier', 'qualified_type'}:
                return type_reference(ast)
            if not ast.children:
                return ast.type, graph.text(ast)
            return (ast.type, tuple((ast.field_name_for_child(i), value) for i, child in enumerate(ast.children)
                                   if (value := syntax(child, ranges)) is not None))

        def external_reference(binding, spelling):
            matches = [d for d in definitions.values() if tuple(d['binding']) == binding]
            dependency_definitions.update(d['id'] for d in matches)
            dependency_statements.update(d['statement'] for d in matches)
            # Explicit immutable literals can share a condition despite a
            # renamed constant. Other nonlocal values retain their declaration
            # syntax and nominal storage; no evaluation or effect is inferred.
            if len(matches) == 1:
                definition = matches[0]
                statement = graph.nodes[definition['statement']]['ast']
                specs = [n for n in statement.named_children if n.type == 'const_spec']
                if (definition['value_kind'] == 'literal' and statement.type == 'const_declaration'
                        and len(specs) == 1 and len(specs[0].children_by_field_name('name')) == 1):
                    x, y = definition['value_range']
                    kind = graph.root.descendant_for_byte_range(x, y - 1).type
                    declared_type = specs[0].child_by_field_name('type')
                    return ('source_constant', None if declared_type is None else
                            shape(declared_type, [[declared_type.start_byte, declared_type.end_byte]]),
                            kind, graph.raw[x:y].decode())
            unresolved_syntax.add('nonlocal_value_or_effect_not_evaluated')
            return ('nonlocal_reference', tuple(declaration['package']), spelling,
                    tuple(sorted({syntax(graph.nodes[d['statement']]['ast'], graph.nodes[d['statement']]['ranges'])
                                  for d in matches}, key=repr)))

        type_bindings, type_specs = self._types(declaration['source'])

        def type_reference(ast, active=frozenset()):
            if ast.type == 'qualified_type':
                # A package-qualified name is not a same-spelled local type.
                # Keep its complete syntax; external type resolution belongs
                # to the source binder, not this material projection.
                unresolved_syntax.add('qualified_type_not_source_bound')
                return ('qualified_type', tuple((ast.field_name_for_child(i), child.type, graph.text(child))
                                                for i, child in enumerate(ast.children) if child.type != 'comment'))
            if ast.type in {'identifier', 'type_identifier'}:
                spelling = graph.text(ast)
                definition = type_specs.get(type_bindings.key(spelling, ast))
                if definition is None:
                    if spelling not in SCALARS:
                        unresolved_syntax.add('type_reference_not_source_bound')
                    return ('type_identifier', spelling)
                statement = next(node['id'] for node in graph.nodes
                                 if any(a <= definition.start_byte < definition.end_byte <= b for a, b in node['ranges']))
                dependency_statements.add(statement)
                nominal = tuple(declaration['package']), spelling
                if definition.id in active:
                    return ('recursive_nominal_type', nominal)
                return ('nominal_type', nominal, definition.type,
                        type_reference(definition.child_by_field_name('type'), active | {definition.id}))
            if not ast.children:
                return ast.type, graph.text(ast)
            return (ast.type, tuple((ast.field_name_for_child(i), type_reference(child, active))
                                   for i, child in enumerate(ast.children) if child.type != 'comment'))

        def callee_syntax(ast, ranges):
            # F can retain a complete callee port while its nominal API is
            # unknown, for example Go's generic/index expression grammar.
            # Keep that syntax without claiming a generic instantiation or
            # expanding a same-spelled global declaration's implementation.
            if ast.type in {'identifier', 'type_identifier'}:
                spelling = graph.text(ast)
                binding = graph._binding(scope['id'], spelling)
                if binding in captures:
                    return ('captured_value', captures[binding])
                if binding == (scope['id'], receiver_name):
                    return ('receiver_reference',)
                if binding[0] == scope['id'] and spelling in formals:
                    return ('formal', formals.index(spelling))
                if binding in locals_here:
                    return ('local', locals_here[binding])
                if ast.type == 'type_identifier':
                    return type_reference(ast)
                return ('source_name', spelling)
            if ast.type in {'type_identifier', 'qualified_type'}:
                return type_reference(ast)
            if ast.type == 'comment':
                return None
            if not ast.children:
                return ast.type, graph.text(ast)
            return (ast.type, tuple((ast.field_name_for_child(i), part)
                                   for i, child in enumerate(ast.children)
                                   if (part := callee_syntax(child, ranges)) is not None))

        def shape(ast, ranges):
            if not any(a < ast.end_byte and ast.start_byte < b for a, b in ranges) or ast.type == 'comment':
                return None
            if ast.id in graph.scope_nodes and graph.scope_nodes[ast.id] != scope['id']:
                unresolved_syntax.add('nested_callable_body_not_projected')
                return ('nested_callable_value',)
            if graph.bound_call(ast) is not None:
                operation = operations_at[ast.start_byte, ast.end_byte]
                return ('source_nominal_call_result', ('source_interface', operation['nominal_callee']),
                        None, tuple(shape(child, ranges) for child in graph.call_values(ast)),
                        ('static_type_arguments', tuple(type_reference(graph.root.descendant_for_byte_range(a, b - 1))
                            for a, b in graph.bound_call(ast)['type_argument_ranges'])))
            if (ast.type == 'type_conversion_expression'
                    and ast.child_by_field_name('type').type == 'generic_type'):
                # The Go grammar can parse a one-argument generic or indexed
                # call as a conversion. Keep its actual syntax and scope roles
                # while F has no call event; do not invent that missing event.
                unresolved_syntax.add('generic_or_indexed_callee_grammar_ambiguous')
                return ('source_generic_or_indexed_expression',
                        callee_syntax(ast.child_by_field_name('type'), ranges),
                        shape(ast.child_by_field_name('operand'), ranges))
            if ast.type == 'identifier':
                spelling = graph.text(ast)
                binding = graph._binding(scope['id'], spelling)
                if binding in captures:
                    return ('captured_value', captures[binding])
                if binding == (scope['id'], receiver_name):
                    return ('receiver_reference',)
                if binding[0] == scope['id'] and spelling in formals:
                    return ('formal', formals.index(spelling))
                return ('local', locals_here[binding]) if binding in locals_here else external_reference(binding, spelling)
            if ast.type in {'field_identifier', 'type_identifier', 'qualified_type', 'package_identifier'}:
                if ast.type in {'type_identifier', 'qualified_type'}:
                    return type_reference(ast)
                return ('field' if ast.type == 'field_identifier' else 'package_identifier', graph.text(ast))
            if ast.type == 'call_expression':
                function, args = ast.child_by_field_name('function'), ast.child_by_field_name('arguments')
                recv = function.child_by_field_name('operand') if function.type == 'selector_expression' else None
                operation = operations_at[ast.start_byte, ast.end_byte]
                nominal = (('receiver_interface', graph.text(function.child_by_field_name('field')))
                           if recv is not None and shape(recv, ranges)[0] != 'nonlocal_reference'
                           else ('source_interface', operation['name']))
                if function.type == 'identifier':
                    binding = graph._binding(scope['id'], graph.text(function))
                    if binding in captures:
                        nominal = ('captured_callable', captures[binding])
                    elif (binding in locals_here or binding == (scope['id'], receiver_name)
                          or binding[0] == scope['id'] and graph.text(function) in formals):
                        nominal = ('scope_callable', shape(function, ranges))
                if operation['name'] is None:
                    unresolved_syntax.add('callee_nominal_binding_not_established')
                    nominal = ('source_callee_syntax', callee_syntax(function, ranges))
                return ('source_nominal_call_result', nominal,
                        None if recv is None else shape(recv, ranges),
                        tuple(part for child in args.named_children if (part := shape(child, ranges)) is not None))
            if not ast.children:
                return ast.type, graph.text(ast)
            return ast.type, tuple((ast.field_name_for_child(i), part) for i, child in enumerate(ast.children)
                                   if (part := shape(child, ranges)) is not None)

        shapes, paths = [], []
        nodes = {n['id']: n for n in shared['nodes']}
        for terminal in sorted(scope['returns']):
            ast = graph.nodes[terminal]['ast']
            values = [n for n in ast.named_children if n.type != 'comment']
            if len(values) == 1 and values[0].type == 'expression_list':
                values = list(values[0].named_children)
            if slot >= len(values):
                continue
            value = values[slot]
            reads = [read for operation in by_statement[terminal] for read in _reads(operation)
                     if value.start_byte <= read['range'][0] < read['range'][1] <= value.end_byte]
            dependencies = {definitions[version]['statement'] for read in reads
                            for version in read['definition_versions']}
            todo, closure = [terminal], set()
            while todo:
                current = todo.pop()
                if current in closure:
                    continue
                closure.add(current)
                node = nodes[current]
                todo.extend((dependencies if current == terminal else set(node['data']))
                            | set(node['control']))
            witnesses = []
            for statement in sorted(closure - {scope['header']}):
                for operation in by_statement[statement]:
                    for role, read in _read_refs(operation):
                        if statement == terminal and not (value.start_byte <= read['range'][0]
                                                         < read['range'][1] <= value.end_byte):
                            continue
                        if parameter is not None and parameter['id'] in read['definition_versions']:
                            witnesses.append({'operation': operation['id'], 'range': read['range'],
                                              'port_role': role,
                                              'definition_versions': read['definition_versions']})
            if require_receiver and not witnesses:
                continue
            related = sorted(i for i in closure if nodes[i]['scope'] == scope['id'] and i != scope['header'])
            paths.append({'return_statement': terminal, 'value_range': [value.start_byte, value.end_byte],
                          'statement_refs': related, 'receiver_reads': witnesses})
        relevant_statements = {statement for path in paths for statement in path['statement_refs']}
        relevant_statements.update(extra_statements)
        local_bindings = self.local_bindings(declaration['source'], scope['id'], relevant_statements)
        if local_bindings is None:
            return None
        locals_here.update((binding, i) for i, binding in enumerate(local_bindings))
        for path in paths:
            shapes.append(tuple(shape(graph.nodes[i]['ast'], [path['value_range']]
                                      if i == path['return_statement'] else nodes[i]['ranges'])
                                for i in path['statement_refs']))
        if not shapes:
            return None
        result = {'declaration': declaration, 'output_slot': slot,
                'shape': tuple(sorted(set(shapes), key=repr)), 'return_paths': paths,
                'dependency_statement_refs': sorted(dependency_statements),
                'dependency_definition_refs': sorted(dependency_definitions),
                'receiver_parameter': None if parameter is None else parameter['id'], 'argument_binding': 'source_formals_not_instantiated',
                'unresolved_syntax': tuple(sorted(unresolved_syntax)),
                'certainty': 'source_return_path_may_not_value_difference_or_execution'}
        if not require_receiver:
            result['path_shapes'] = tuple(shapes)
        if expressions:
            result['expression_shapes'] = tuple(shape(ast, [[ast.start_byte, ast.end_byte]]) for ast in expressions)
            result['dependency_statement_refs'] = sorted(dependency_statements)
            result['dependency_definition_refs'] = sorted(dependency_definitions)
            result['unresolved_syntax'] = tuple(sorted(unresolved_syntax))
        return result
