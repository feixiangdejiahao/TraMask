"""Owned JSX input trees and one-parent grafts inside supplied material pairs.

This is a syntax construction sidecar, not renderer semantics, an execution
claim or a ranking policy. Only the actual program text is parsed. Source maps
provide provenance; they never supply a third program's runtime input.
"""
from collections import defaultdict
import hashlib
import json
from pathlib import PurePosixPath
import posixpath

from .anchors import JSX_ELEMENTS, _parser, jsx_element_parts
from .program_bindings import JavaScriptBindings
from .regions import _decode_literal


_JS = {'.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}
_COMMENTS = {'comment', 'line_comment', 'block_comment'}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _walk(node):
    yield node
    for child in node.named_children:
        yield from _walk(child)


def _items(node):
    """Literal/pattern array positions, including omitted positions."""
    slot, items = 0, {}
    for child in node.children:
        if child.type == ',':
            slot += 1
        elif child.is_named and child.type not in _COMMENTS:
            items[slot] = child
    return items


def _primitive(recipe):
    if recipe[0] in {'true', 'false', 'null', 'number', 'string'}:
        return True
    return recipe[0] in {'unary_expression', 'binary_expression'} and all(
        part[0] == 'token' or _primitive(part) for part in recipe[1])


class _Unsupported(Exception):
    def __init__(self, reason, node):
        self.reason, self.node = reason, node


class _Inputs:
    def __init__(self, program, occurrences, sources):
        self.program, self.occurrences = program, occurrences
        self.raw = program['text'].encode()
        self.source = sources[program['source']]
        self.root = _parser(PurePosixPath(program['path']).suffix).parse(self.raw).root_node
        self.bindings = None if self.root.has_error else JavaScriptBindings(self.raw, self.root)
        self.syntax = list(_walk(self.root))
        self.by_range = {(n.start_byte, n.end_byte): n for n in self.syntax}
        self.imports, self.definitions, self.loops = {}, defaultdict(list), defaultdict(list)
        self.writes, self.aliases = set(), defaultdict(set)
        self.nodes, self.binding_records, self.unresolved = {}, {}, []
        self._node_ids, self._values, self._issue_keys = {}, {}, set()
        self.segments, offset = [], 0
        for start, end in program['ranges']:
            self.segments.append((offset, offset + end - start, start))
            offset += end - start + 1
        if not self.root.has_error:
            self._index()

    def text(self, node):
        return self.raw[node.start_byte:node.end_byte].decode()

    def receipt(self, node):
        return {'program': self.program['id'], 'source': self.program['source'],
                'path': self.program['path'], 'sha256': self.source['sha256'],
                'range': [node.start_byte, node.end_byte],
                'source_ranges': [[origin + max(a, node.start_byte) - a,
                                   origin + min(b, node.end_byte) - a]
                                  for a, b, origin in self.segments
                                  if a < node.end_byte and node.start_byte < b]}

    def issue(self, reason, syntax, **owner):
        row = {'reason': reason, 'source': self.receipt(syntax), **owner}
        key = _digest(row)
        if key not in self._issue_keys:
            self._issue_keys.add(key)
            self.unresolved.append(row)
        return row

    def _module(self, node):
        decoded, _, _, reason = _decode_literal(self.raw, node, '.tsx')
        if reason is not None:
            raise _Unsupported('import_specifier_not_literal', node)
        name = decoded.decode()
        return (posixpath.normpath(posixpath.join(posixpath.dirname(self.program['path']), name))
                if name.startswith('.') else name)

    def _written_target(self, target):
        """Record assignment targets, excluding pattern keys/default reads."""
        if target.type in {'identifier', 'shorthand_property_identifier_pattern'}:
            self.writes.add(self.bindings.key(self.text(target), target))
        elif target.type in {'member_expression', 'subscript_expression'}:
            self._written_target(target.child_by_field_name('object'))
        elif target.type == 'pair_pattern':
            self._written_target(target.child_by_field_name('value'))
        elif target.type in {'assignment_pattern', 'object_assignment_pattern'}:
            self._written_target(target.child_by_field_name('left'))
        elif target.type in {'array_pattern', 'object_pattern', 'rest_pattern',
                             'parenthesized_expression', 'non_null_expression'}:
            for child in target.named_children:
                if child.type not in _COMMENTS:
                    self._written_target(child)

    def _index(self):
        for node in self.syntax:
            if node.type == 'import_statement':
                if any(child.type == 'type' for child in node.children):
                    continue
                source = node.child_by_field_name('source')
                if source is None:
                    continue
                module = self._module(source)
                clause = next((n for n in node.named_children if n.type == 'import_clause'), None)
                if clause is None:
                    continue
                for part in clause.named_children:
                    if part.type == 'identifier':
                        self._import(part, ('import', module, 'default'), node)
                    elif part.type == 'namespace_import':
                        name = next(n for n in part.named_children if n.type == 'identifier')
                        self._import(name, ('import_namespace', module), node)
                    elif part.type == 'named_imports':
                        for item in part.named_children:
                            if item.type == 'import_specifier':
                                if any(child.type == 'type' for child in item.children):
                                    continue
                                name = item.child_by_field_name('name')
                                alias = item.child_by_field_name('alias') or name
                                self._import(alias, ('import', module, self.text(name)), node)
            elif node.type == 'variable_declarator':
                name = node.child_by_field_name('name')
                if name.type == 'identifier':
                    key = self.bindings.key(self.text(name), node, declaration=True)
                    self.definitions[key].append(node)
                    value = node.child_by_field_name('value')
                    if value is not None and value.type == 'identifier':
                        other = self.bindings.key(self.text(value), value)
                        self.aliases[key].add(other)
                        self.aliases[other].add(key)
            elif node.type == 'for_in_statement':
                operator = node.child_by_field_name('operator')
                pattern = node.child_by_field_name('left')
                if node.child_by_field_name('kind') is None:
                    self._written_target(pattern)
                elif operator is not None and self.text(operator) == 'of':
                    if pattern.type == 'identifier':
                        self.loops[self.bindings.key(self.text(pattern), node, declaration=True)].append((node, None))
                    elif pattern.type == 'array_pattern':
                        for position, item in _items(pattern).items():
                            if item.type == 'identifier':
                                self.loops[self.bindings.key(self.text(item), node, declaration=True)].append((node, position))
            elif node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                target = node.child_by_field_name('left') or node.child_by_field_name('argument')
                self._written_target(target)
            elif node.type == 'unary_expression' and self.text(node.child_by_field_name('operator')) == 'delete':
                self._written_target(node.child_by_field_name('argument'))
            elif node.type == 'call_expression':
                callee = node.child_by_field_name('function')
                if callee.type == 'member_expression':
                    self._written_target(callee.child_by_field_name('object'))
        pending = list(self.writes)
        while pending:
            for other in self.aliases[pending.pop()]:
                if other not in self.writes:
                    self.writes.add(other)
                    pending.append(other)

    def _import(self, name, nominal, declaration):
        key = self.bindings.key(self.text(name), name)
        identity = _digest((self.program['id'], 'binding', list(key)))
        self.imports[key] = nominal, identity
        self.binding_records[identity] = {'kind': 'import', 'name': self.text(name),
                                         'nominal': nominal, 'source': self.receipt(declaration)}

    def definition(self, node):
        key = self.bindings.key(self.text(node), node)
        rows = self.definitions[key]
        if key in self.writes:
            raise _Unsupported('written_or_method_used_input_binding', node)
        if len(rows) != 1 or rows[0].end_byte > node.start_byte:
            raise _Unsupported('non_unique_or_missing_input_definition', node)
        declaration = rows[0]
        if not any(child.type == 'const' for child in declaration.parent.children):
            raise _Unsupported('input_definition_not_const', node)
        value = declaration.child_by_field_name('value')
        if value is None:
            raise _Unsupported('missing_initializer', node)
        return key, declaration, value

    def unwrap(self, node):
        while node.type in {'parenthesized_expression', 'jsx_expression'}:
            children = [n for n in node.named_children if n.type not in _COMMENTS]
            if len(children) != 1:
                raise _Unsupported('non_single_expression', node)
            node = children[0]
        return node

    def resolve(self, node, seen=()):
        node = self.unwrap(node)
        if node.type != 'identifier':
            return node, []
        key, declaration, value = self.definition(node)
        if key in seen:
            raise _Unsupported('cyclic_input_definition', node)
        answer, chain = self.resolve(value, (*seen, key))
        return answer, [self.receipt(declaration), *chain]

    def roots(self, expression):
        node = self.unwrap(expression)
        key = self.bindings.key(self.text(node), node) if node.type == 'identifier' else None
        if key not in self.loops:
            root, chain = self.resolve(node)
            return [(root, {'basis': 'exact_expression_or_const_initializer',
                            'definitions': chain})]
        candidates = self.loops[key]
        if len(candidates) != 1 or self.definitions[key]:
            raise _Unsupported('non_unique_iteration_binding', node)
        loop, position = candidates[0]
        cursor, body = node, loop.child_by_field_name('body')
        while cursor is not None and cursor != body:
            if cursor.type in JavaScriptBindings.FUNCTIONS or cursor.type == 'class_body':
                raise _Unsupported('iteration_use_crosses_callable_or_class', node)
            cursor = cursor.parent
        if cursor is None:
            raise _Unsupported('iteration_use_outside_loop_body', node)
        if key in self.writes:
            raise _Unsupported('written_iteration_binding', node)
        array, chain = self.resolve(loop.child_by_field_name('right'))
        if array.type != 'array':
            raise _Unsupported('iteration_source_not_literal_array', array)
        answers = []
        for row_index, row in _items(array).items():
            if row.type == 'spread_element':
                raise _Unsupported('spread_iteration_row', row)
            value = row
            if position is not None:
                if row.type != 'array' or any(n.type == 'spread_element' for n in _items(row).values()):
                    raise _Unsupported('iteration_row_not_fixed_array', row)
                slots = _items(row)
                if position not in slots:
                    raise _Unsupported('missing_iteration_pattern_slot', row)
                value = slots[position]
            root, aliases = self.resolve(value)
            answers.append((root, {'basis': 'finite_for_of_row', 'loop': self.receipt(loop),
                'array': self.receipt(array), 'row_index': row_index, 'row': self.receipt(row),
                'pattern_slot': position, 'definitions': [*chain, *aliases]}))
        return answers

    def constructor(self, name):
        if name is None:
            return ('jsx_fragment',), set()
        if name.type in {'identifier', 'jsx_namespace_name'} and self.text(name)[:1].islower():
            return ('jsx_intrinsic', self.text(name)), set()
        if name.type == 'identifier':
            key = self.bindings.key(self.text(name), name)
            if key in self.imports:
                nominal, identity = self.imports[key]
                if nominal[0] == 'import_namespace':
                    raise _Unsupported('namespace_used_as_constructor', name)
                return nominal, {identity}
        if name.type == 'member_expression':
            base, member = name.child_by_field_name('object'), name.child_by_field_name('property')
            if base.type == 'identifier':
                key = self.bindings.key(self.text(base), base)
                if key in self.imports and self.imports[key][0][0] == 'import_namespace':
                    nominal, identity = self.imports[key]
                    return ('import', nominal[1], self.text(member)), {identity}
        raise _Unsupported('constructor_without_import_or_intrinsic_identity', name)

    def value(self, node, seen=()):
        node = self.unwrap(node)
        if node.type in {'true', 'false', 'null', 'number'}:
            return (node.type, self.text(node)), set()
        if node.type == 'string':
            decoded, _, _, reason = _decode_literal(self.raw, node, '.tsx')
            if reason is not None:
                raise _Unsupported('unsupported_string_literal', node)
            return ('string', decoded.decode()), set()
        if node.type in {'identifier', 'shorthand_property_identifier'}:
            key = self.bindings.key(self.text(node), node)
            if key in self.imports:
                nominal, identity = self.imports[key]
                return ('binding', nominal), {identity}
            if key in seen:
                raise _Unsupported('cyclic_value_definition', node)
            key, declaration, source = self.definition(node)
            if key not in self._values:
                identity = _digest((self.program['id'], 'binding', list(key)))
                binding = {'kind': 'constant', 'name': self.text(node),
                           'source': self.receipt(declaration), 'value': self.receipt(source)}
                self.binding_records[identity] = binding
                recipe, dependencies = self.value(source, (*seen, key))
                if not _primitive(recipe):
                    binding['unresolved'] = 'nonprimitive_constant_binding'
                    raise _Unsupported('nonprimitive_constant_binding', node)
                binding.update(recipe=recipe, dependencies=sorted(dependencies))
                self._values[key] = recipe, dependencies | {identity}
            return self._values[key]
        if node.type in {'array', 'object', 'pair', 'unary_expression', 'binary_expression'}:
            recipes, required = [], set()
            for child in node.children:
                if child.type in _COMMENTS:
                    continue
                if not child.is_named:
                    recipes.append(('token', self.text(child)))
                elif node.type == 'pair' and child == node.child_by_field_name('key'):
                    if child.type not in {'property_identifier', 'string', 'number'}:
                        raise _Unsupported('computed_property', child)
                    recipes.append(('key', self.text(child)))
                elif child.type == 'property_identifier':
                    recipes.append(('key', self.text(child)))
                elif child.type == 'shorthand_property_identifier':
                    recipe, bindings = self.value(child, seen)
                    recipes.append(('shorthand_property', self.text(child), recipe))
                    required.update(bindings)
                else:
                    recipe, bindings = self.value(child, seen)
                    recipes.append(recipe)
                    required.update(bindings)
            return (node.type, tuple(recipes)), required
        raise _Unsupported('unclosed_value_expression:' + node.type, node)

    def node(self, syntax):
        if syntax.id in self._node_ids:
            return self.nodes[self._node_ids[syntax.id]]
        identity = f'jsx:{syntax.start_byte}:{syntax.end_byte}'
        self._node_ids[syntax.id] = identity
        name, attributes, children = jsx_element_parts(self.raw, syntax)
        own_issues, required, fields = [], set(), []
        try:
            nominal, required = self.constructor(name)
        except _Unsupported as issue:
            nominal = None
            own_issues.append(self.issue(issue.reason, issue.node, node=identity))
        for role, value in attributes:
            try:
                if role.startswith('spread:'):
                    raise _Unsupported('spread_attribute', value)
                attribute = value if value.type == 'jsx_attribute' else value.parent
                if value.type == 'jsx_attribute':
                    recipe, free = ('boolean_attribute',), set()
                elif value.type == 'string' and attribute.type == 'jsx_attribute':
                    recipe, free = ('jsx_string', self.text(value)[1:-1]), set()
                else:
                    recipe, free = self.value(value)
                fields.append({'name': role.split(':', 2)[2], 'value': recipe,
                               'source': self.receipt(value)})
                required.update(free)
            except _Unsupported as issue:
                own_issues.append(self.issue(issue.reason, issue.node, node=identity))
        child_rows = []
        for child in children:
            if child.type in JSX_ELEMENTS:
                item = self.node(child)
                child_rows.append({'kind': 'jsx', 'node': item['id'], 'key': item['key'],
                                   'required_bindings': item['required_bindings'], 'source': self.receipt(child)})
            else:
                try:
                    recipe, free = ((('jsx_text', self.text(child)), set())
                                    if child.type == 'jsx_text' else self.value(child))
                    child_rows.append({'kind': 'value', 'value': recipe, 'key': _digest(recipe),
                                       'required_bindings': sorted(free), 'source': self.receipt(child)})
                except _Unsupported as issue:
                    child_rows.append({'kind': 'unknown', 'key': None, 'required_bindings': [],
                        'source': self.receipt(child), 'unresolved': self.issue(issue.reason, issue.node, node=identity)})
        complete = not own_issues and all(child['key'] is not None for child in child_rows)
        canonical = ('jsx', nominal, tuple((field['name'], field['value']) for field in fields),
                     tuple((child['kind'], child['key']) for child in child_rows)) if complete else None
        all_required = required | {b for child in child_rows for b in child['required_bindings']}
        result = {'id': identity, 'constructor': nominal, 'constructor_source': None if name is None else self.receipt(name),
                  'source': self.receipt(syntax), 'attributes': fields, 'children': child_rows,
                  'own_required_bindings': sorted(required), 'required_bindings': sorted(all_required),
                  'own_unresolved': own_issues, 'canonical': canonical,
                  'key': _digest(canonical) if complete else None}
        self.nodes[identity] = result
        return result

    def extract(self):
        inputs, contexts = [], []
        if self.root.has_error:
            self.issue('program_parse_error', self.root)
            return inputs, contexts
        if not any(node.type in JSX_ELEMENTS for node in self.syntax):
            self.issue('no_jsx_syntax', self.root)
            return inputs, contexts
        for occurrence_index, occurrence in enumerate(self.occurrences):
            for expression in occurrence['input_expressions']:
                if not expression['slot'].startswith('arg'):
                    continue
                syntax = self.by_range[tuple(expression['range'])]
                try:
                    roots = self.roots(syntax)
                except _Unsupported as issue:
                    self.issue(issue.reason, issue.node, operation=occurrence_index, port=expression['slot'])
                    continue
                for root, instance in roots:
                    if root.type not in JSX_ELEMENTS:
                        self.issue('input_root_not_jsx:' + root.type, root, operation=occurrence_index, port=expression['slot'])
                        continue
                    tree = self.node(root)
                    input_id = len(inputs)
                    inputs.append({'id': input_id, 'operation': occurrence, 'port': expression['slot'],
                                   'input_expression': self.receipt(syntax), 'root': tree['id'],
                                   'instance': instance, 'key': tree['key']})
                    pending, visited = [tree['id']], set()
                    while pending:
                        parent_id = pending.pop()
                        if parent_id in visited:
                            continue
                        visited.add(parent_id)
                        parent = self.nodes[parent_id]
                        for slot, child in enumerate(parent['children']):
                            if child['kind'] != 'jsx':
                                continue
                            pending.append(child['node'])
                            hole = self.nodes[child['node']]
                            siblings = [row for number, row in enumerate(parent['children']) if number != slot]
                            if parent['own_unresolved'] or hole['constructor'] is None or any(row['key'] is None for row in siblings):
                                continue
                            required = set(parent['own_required_bindings']) | {
                                b for sibling in siblings for b in sibling['required_bindings']}
                            contexts.append({'id': len(contexts), 'input': input_id, 'parent': parent_id,
                                'child_slot': slot, 'hole': child['node'], 'hole_source': child['source'],
                                'hole_constructor': hole['constructor'], 'required_bindings': sorted(required)})
        return inputs, contexts


def extract_input_contexts(program, operation_occurrences, sources):
    """Extract from this material and exact occurrence/input-expression receipts.

    The caller chooses eligible operations; this function has no public-API or
    task-name policy. It reuses lexical JS bindings and recognizes finite literal
    for-of rows as distinct source instances, never a grouped-profile union.
    Parts not referenced by these owned primary-text expressions are not scanned.
    """
    suffix = PurePosixPath(program['path']).suffix
    if suffix not in _JS or '<' not in program['text']:
        return {'program': program['id'], 'nodes': {}, 'bindings': {}, 'inputs': [], 'contexts': [], 'context_index': {},
                'unresolved': [{'reason': 'unsupported_host_language' if suffix not in _JS else 'no_jsx_syntax_token'}],
                'stats': {'parsed': False, 'operations': len(operation_occurrences)}}
    source = sources[program['source']]['text'].encode()
    if '\n'.join(source[a:b].decode() for a, b in program['ranges']) != program['text']:
        raise ValueError('program_material_source_mismatch: ' + program['id'])
    model = _Inputs(program, operation_occurrences, sources)
    inputs, contexts = model.extract()
    index = defaultdict(list)
    for context in contexts:
        index[_digest(context['hole_constructor'])].append(context['id'])
    return {'program': program['id'], 'nodes': model.nodes, 'bindings': model.binding_records,
            'inputs': inputs, 'contexts': contexts, 'context_index': dict(index), 'unresolved': model.unresolved,
            'stats': {'parsed': True, 'operations': len(operation_occurrences),
                      'jsx_nodes': len(model.nodes), 'bound_inputs': len(inputs),
                      'closed_inputs': sum(row['key'] is not None for row in inputs),
                      'contexts': len(contexts)}}


def make_input_context_grafts(host, donor, pair_receipt):
    """One source-owned A root fills one nominally matching B child hole.

    Both sidecars must be the endpoints of the supplied actual pair. The caller
    owns domain membership. No same-API rule, attribute deletion, third material,
    source-catalog lookup or scoring occurs here. Shared tree keys describe
    source-closed syntax, not runtime/rendering equivalence.
    """
    proposals = []
    for supplied in host['inputs']:
        root = host['nodes'][supplied['root']]
        if root['key'] is None:
            continue
        for context_id in donor['context_index'].get(_digest(root['constructor']), ()):
            context = donor['contexts'][context_id]
            parent = donor['nodes'][context['parent']]
            children = [(child['kind'], child['key']) for child in parent['children']]
            children[context['child_slot']] = ('jsx', root['key'])
            canonical = ('jsx', parent['constructor'],
                         tuple((field['name'], field['value']) for field in parent['attributes']), tuple(children))
            environment = [{'program': sidecar['program'], 'binding': identity,
                            'source_binding': sidecar['bindings'][identity]}
                           for sidecar, identities in ((host, root['required_bindings']),
                                                       (donor, context['required_bindings']))
                           for identity in identities]
            proposals.append({'pair': pair_receipt, 'host_program': host['program'], 'donor_program': donor['program'],
                'host_input': supplied['id'], 'donor_context': context['id'],
                'host_operation': supplied['operation'],
                'donor_operation': donor['inputs'][context['input']]['operation'],
                'edit': {'input_expression': supplied['input_expression'], 'donor_parent': parent['source'],
                         'hole': context['hole_source'], 'child_slot': context['child_slot'],
                         'replacement': root['source']},
                'after_input_graph': {'parent': context['parent'], 'child_slot': context['child_slot'],
                                     'replacement_program': host['program'], 'replacement_node': root['id']},
                'canonical': canonical, 'after_key': _digest(canonical),
                'binding_environment': environment,
                'preserved_observer_receipts': supplied['operation']['observations'],
                'basis': 'single_parent_nominal_child_hole', 'unresolved': []})
    return proposals
