"""Bind an open donor input before comparing one same-operation transfer.

This optional pilot sidecar does not rank or remove material packages. A plain,
unmodified formal contributes no different value when bound to the host's same
input slot. A supported one-hole expression contributes its syntax around that
host value. Other inputs, opaque producers, parts and unresolved paths retain
their existing treatment. No call is evaluated and no oracle is inferred.
"""
import ast
from collections import defaultdict
from pathlib import PurePosixPath

from .anchors import _parser
from .bound_region_grafts import InputCone, bound_names
from .directed_index import _aliases, _grammar
from .program_bindings import JavaScriptBindings


_JS = {'.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}
_FUNCTIONS = {'function_declaration', 'method_declaration', 'func_literal',
              'function_definition', 'lambda'} | JavaScriptBindings.FUNCTIONS
_COMMENTS = {'comment', 'line_comment', 'block_comment'}
_CALLS = {'call', 'call_expression', 'new_expression'}
_LITERALS = {'string', 'string_literal', 'interpreted_string_literal', 'raw_string_literal',
             'integer', 'integer_literal', 'int_literal', 'number', 'float', 'float_literal',
             'true', 'false', 'nil', 'none', 'null'}
_FORBIDDEN_CONTEXT = _FUNCTIONS | {
    'assignment', 'assignment_expression', 'assignment_statement', 'augmented_assignment',
    'augmented_assignment_expression', 'update_expression', 'named_expression',
    'await_expression', 'yield', 'yield_expression', 'list_comprehension',
    'set_comprehension', 'dictionary_comprehension', 'generator_expression',
}


def _span(node):
    return node.start_byte, node.end_byte


def _walk(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _freeze(value):
    return tuple(_freeze(x) for x in value) if isinstance(value, (tuple, list)) else value


def _only_unbound_parameter(recipe, definitions):
    """Do not erase concrete/caller supplies merged with a formal marker."""
    seen = set()
    while isinstance(recipe, (tuple, list)) and recipe:
        kind = recipe[0]
        if kind == 'parameter' and len(recipe) == 2 and isinstance(recipe[1], int):
            return True
        if kind == 'defined' and len(recipe) == 2:
            recipe = recipe[1]
        elif ((kind == 'definition' and len(recipe) == 3) or
              (kind == 'definition_ref' and len(recipe) == 2)) and isinstance(recipe[1], int):
            reference = recipe[1]
            if reference in seen:
                return False
            seen.add(reference)
            recipe = definitions[reference]
        else:
            return False
    return False


def _recipe_slots(inputs):
    """Inspect structured recipes, resolving row-local definition references."""
    definitions = {}
    pending = [inputs]
    while pending:
        value = pending.pop()
        if not isinstance(value, (tuple, list)):
            continue
        if len(value) == 3 and value[0] == 'definition' and isinstance(value[1], int):
            definitions[value[1]] = value[2]
        pending.extend(value)
    result = []
    for slot, recipe in inputs:
        parameters, unresolved, references = set(), set(), set()
        calls, caller_candidates, cycles, expanded = set(), 0, set(), set()
        pending = [(recipe, frozenset())]
        while pending:
            value, seen = pending.pop()
            if not isinstance(value, (tuple, list)) or not value:
                continue
            kind = value[0]
            # These recipe tags share names with real grammar nodes/fields
            # (e.g. Rust's typed parameter node). Their scalar ID is part of
            # the serialized recipe format, not an optional validation.
            if kind == 'parameter' and len(value) == 2 and isinstance(value[1], int):
                parameters.add(value[1])
            elif kind == 'unresolved_reference':
                unresolved.add(value[1])
            elif kind == 'call':
                calls.add(value[1])
            elif kind == 'same_source_parameter_candidates':
                caller_candidates += 1
            elif kind == 'definition_ref' and len(value) == 2 and isinstance(value[1], int):
                reference = value[1]
                references.add(reference)
                if reference in seen:
                    cycles.add(reference)
                elif reference not in expanded:
                    expanded.add(reference)
                    pending.append((definitions[reference], seen | {reference}))
                continue
            elif kind == 'definition' and len(value) == 3 and isinstance(value[1], int):
                reference = value[1]
                if reference in seen:
                    cycles.add(reference)
                elif reference not in expanded:
                    expanded.add(reference)
                    pending.append((value[2], seen | {reference}))
                continue
            pending.extend((part, seen) for part in value)
        result.append({'slot': slot, 'parameters': tuple(sorted(parameters)),
                       'only_unbound_parameter': _only_unbound_parameter(recipe, definitions),
                       'unresolved_names': tuple(sorted(unresolved)),
                       'producer_calls': tuple(sorted(calls)),
                       'caller_candidate_groups': caller_candidates,
                       'definition_references': tuple(sorted(references)),
                       'cyclic_definitions': tuple(sorted(cycles))})
    return result


def classify_open_recipes(analysis, *, cache=None):
    """Classify every grouped input row; markers are not admission decisions.

    This entry owns decoding program_profile's serialized input format. A
    caller may share the pure classification cache across programs. Source
    positions and formal binding identities are deliberately absent here.
    """
    cache = {} if cache is None else cache
    rows = []
    for api, profiles in analysis['operations'].items():
        for profile, row in enumerate(profiles):
            serialized = row[0][0]
            if serialized not in cache:
                cache[serialized] = _recipe_slots(ast.literal_eval(serialized))
            rows.append({'api': api, 'profile': profile, 'slots': cache[serialized]})
    return rows


class _Source:
    """Check direct formal uses with the existing language binding indices.

    Identity uses only a first direct body call with plain parameters and
    simple argument reads. This is a syntax proof subset, not an effect or
    alias analysis. Nontrivial contexts remain diagnostic after views.
    """
    def __init__(self, program):
        self.program = program
        self.raw = program['text'].encode()
        self.suffix = PurePosixPath(program['path']).suffix
        self.cone = InputCone(program) if self.suffix in {'.go', '.py'} else None
        self.root = (self.cone.root if self.cone is not None else
                     _parser(_grammar(program['path'])).parse(self.raw).root_node)
        self.nodes = list(_walk(self.root))
        self.at = {_span(node): node for node in self.nodes}
        self.js = JavaScriptBindings(self.raw, self.root) if self.suffix in _JS and not self.root.has_error else None
        self.formals, self.local_functions, self.plain_owners = {}, {}, {}
        self.aliases = _aliases(self.text(node) for node in self.nodes
            if node.type in {'import_statement', 'import_from_statement', 'import_spec'})
        if self.root.has_error or self.suffix not in {'.go', '.py'} | _JS:
            return
        for function in self.nodes:
            if function.type not in _FUNCTIONS:
                continue
            self.plain_owners[_span(function)] = True
            name = function.child_by_field_name('name')
            if name is not None and name.type == 'identifier':
                self.local_functions[self.key(name)] = _span(function)
            groups = [function.child_by_field_name('parameters')]
            if self.suffix == '.go':
                groups.append(function.child_by_field_name('receiver'))
            elif self.suffix in _JS:
                groups.append(function.child_by_field_name('parameter'))
            for group in groups:
                if group is None:
                    continue
                parameters = [group] if group.type == 'identifier' else group.named_children
                for parameter in parameters:
                    if parameter.type in _COMMENTS:
                        continue
                    if self.suffix == '.go':
                        names = parameter.children_by_field_name('name')
                        plain = parameter.type == 'parameter_declaration'
                    elif self.suffix == '.py':
                        names = bound_names(parameter)
                        plain = parameter.type in {'identifier', 'typed_parameter'}
                    else:
                        pattern = parameter.child_by_field_name('pattern')
                        names = [parameter] if parameter.type == 'identifier' else (
                            [pattern] if pattern is not None and pattern.type == 'identifier' else [])
                        plain = (parameter.type == 'identifier' or
                                 parameter.type == 'required_parameter' and pattern is not None
                                 and pattern.type == 'identifier') and (
                                     parameter.child_by_field_name('value') is None)
                    self.plain_owners[_span(function)] &= plain
                    for name in names:
                        self.formals[self.key(name, declaration=True)] = {
                            'name': self.text(name), 'range': _span(name),
                            'owner': _span(function), 'plain': plain,
                            'parameter_range': _span(parameter)}

    def text(self, node):
        return self.raw[node.start_byte:node.end_byte].decode()

    def key(self, node, *, declaration=False):
        if self.cone is not None:
            return self.cone.key(node, declaration=declaration)
        return self.js.key(self.text(node), node, declaration=declaration)

    def owner(self, node):
        while node is not None and node.type not in _FUNCTIONS:
            node = node.parent
        return None if node is None else _span(node)

    def import_identity(self, node):
        name = self.text(node)
        if name not in self.aliases:
            return None
        if self.cone is not None:
            definitions = self.cone.definitions[self.key(node)]
            if not definitions or any(n.type not in {'import_spec', 'import_statement', 'import_from_statement'}
                                      for n, _ in definitions):
                return None
        key = self.key(node)
        root = self.root.type, self.root.start_byte, self.root.end_byte
        return self.aliases[name] if key[:-1] == root else None

    def unwrap(self, node):
        while node.type in {'parenthesized_expression', 'expression_list', 'expression_statement'}:
            children = [child for child in node.named_children if child.type not in _COMMENTS]
            if len(children) != 1:
                break
            node, = children
        return node

    def simple_value(self, node):
        node = self.unwrap(node)
        return node.type == 'identifier' or node.type in _LITERALS and not any(
            child.type == 'interpolation' for child in _walk(node))

    def simple_arguments(self, call):
        arguments = call.child_by_field_name('arguments')
        return arguments is not None and all(self.simple_value(child)
            for child in arguments.named_children if child.type not in _COMMENTS)

    def entry_call_issue(self, call, formal):
        """No executable prefix, parameter initialization or argument effects.

        A direct expression, return value, or plain assignment RHS is allowed.
        Everything outside this syntactic subset stays unknown; this does not
        try to recognize which preceding statements happen to be harmless.
        """
        if not self.plain_owners[formal['owner']]:
            return 'callable_has_nonplain_parameters'
        function = self.at[formal['owner']]
        body = function.child_by_field_name('body')
        if body.type in _CALLS:
            value = body
        else:
            statements = [n for n in body.named_children if n.type not in _COMMENTS]
            if len(statements) == 1 and statements[0].type == 'statement_list':
                statements = [n for n in statements[0].named_children if n.type not in _COMMENTS]
            if not statements:
                return 'call_not_first_direct_body_value'
            value = self.unwrap(statements[0])
            if value.type == 'return_statement':
                children = [n for n in value.named_children if n.type not in _COMMENTS]
                if len(children) != 1:
                    return 'call_not_first_direct_body_value'
                value = self.unwrap(children[0])
            if value.type in {'lexical_declaration', 'variable_declaration', 'var_declaration'}:
                children = [n for n in value.named_children if n.type not in _COMMENTS]
                if len(children) != 1:
                    return 'call_not_first_direct_body_value'
                value = children[0]
            if value.type in {'assignment', 'assignment_expression', 'assignment_statement',
                              'short_var_declaration', 'variable_declarator', 'var_spec'}:
                left = value.child_by_field_name('left') or value.child_by_field_name('name')
                right = value.child_by_field_name('right') or value.child_by_field_name('value')
                names = [] if left is None else (left.named_children if left.type == 'expression_list' else [left])
                if not names or any(n.type != 'identifier' for n in names) or right is None:
                    return 'call_not_first_direct_body_value'
                value = self.unwrap(right)
        if _span(self.unwrap(value)) != _span(call):
            return 'call_not_first_direct_body_value'
        if not self.simple_arguments(call):
            return 'call_arguments_not_simple_reads'
        callee = call.child_by_field_name('function') or call.child_by_field_name('constructor')
        callee = self.unwrap(callee)
        if callee.type == 'identifier':
            return None
        while callee.type in {'selector_expression', 'member_expression', 'attribute'}:
            callee = (callee.child_by_field_name('operand') or callee.child_by_field_name('object'))
        if callee.type in {'identifier', 'package_identifier'} and self.import_identity(callee) is not None:
            return None
        return 'call_callee_not_simple_binding'

    def describe(self, expression, call):
        if self.root.has_error:
            return {'kind': 'unresolved', 'reason': 'source_parse_error', 'holes': ()}
        if self.suffix not in {'.go', '.py'} | _JS:
            return {'kind': 'unresolved', 'reason': 'formal_binding_language_not_supported', 'holes': ()}
        holes, issues = {}, []
        owner = self.owner(expression)
        references = []

        def syntax(node, symbol=False):
            if node.type in _COMMENTS:
                return None
            if node.type in _FORBIDDEN_CONTEXT:
                issues.append(('context_scope_or_effect_not_modeled', _span(node)))
                return ('unsupported', node.type)
            if node.type in {'parenthesized_expression', 'expression_list'} and len(node.named_children) == 1:
                return syntax(node.named_children[0], symbol)
            if node.type in {'identifier', 'package_identifier'}:
                key = self.key(node)
                if key in self.formals:
                    formal = self.formals[key]
                    holes[key] = formal
                    references.append(_span(node))
                    if symbol:
                        issues.append(('formal_used_as_callable', _span(node)))
                    if not formal['plain']:
                        issues.append(('nonplain_formal_parameter', formal['parameter_range']))
                    if formal['owner'] != owner:
                        issues.append(('formal_capture_across_callable', _span(node)))
                    return ('hole', key)
                imported = self.import_identity(node)
                if imported is not None:
                    return ('import', imported)
                if symbol and key in self.local_functions:
                    return ('local_callable', self.program['id'], self.local_functions[key])
                issues.append(('unbound_nonformal_data_or_callable', _span(node)))
                return ('unknown_reference', self.text(node))
            children = []
            for i, child in enumerate(node.children):
                field = node.field_name_for_child(i)
                if child.type in _COMMENTS:
                    continue
                # Attribute/property names are syntax, never data bindings.
                named_selector = field in {'attribute', 'field', 'property'} or (
                    field == 'key' and child.type in {'identifier', 'property_identifier'})
                if named_selector:
                    value = ('member', self.text(child))
                elif not child.is_named:
                    value = ('token', self.text(child))
                elif field in {'function', 'constructor'} and child.type == 'identifier':
                    value = syntax(child, True)
                else:
                    value = syntax(child)
                children.append((field, value))
            return ('literal', node.type, self.text(node)) if not node.children else (
                'syntax', node.type, tuple(children))

        template = syntax(expression)
        # Even an unsupported deferred/effectful subtree can share a formal
        # with a supported slot. Keep those binding identities for the join;
        # do not accidentally make that hole independent by stopping syntax.
        for node in _walk(expression):
            if node.type == 'identifier':
                key = self.key(node)
                if key in self.formals:
                    holes[key] = self.formals[key]
                    if _span(node) not in references:
                        references.append(_span(node))
        if self.suffix == '.py' and self.cone.unsupported_scopes:
            scope = self.cone.owner(expression)
            if scope in self.cone.unsupported_scopes:
                issues.append(('python_binding_scope_not_modeled', scope))
        if len(holes) != 1:
            issues.append(('requires_exactly_one_formal_hole', len(holes)))
        receipt = {'holes': tuple({'binding': key, **value} for key, value in sorted(holes.items())),
                   'references': tuple(references), 'expression_range': _span(expression)}
        if issues:
            return {'kind': 'unresolved', 'reason': issues[0][0], 'issues': tuple(issues), **receipt}
        key, = holes

        def normalize(value):
            if value == ('hole', key):
                return ('hole',)
            return tuple(normalize(x) for x in value) if isinstance(value, tuple) else value

        template = normalize(template)
        if template == ('hole',):
            issue = self.entry_call_issue(call, holes[key])
            if issue is not None:
                return {'kind': 'unresolved', 'reason': issue, **receipt}
        return {'kind': 'formal' if template == ('hole',) else 'context',
                'template': template, **receipt}

    def value_identity(self, expression, call):
        """A conservative same-call identity for shared donor holes."""
        if expression.type == 'identifier' and self.suffix in {'.go', '.py'} | _JS:
            if not self.simple_arguments(call):
                return ('source_value', self.program['id'], _span(expression))
            key = self.key(expression)
            return ('binding_at_call', self.program['id'], key, _span(call))
        if expression.type in _LITERALS and not any(
                node.type == 'interpolation' for node in _walk(expression)):
            return ('literal_syntax', self.suffix, expression.type, self.text(expression))
        return ('source_value', self.program['id'], _span(expression))


class SupplyBindingIndex:
    """Lazy occurrence source checks and pure per-transfer after views.

    ``bind_rows`` accepts actual rows from project_material_ports. It does not
    alter those rows. Only single-occurrence, non-contextual arg slots with a
    lone value atom are changed. ``admit_transfer=None`` means keep the existing
    treatment: an unproved relation is not silently rejected as invalid. A
    nontrivial one-hole syntax context has only ``candidate_after_ports``;
    same outer operation/slot does not prove the inner hole's type matches.
    """
    def __init__(self, programs, analyses):
        self.programs, self.analyses = programs, analyses
        self._sources, self._catalogs, self._markers = {}, {}, {}

    def source(self, index):
        if index not in self._sources:
            self._sources[index] = _Source(self.programs[index])
        return self._sources[index]

    def catalog(self, index):
        if index in self._catalogs:
            return self._catalogs[index]
        classified = classify_open_recipes(self.analyses[index])
        markers = {(r['api'], r['profile']): {s['slot']: s for s in r['slots']} for r in classified}
        self._markers[index] = markers
        records = []
        for occurrence in self.analyses[index]['occurrences']:
            slots = []
            for item in occurrence['input_expressions']:
                marker = markers[occurrence['api'], occurrence['profile']][item['slot']]
                view = {'kind': 'existing', 'reason': 'no_uninstantiated_parameter_marker', 'holes': ()}
                if marker['parameters']:
                    source = self.source(index)
                    if source.root.has_error:
                        view = {'kind': 'unresolved', 'reason': 'source_parse_error', 'holes': ()}
                    elif tuple(item['range']) not in source.at:
                        view = {'kind': 'unresolved', 'reason': 'input_range_not_source_syntax_node', 'holes': ()}
                    elif tuple(occurrence['range']) not in source.at:
                        view = {'kind': 'unresolved', 'reason': 'call_range_not_source_syntax_node', 'holes': ()}
                    else:
                        expression = source.at[tuple(item['range'])]
                        call = source.at[tuple(occurrence['range'])]
                        view = source.describe(expression, call)
                        if view['kind'] == 'formal' and not marker['only_unbound_parameter']:
                            view = {**view, 'kind': 'unresolved',
                                    'reason': 'formal_recipe_contains_other_supplies'}
                slots.append({'slot': item['slot'], 'input_range': tuple(item['range']), **view})
            records.append({'api': occurrence['api'], 'profile': occurrence['profile'],
                            'range': tuple(occurrence['range']), 'slots': slots})
        result = {'program': self.programs[index]['id'], 'recipe_rows': classified, 'occurrences': records}
        self._catalogs[index] = result
        return result

    def bind_rows(self, host_index, host, donor_index, donor):
        """Return admissions/after ports for one directed same-API row pair."""
        if host['api'] != donor['api']:
            return {'status': 'unresolved', 'reason': 'operation_identity_not_aligned', 'slots': []}
        if _grammar(self.programs[host_index]['path']) != _grammar(self.programs[donor_index]['path']):
            return {'status': 'unresolved', 'reason': 'host_donor_language_not_aligned', 'slots': []}
        for role, row in [('host', host), ('donor', donor)]:
            receipt = row['receipt']
            if 'return_provenance' in receipt or len(receipt['operation_ranges']) != 1:
                return {'status': 'unresolved', 'reason': role + '_requires_occurrence_instantiation', 'slots': []}
        host_range, = host['receipt']['operation_ranges']
        donor_range, = donor['receipt']['operation_ranges']
        donor_occurrence = next(row for row in self.catalog(donor_index)['occurrences']
            if row['api'] == donor['api'] and row['range'] == tuple(donor_range))
        host_occurrence = next(row for row in self.analyses[host_index]['occurrences']
            if row['api'] == host['api'] and tuple(row['range']) == tuple(host_range))
        host_inputs = {item['slot']: tuple(item['range']) for item in host_occurrence['input_expressions']}
        host_ports, donor_ports = dict(host['ports']), dict(donor['ports'])
        open_slots = [view for view in donor_occurrence['slots'] if view['kind'] != 'existing']
        if not open_slots:
            return {'status': 'existing', 'slots': []}
        source = self.source(host_index)
        if source.root.has_error:
            return {'status': 'unresolved', 'reason': 'host_source_parse_error', 'slots': []}
        if tuple(host_range) not in source.at or any(position not in source.at for position in host_inputs.values()):
            return {'status': 'unresolved', 'reason': 'host_range_not_source_syntax_node', 'slots': []}
        call = source.at[tuple(host_range)]
        bindings = defaultdict(set)
        unaligned_holes = set()
        for view in open_slots:
            if view['slot'] not in host_inputs:
                unaligned_holes.update(hole['binding'] for hole in view['holes'])
                continue
            identity = source.value_identity(source.at[host_inputs[view['slot']]], call)
            for hole in view['holes']:
                bindings[hole['binding']].add(identity)
        decisions = []
        for view in open_slots:
            slot = view['slot']
            decision = {'slot': slot, 'admit_transfer': None,
                        'host': {'program': self.programs[host_index]['id'], 'call_range': tuple(host_range)},
                        'donor': {'program': self.programs[donor_index]['id'], 'call_range': tuple(donor_range),
                                  'supply': view}}
            if not slot.startswith('arg') or slot not in host_ports or slot not in host_inputs:
                decision.update(status='unresolved', reason='input_slot_not_supported_or_aligned')
            elif view['kind'] == 'unresolved':
                decision.update(status='unresolved', reason=view['reason'])
            elif any(hole['binding'] in unaligned_holes for hole in view['holes']):
                decision.update(status='unresolved', reason='shared_hole_has_unaligned_slot')
            elif any(len(bindings[hole['binding']]) != 1 for hole in view['holes']):
                decision.update(status='unresolved', reason='shared_hole_host_bindings_conflict')
            elif len(donor_ports[slot]) != 1 or donor_ports[slot][0][0] != 'value':
                decision.update(status='unresolved', reason='open_slot_has_additional_unbound_atoms')
            elif view['kind'] == 'formal':
                decision.update(status='identity_after_binding', admit_transfer=False,
                                after_ports=_freeze(host['ports']))
            else:
                atom = ('bound_input_context', view['template'], _freeze(host_ports[slot]))
                ports = tuple((name, (atom,) if name == slot else _freeze(values))
                              for name, values in host['ports'])
                decision.update(status='context_afterview',
                    reason='hole_type_compatibility_not_proven', candidate_after_ports=ports,
                    replacement_atoms=(atom,),
                    obligations=('host_value_evaluated_once_and_shared',
                                 'type_compatibility_not_proven', 'execution_not_proven'))
            decisions.append(decision)
        return {'status': 'decisions', 'slots': decisions}
