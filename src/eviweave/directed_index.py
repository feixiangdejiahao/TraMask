"""Cold, batched discovery of historical syntax for a selected validation slice.

The index locates candidates. It does not claim that a nominal type, field or
call name proves a producer-consumer relation. Sources use the same normalized
UTF-8 coordinates as D/F; their path and historical context remain separate
from the shared syntax cache.
"""
import ast
from collections import defaultdict
import hashlib
from pathlib import PurePosixPath
import re
from time import perf_counter

from .anchors import (
    FUNCTIONS, IDENTIFIER, JSX_ELEMENTS, STRINGS, SUFFIXES, _call_name, _parser,
    js_test_registration, jsx_element_parts,
)


CALLS = {'call', 'call_expression', 'new_expression'}
MEMBERS = {'attribute', 'selector_expression', 'field_expression', 'member_expression'}
DECLARATIONS = FUNCTIONS | {'method_elem', 'function_signature_item'}
ANONYMOUS = {'arrow_function', 'lambda', 'function_expression', 'func_literal', 'closure_expression'}
OWNERS = {'class_definition', 'class_declaration', 'interface_declaration',
          'type_spec', 'struct_item', 'enum_item', 'trait_item', 'type_alias_declaration'}
ASSIGNMENTS = {'assignment', 'annotated_assignment', 'variable_declarator',
               'short_var_declaration', 'var_spec', 'let_declaration'}
BUILTINS = {'__str__': 'str', '__repr__': 'repr', '__len__': 'len', '__hash__': 'hash'}
# Shared primitive annotations and generic wrappers do not witness an API
# carrier. This affects inferred signature queries, never explicit API seeds.
GENERIC_TYPES = set('''any Any object error bool boolean byte rune string str bytes bytearray
    int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr
    float float32 float64 complex complex64 complex128 number void unknown never
    None null undefined comparable u8 u16 u32 u64 u128 usize i8 i16 i32 i64 i128 isize
    f32 f64 char List Dict Tuple Set FrozenSet Optional Union Literal Annotated
    list dict tuple set frozenset Array ReadonlyArray Record Partial Pick Omit
    Promise Result Option Iterator Iterable Sequence Mapping Callable Coroutine Awaitable
    Type type NoReturn Never Generic TypeVar Self'''.split())


def _grammar(path):
    suffix = PurePosixPath(path).suffix
    if suffix in {'.py', '.go', '.rs'}:
        return suffix
    if suffix in SUFFIXES:
        return '.tsx' if suffix in {'.tsx', '.jsx'} else '.ts'
    return None


def _text(raw, node):
    return raw[node.start_byte:node.end_byte].decode()


def _words(raw, node):
    return set() if node is None else set(IDENTIFIER.findall(_text(raw, node)))


def _interfaces(grammar, raw, node):
    if node is None:
        return set()
    if grammar == '.go' and node.type == 'parameter_list':
        return {name for child in node.named_children
                for name in _interfaces(grammar, raw, child.child_by_field_name('type'))}
    if node.type in {'qualified_type', 'scoped_type_identifier'}:
        leaf = node.child_by_field_name('name')
        value = _text(raw, node)
        name = _text(raw, leaf) if leaf is not None else re.split(r'\.|::', value)[-1]
        return {name, value}
    names = _words(raw, node)
    # Package paths in qualified type syntax are not independent carriers.
    todo = [node]
    while todo:
        item = todo.pop()
        if item.type in {'qualified_type', 'scoped_type_identifier'}:
            full = _text(raw, item)
            parts = re.split(r'\.|::', full)
            names.difference_update(parts[:-1])
            names.update(_interfaces(grammar, raw, item))
        else:
            todo.extend(item.named_children)
    return names


def _member_parts(raw, node):
    member = next((node.child_by_field_name(f) for f in ('attribute', 'field', 'property')
                   if node.child_by_field_name(f) is not None), None)
    base = next((node.child_by_field_name(f) for f in ('object', 'operand', 'value')
                 if node.child_by_field_name(f) is not None), None)
    if member is None or base is None:
        return None, None
    return _value_name(raw, base), _text(raw, member)


def _value_name(raw, node):
    if node is None:
        return None
    if node.type in {'identifier', 'type_identifier', 'field_identifier', 'property_identifier', 'package_identifier'}:
        return _text(raw, node)
    if node.type in {'generic_type', 'generic_function'}:
        return _value_name(raw, node.child_by_field_name('type') or node.child_by_field_name('function'))
    if node.type in {'scoped_identifier', 'scoped_type_identifier', 'qualified_type'}:
        base = node.child_by_field_name('path') or node.child_by_field_name('package')
        name = node.child_by_field_name('name')
        prefix = _value_name(raw, base)
        suffix = _value_name(raw, name)
        return prefix + '.' + suffix if prefix is not None and suffix is not None else None
    if node.type in MEMBERS:
        base, name = _member_parts(raw, node)
        return base + '.' + name if base is not None and name is not None else None
    return None


def _call_target(raw, node):
    if node is None or node.type not in CALLS:
        return None
    return (_value_name(raw, node.child_by_field_name('function') or node.child_by_field_name('constructor'))
            or _call_name(raw, node))


def _label(value):
    return value is not None and re.fullmatch(r'[A-Za-z_$][\w$]*(?:[.:-][A-Za-z_$][\w$]*)*', value) is not None


def _registration_call(name):
    return re.fullmatch(r'(?:register\w*|defineBuiltin\w*|on|once|subscribe)', name, re.I) is not None


def _registry_map(raw, node):
    parent = node.parent
    if parent is None or parent.type not in ASSIGNMENTS:
        return False
    binding = next((parent.child_by_field_name(k) for k in ('left', 'name', 'pattern')
                    if parent.child_by_field_name(k) is not None), None)
    name = _value_name(raw, binding)
    return name is not None and re.search(r'builtin|registry|dispatch|callback|handler|functions|funcs', name, re.I) is not None


def _owner_name(value):
    return None if value is None else re.sub(r'<.*>', '', value).replace('::', '.')


def _requested_owner(owner, requested):
    return owner is not None and any(_owner_name(name).rsplit('.', 1)[-1] == owner.rsplit('.', 1)[-1]
                                     for name in requested)


def _declaration_triggers(declaration, queries):
    name, owner = declaration['name'], declaration['owner']
    if not declaration['method']:
        return {target for target in queries['names'] if target.rsplit('.', 1)[-1] == name}
    return {target for target in queries['names'] if '.' in target and target.rsplit('.', 1)[-1] == name
            and _requested_owner(owner, {target.rsplit('.', 1)[0]})}


def _string(raw, node):
    value = _text(raw, node)
    if value.startswith('`'):
        return value[1:-1] if '${' not in value else None
    try:
        result = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return None
    return result if isinstance(result, str) else None


def _bounds(node, unit):
    if unit is not None:
        return unit
    current = node
    while current.parent is not None and current.parent.type not in {
        'module', 'source_file', 'program', 'class_body', 'declaration_list'}:
        current = current.parent
    return current.start_byte, current.end_byte


def _single(raw, node):
    if node is None:
        return None
    if node.type in {'identifier', 'field_identifier'}:
        return _text(raw, node)
    if node.type in {'expression_list', 'pattern_list', 'identifier_list'} and len(node.named_children) == 1:
        return _single(raw, node.named_children[0])
    return None


def _first_value(node):
    if node is not None and node.type in {'expression_list', 'expression_statement', 'literal_element'} and len(node.named_children) == 1:
        return node.named_children[0]
    return node


def _function_name(raw, node):
    name = node.child_by_field_name('name')
    if name is not None:
        return _text(raw, name)
    if node.type not in ANONYMOUS:
        return None
    parent = node.parent
    if parent is None:
        return None
    if parent.type in ASSIGNMENTS:
        target = next((parent.child_by_field_name(k) for k in ('left', 'name', 'pattern')
                       if parent.child_by_field_name(k) is not None), None)
        return _value_name(raw, target)
    if parent.type in {'pair', 'property_assignment'}:
        return _value_name(raw, parent.child_by_field_name('key'))
    return None


def _shallow(grammar, raw, *, root=None):
    """One parser invocation; no SourceGraph, CFG, call graph or type inference."""
    if root is None:
        root = _parser(grammar).parse(raw).root_node
    operations, declarations, assignments, imports, registrations, literals, issues = [], [], [], [], [], [], []
    scopes = {None: None}
    stack = [(root, None, None, None)]
    while stack:
        node, scope, owner, unit = stack.pop()
        if node.type == 'jsx_closing_element':
            continue
        name_node = node.child_by_field_name('name')
        if node.type in OWNERS and name_node is not None:
            owner = _text(raw, name_node)
        elif node.type == 'impl_item':
            target = node.child_by_field_name('type')
            owner = None if target is None else _text(raw, target)
        if node.type == 'method_declaration':
            receiver = node.child_by_field_name('receiver')
            if receiver is not None:
                names = IDENTIFIER.findall(_text(raw, receiver))
                owner = names[-1] if names else None
        if node.type in DECLARATIONS or node.type in ANONYMOUS:
            outer = scope
            scope = node.start_byte
            scopes[scope] = outer
            unit = node.start_byte, node.end_byte
            function_name = _function_name(raw, node)
            if function_name is not None:
                declaration_owner = _owner_name(owner) if outer is None else None
                method = (declaration_owner is not None or node.type in {
                    'method_declaration', 'method_definition', 'method_elem', 'function_signature_item'}
                    or node.parent is not None and node.parent.type in {'pair', 'property_assignment'})
                if '.' in function_name:
                    declaration_owner, function_name = function_name.rsplit('.', 1)
                    method = True
                returned = node.child_by_field_name('return_type') or node.child_by_field_name('result')
                parameters = node.child_by_field_name('parameters')
                inputs = set()
                parameter_ports = []
                if parameters is not None:
                    for number, parameter in enumerate(parameters.named_children):
                        types = _interfaces(grammar, raw, parameter.child_by_field_name('type'))
                        inputs.update(types)
                        names = list(parameter.children_by_field_name('name'))
                        if not names:
                            binding = parameter.child_by_field_name('pattern')
                            if binding is None:
                                binding = next((child for child in parameter.named_children
                                                if child.type == 'identifier'), None)
                            if binding is not None:
                                names = [binding]
                        for binding in names:
                            binding_name = _single(raw, binding)
                            if binding_name is not None:
                                parameter_ports.append({'role': number, 'name': binding_name,
                                                        'start': binding.start_byte, 'end': binding.end_byte,
                                                        'types': types})
                                assignments.append({'name': binding_name, 'scope': scope,
                                                    'start': binding.start_byte, 'end': binding.end_byte,
                                                    'kind': 'parameter', 'target': None, 'types': types,
                                                    'value_start': None, 'value_end': None})
                declarations.append({'name': function_name, 'owner': declaration_owner, 'method': method,
                                     'start': node.start_byte, 'end': node.end_byte,
                                     'returns': _interfaces(grammar, raw, returned), 'inputs': inputs,
                                     'parameters': parameter_ports,
                                     'unit_start': unit[0], 'unit_end': unit[1]})
        if node.type in CALLS and js_test_registration(raw, node) is not None:
            unit = node.start_byte, node.end_byte
        if node.type == 'ERROR':
            issues.append({'kind': 'source_parse_error', 'start': node.start_byte, 'end': node.end_byte})
        issues.extend({'kind': 'source_parse_error', 'start': child.start_byte, 'end': child.end_byte}
                      for child in node.children if child.is_missing)

        if node.type in CALLS:
            name = _call_name(raw, node)
            callee = node.child_by_field_name('function')
            if node.type == 'new_expression':
                callee = node.child_by_field_name('constructor')
            if name is not None:
                receiver, member = _member_parts(raw, callee) if callee.type in MEMBERS else (None, None)
                arguments = node.child_by_field_name('arguments')
                args = [] if arguments is None else arguments.named_children
                static_target = _value_name(raw, callee)
                operations.append({'kind': 'call', 'name': name, 'target': static_target or name,
                                   'target_resolution': 'static_path' if static_target is not None else 'computed_receiver',
                                   'receiver': receiver, 'scope': scope, 'owner': owner,
                                   'receiver_producer': _call_target(raw, next((callee.child_by_field_name(f)
                                                          for f in ('object', 'operand', 'value')
                                                          if callee.child_by_field_name(f) is not None), None)),
                                   'start': node.start_byte, 'end': node.end_byte,
                                   'unit_start': _bounds(node, unit)[0], 'unit_end': _bounds(node, unit)[1],
                                   'arguments': [(i, _value_name(raw, a), a.start_byte, a.end_byte, _call_target(raw, a))
                                                 for i, a in enumerate(args)],
                                   'argument_literals': [(i, _string(raw, a)) for i, a in enumerate(args)
                                                         if a.type in STRINGS]})
                if len(args) >= 2 and args[0].type in STRINGS and _registration_call(name):
                    label, target = _string(raw, args[0]), _value_name(raw, args[1])
                    if _label(label) and target is not None:
                        registrations.append({'label': label, 'target': target,
                                              'start': node.start_byte, 'end': node.end_byte})
        elif node.type in JSX_ELEMENTS:
            component, attributes, children = jsx_element_parts(raw, node)
            target = _text(raw, component) if component is not None else '<fragment>'
            name = target.rsplit('.', 1)[-1]
            operations.append({'kind': 'jsx_element', 'name': name, 'target': target,
                               'target_resolution': 'jsx_tag_syntax', 'receiver': None,
                               'receiver_producer': None, 'scope': scope, 'owner': owner,
                               'start': node.start_byte, 'end': node.end_byte,
                               'unit_start': _bounds(node, unit)[0], 'unit_end': _bounds(node, unit)[1],
                               'fields': [role.split(':', 2)[2] for role, _ in attributes
                                          if role.startswith('property:')], 'arguments': [],
                               'property_ports': [(role, _value_name(raw, value), value.start_byte,
                                                   value.end_byte, _call_target(raw, value))
                                                  for role, value in attributes],
                               'children_ports': [(number, _value_name(raw, value), value.start_byte,
                                                   value.end_byte, _call_target(raw, value))
                                                  for number, value in enumerate(children)]})
        elif node.type in MEMBERS:
            # A method call is already represented by its complete call range.
            parent = node.parent
            callee = None if parent is None else parent.child_by_field_name('function')
            if callee != node:
                receiver, name = _member_parts(raw, node)
                if name is not None:
                    static_target = _value_name(raw, node)
                    operations.append({'kind': 'field', 'name': name, 'target': static_target or name,
                                       'target_resolution': 'static_path' if static_target is not None else 'computed_receiver',
                                       'receiver': receiver, 'scope': scope, 'owner': owner,
                                       'receiver_producer': None,
                                       'start': node.start_byte, 'end': node.end_byte,
                                       'unit_start': _bounds(node, unit)[0], 'unit_end': _bounds(node, unit)[1],
                                       'arguments': []})

        if node.type in ASSIGNMENTS:
            left = next((node.child_by_field_name(k) for k in ('left', 'name', 'pattern')
                         if node.child_by_field_name(k) is not None), None)
            right = next((node.child_by_field_name(k) for k in ('right', 'value')
                          if node.child_by_field_name(k) is not None), None)
            binding, value = _single(raw, left), _first_value(right)
            if binding is not None:
                target, kind = _value_name(raw, value), 'alias'
                if value is not None and value.type in CALLS:
                    target, kind = _call_target(raw, value), 'call_result'
                elif value is not None and value.type in {'composite_literal', 'struct_expression'}:
                    target, kind = _value_name(raw, value.child_by_field_name('type') or value.child_by_field_name('name')), 'constructed_value'
                assignments.append({'name': binding, 'scope': scope, 'start': node.start_byte, 'end': node.end_byte,
                                    'kind': kind, 'target': target,
                                    'value_start': None if value is None else value.start_byte,
                                    'value_end': None if value is None else value.end_byte,
                                    'types': _interfaces(grammar, raw, node.child_by_field_name('type'))})

        if node.type in {'import_statement', 'import_from_statement', 'import_spec', 'use_declaration'}:
            imports.append(_text(raw, node))
        if node.type in {'pair', 'property_assignment', 'keyed_element'} and _registry_map(raw, node.parent):
            key = node.child_by_field_name('key')
            value = node.child_by_field_name('value')
            if key is not None and value is not None:
                key = _first_value(key)
                value = _first_value(value)
                label = _string(raw, key) if key.type in STRINGS else None
                target = _value_name(raw, value)
                if _label(label) and target is not None:
                    registrations.append({'label': label, 'target': target,
                                          'start': node.start_byte, 'end': node.end_byte})
        if node.type in {'literal_value', 'object', 'dictionary'}:
            labels, targets = [], []
            for field in node.named_children:
                if field.type not in {'pair', 'property_assignment', 'keyed_element'}:
                    continue
                value = _first_value(field.child_by_field_name('value'))
                key = _first_value(field.child_by_field_name('key'))
                if value is None or key is None:
                    continue
                role = _value_name(raw, key)
                role = '' if role is None else role.lower()
                if value.type in STRINGS:
                    label = _string(raw, value)
                    if role in {'name', 'key', 'id'} and _label(label):
                        labels.append(label)
                else:
                    target = _value_name(raw, value)
                    if role in {'fast', 'fn', 'func', 'function', 'handler', 'callback'} and target is not None:
                        targets.append(target)
            # Explicit record-shaped dispatch: {Name:"errtype", Fast:ErrType}.
            # This records the local association, not callable execution.
            registrations.extend({'label': label, 'target': target,
                                  'start': node.start_byte, 'end': node.end_byte}
                                 for label in labels for target in targets)
        if node.type in STRINGS:
            value = _string(raw, node)
            if value is not None:
                literals.append({'value': value, 'start': node.start_byte, 'end': node.end_byte,
                                 'scope': scope, 'owner': owner,
                                 'unit_start': _bounds(node, unit)[0], 'unit_end': _bounds(node, unit)[1]})
        stack.extend((child, scope, owner, unit) for child in reversed(node.named_children))
    bindings = defaultdict(list)
    for assignment in assignments:
        bindings[assignment['scope'], assignment['name']].append(assignment)
    return {'operations': operations, 'declarations': declarations, 'assignments': assignments,
            'bindings': bindings,
            'imports': imports, 'registrations': registrations, 'literals': literals,
            'scopes': scopes, 'issues': issues}


def _aliases(statements):
    """Only explicit import spellings; context-qualified resolution belongs to F."""
    result = {}
    for text in statements:
        match = re.match(r'from\s+([.\w]+)\s+import\s+(.+)', text, re.S)
        if match:
            for item in match[2].strip('() \n').split(','):
                names = item.strip().split(' as ')
                if names[0] and names[0] != '*':
                    result[names[-1]] = match[1] + '.' + names[0]
            continue
        match = re.match(r'import\s+([\w.]+)(?:\s+as\s+(\w+))?$', text)
        if match:
            result[match[2] or match[1].split('.')[0]] = match[1]
            continue
        match = re.search(r'\bfrom\s+[\'"]([^\'"]+)[\'"]', text)
        if match:
            module = match[1]
            named = re.search(r'\{([^}]+)\}', text)
            if named:
                for item in named[1].split(','):
                    names = item.strip().removeprefix('type ').split(' as ')
                    if names[0]:
                        result[names[-1]] = module + '.' + names[0]
            namespace = re.search(r'\*\s+as\s+(\w+)', text)
            if namespace:
                result[namespace[1]] = module
            default = re.match(r'import\s+(\w+)\s*(?:,|from)', text)
            if default:
                result[default[1]] = module + '.default'
            continue
        match = re.match(r'(?:(\w+)\s+)?["`]([^"`]+)["`]', text)
        if match:
            result[match[1] or match[2].rsplit('/', 1)[-1]] = match[2]
            continue
        match = re.match(r'use\s+([\w:]+)(?:\s+as\s+(\w+))?\s*;', text)
        if match:
            result[match[2] or match[1].split('::')[-1]] = match[1]
    return result


def _canonical(name, aliases):
    if name is None:
        return None
    head, separator, tail = name.replace('::', '.').partition('.')
    return aliases.get(head, head).replace('::', '.') + separator + tail


def _names(name):
    return set() if name is None else set(IDENTIFIER.findall(name)) | {name}


def _origins(syntax, name, scope, position, aliases, seen=None):
    """May-preceding lexical aliases, not a reaching-definition analysis."""
    if name is None or not IDENTIFIER.fullmatch(name):
        return []
    if seen is None:
        seen = set()
    key = scope, name
    if key in seen:
        return []
    seen = seen | {key}
    current = scope
    while True:
        rows = [a for a in syntax['bindings'].get((current, name), ()) if a['start'] < position]
        if rows:
            origins = []
            for row in rows:
                origins.append({'kind': row['kind'], 'target': _canonical(row['target'], aliases),
                                'types': row['types'], 'scope': current, 'start': row['start'],
                                'certainty': 'may_preceding_lexical_assignment'})
                if row['kind'] == 'alias':
                    origins.extend(_origins(syntax, row['target'], current, row['start'], aliases, seen))
            return origins
        if current is None:
            return []
        current = syntax['scopes'][current]


def _query_tokens(queries):
    tokens = set()
    for field in ('names', 'owners', 'fields'):
        for value in queries[field]:
            names = IDENTIFIER.findall(value)
            if names:
                # Package prefixes such as fs or runtime are not independent
                # requests. Explicit aliases retain the leaf in their import.
                tokens.add(names[-1])
    return tokens


def _path_match(path, query):
    # Empty literal data is not a resource path. In particular, stripping the
    # slash from a root-path request must not make it match every empty string.
    if path == '':
        return False
    normalized = path.replace('\\', '/').rstrip('/')
    target = query.replace('\\', '/').removeprefix('./').rstrip('/')
    return normalized == target or normalized.endswith('/' + target)


def _expand(syntax, queries, callables):
    changes = []
    for declaration in syntax['declarations']:
        name, owner = declaration['name'], declaration['owner']
        name_triggers = _declaration_triggers(declaration, queries)
        owner_triggers = {value for value in queries['owners'] if _requested_owner(owner, {value})}
        constructors = {value for value in queries['names'] if owner is not None
                        and value.rsplit('.', 1)[-1] == owner.rsplit('.', 1)[-1]}
        for previous in constructors | (name_triggers if declaration['method'] else set()):
            if owner is not None:
                changes.append(('owners', owner, 'constructor_owner_declaration', previous,
                                declaration['start'], declaration['end']))
        triggers = name_triggers | owner_triggers
        for previous in triggers:
            for value in declaration['returns'] | declaration['inputs']:
                if re.split(r'\.|::', value)[-1] not in GENERIC_TYPES:
                    changes.append(('owners', value, 'declaration_interface', previous,
                                    declaration['start'], declaration['end']))
        for previous in owner_triggers:
            for target in (owner + '.' + name, name):
                changes.append(('names', target, 'interface_member', previous,
                                declaration['start'], declaration['end']))
        for returned in declaration['returns'] & queries['owners']:
            targets = (owner + '.' + name, name) if declaration['method'] and owner is not None else (name,)
            for target in targets:
                changes.append(('names', target, 'returns_requested_interface', returned,
                                declaration['start'], declaration['end']))
        if name in BUILTINS:
            for previous in triggers | ({name} if name in queries['names'] else set()):
                changes.append(('names', BUILTINS[name], 'language_protocol', previous,
                                declaration['start'], declaration['end']))
    aliases = _aliases(syntax['imports'])
    for registration in syntax['registrations']:
        target = _canonical(registration['target'], aliases)
        if registration['label'] in queries['names']:
            for value in (target, target.rsplit('.', 1)[-1]):
                changes.append(('names', value, 'explicit_registration', registration['label'],
                                registration['start'], registration['end']))
        if (target in queries['names'] or target.rsplit('.', 1)[-1] in queries['names']) and (
                target in callables or target.rsplit('.', 1)[-1] in callables):
            changes.append(('names', registration['label'], 'explicit_registration', target,
                            registration['start'], registration['end']))
    return changes


def search_materials(sources, queries, *, mode='directed', rounds=2):
    """Search one trial's complete source pool, batching all selected Agent seeds.

    ``queries`` contains names/owners/fields/paths/seed_sources sets. Sources
    contain id/path/raw/kind/context/origin. Eager and directed calls own cold
    caches and execute identical declaration expansion and candidate rules.
    ``seed_sources`` describes provenance and never excludes those sources.
    """
    assert mode in {'directed', 'eager'}
    started = perf_counter()
    active = {field: set(queries[field]) for field in ('names', 'owners', 'fields', 'paths', 'seed_sources')}
    active['names'] = {name.replace('::', '.') for name in active['names']}
    active['owners'] = {name.replace('::', '.') for name in active['owners']}
    cache, parsed, issues, expansions = {}, {}, [], []
    expansion_edges = set()
    metadata = {}
    for source in sources:
        grammar = _grammar(source['path'])
        key = grammar, hashlib.sha256(source['raw']).hexdigest()
        metadata[source['id']] = grammar, key
    scanned_bytes = parse_bytes = parse_seconds = 0
    scan_passes = 0

    def parse(source):
        nonlocal parse_bytes, parse_seconds
        grammar, key = metadata[source['id']]
        if key not in cache:
            before = perf_counter()
            cache[key] = _shallow(grammar, source['raw'])
            parse_seconds += perf_counter() - before
            parse_bytes += len(source['raw'])
        parsed[source['id']] = cache[key]

    if mode == 'eager':
        for source in sources:
            if metadata[source['id']][0] is not None:
                parse(source)
    scanned_content = set()
    for stage in range(rounds + 1):
        if mode == 'directed':
            tokens = _query_tokens(active)
            content_hits = {}
            for source in sources:
                grammar, key = metadata[source['id']]
                if source['id'] in parsed or grammar is None:
                    continue
                if key not in content_hits:
                    raw = source['raw']
                    scanned_bytes += len(raw)
                    content_hits[key] = (any(t in tokens for t in IDENTIFIER.findall(raw.decode()))
                                         or '<fragment>' in active['names'] and b'<>' in raw
                                         or any(path.encode() in raw for path in active['paths']))
                    scanned_content.add(key)
                if content_hits[key]:
                    parse(source)
            scan_passes += 1
        if stage == rounds:
            break
        additions = []
        callables = {name for syntax in parsed.values() for d in syntax['declarations']
                     for name in ([d['owner'] + '.' + d['name'], d['name']]
                                  if d['method'] and d['owner'] is not None else [d['name']])}
        for source in sources:
            if source['id'] in parsed:
                additions.extend((source['id'], *change) for change in _expand(parsed[source['id']], active, callables))
        added = False
        for source, field, value, basis, previous, start, end in sorted(additions, key=repr):
            edge = source, field, value, basis, previous, start, end
            if edge not in expansion_edges:
                expansion_edges.add(edge)
                expansions.append({'source': source, 'field': field, 'value': value, 'from': previous,
                                   'basis': basis, 'start': start, 'end': end, 'round': stage + 1})
            if value not in active[field]:
                active[field].add(value)
                added = True
        if not added:
            break

    hits = []
    for source in sources:
        identity = source['id']
        for path in sorted(active['paths']):
            if _path_match(source['path'], path):
                hits.append({'source': identity, 'path': source['path'], 'context': source['context'],
                             'origin': source['origin'], 'kind': 'material', 'name': path,
                             'start': 0, 'end': len(source['raw']), 'unit_start': 0, 'unit_end': len(source['raw']),
                             'basis': ['resource_path_candidate'], 'certainty': 'path_candidate'})
        if identity not in parsed:
            continue
        syntax = parsed[identity]
        aliases = _aliases(syntax['imports'])
        issues.extend({'source': identity, **issue} for issue in syntax['issues'])
        for operation in syntax['operations']:
            target = _canonical(operation['target'], aliases)
            receiver = operation['receiver']
            owner_names = _names(_canonical(receiver, aliases))
            if receiver in {'self', 'cls'}:
                owner_names.update(_names(operation['owner']))
            origins = _origins(syntax, receiver, operation['scope'], operation['start'], aliases)
            for origin in origins:
                owner_names.update(origin['types'])
                if origin['kind'] == 'constructed_value' or _names(origin['target']) & active['owners']:
                    owner_names.update(_names(origin['target']))
            basis = []
            if operation['kind'] in {'call', 'jsx_element'} and (
                    operation['name'] in active['names'] or target in active['names']
                    or target.rsplit('.', 1)[-1] in active['names']):
                basis.append('jsx_element_syntax' if operation['kind'] == 'jsx_element' else 'nominal_operation')
            if operation['kind'] == 'jsx_element' and set(operation['fields']) & active['fields']:
                basis.append('jsx_property_candidate')
            if owner_names & active['owners']:
                basis.append('owner_interface_candidate')
            if operation['kind'] == 'field' and operation['name'] in active['fields']:
                basis.append('field_state_candidate')
            if any(_names(o['target']) & active['names'] for o in origins if o['kind'] == 'call_result'):
                basis.append('receiver_from_requested_producer')
            if _names(_canonical(operation['receiver_producer'], aliases)) & active['names']:
                basis.append('receiver_from_requested_producer')
            input_origins = []
            for role, name, start, end, direct_producer in operation['arguments']:
                if _names(_canonical(direct_producer, aliases)) & active['names']:
                    input_origins.append({'role': role, 'start': start, 'end': end,
                                          'producer': _canonical(direct_producer, aliases), 'assignment': None})
                for origin in _origins(syntax, name, operation['scope'], operation['start'], aliases):
                    if origin['kind'] == 'call_result' and _names(origin['target']) & active['names']:
                        input_origins.append({'role': role, 'start': start, 'end': end,
                                              'producer': origin['target'], 'assignment': origin['start']})
            if input_origins:
                basis.append('argument_from_requested_producer')
            if basis:
                hits.append({'source': identity, 'path': source['path'], 'context': source['context'],
                             'origin': source['origin'], 'kind': operation['kind'], 'name': operation['name'],
                             'target': target, 'receiver': receiver,
                             'target_resolution': operation['target_resolution'],
                             'start': operation['start'], 'end': operation['end'],
                             'unit_start': operation['unit_start'], 'unit_end': operation['unit_end'],
                             'basis': basis, 'certainty': 'syntactic_candidate',
                             'owner_candidates': sorted(owner_names & active['owners']),
                             'receiver_producers': [{'producer': o['target'], 'assignment': o['start']}
                                                   for o in origins if o['kind'] == 'call_result' and o['target'] is not None],
                             'producer_inputs': input_origins})
                if receiver is not None and not origins and not owner_names & active['owners']:
                    issues.append({'source': identity, 'kind': 'receiver_binding_unresolved',
                                   'start': operation['start'], 'end': operation['end']})
                if any(o['kind'] == 'call_result' and o['target'] is None for o in origins):
                    issues.append({'source': identity, 'kind': 'receiver_producer_unresolved',
                                   'start': operation['start'], 'end': operation['end']})
        for declaration in syntax['declarations']:
            if declaration['name'] in active['names'] or declaration['owner'] in active['owners']:
                hits.append({'source': identity, 'path': source['path'], 'context': source['context'],
                             'origin': source['origin'], 'kind': 'declaration', 'name': declaration['name'],
                             'start': declaration['start'], 'end': declaration['end'],
                             'unit_start': declaration['unit_start'], 'unit_end': declaration['unit_end'],
                             'owner': declaration['owner'],
                             'input_interfaces': sorted(declaration['inputs']),
                             'result_interfaces': sorted(declaration['returns']),
                             'basis': ['interface_declaration'], 'certainty': 'source_declaration'})
        for literal in syntax['literals']:
            if any(_path_match(literal['value'], path) for path in active['paths']):
                hits.append({'source': identity, 'path': source['path'], 'context': source['context'],
                             'origin': source['origin'], 'kind': 'input_string', 'name': literal['value'],
                             'start': literal['start'], 'end': literal['end'],
                             'unit_start': literal['unit_start'], 'unit_end': literal['unit_end'],
                             'basis': ['literal_resource_path_candidate'], 'certainty': 'path_candidate'})
            calls = set(re.findall(r'\b([A-Za-z_$][\w$]*)\s*\(', literal['value']))
            fields = set(re.findall(r'\.([A-Za-z_$][\w$]*)', literal['value']))
            for kind, matches in [('input_operation_candidate', calls & active['names']),
                                  ('input_field_candidate', fields & active['fields'])]:
                for name in sorted(matches):
                    hits.append({'source': identity, 'path': source['path'], 'context': source['context'],
                                 'origin': source['origin'], 'kind': 'input_string', 'name': name,
                                 'start': literal['start'], 'end': literal['end'],
                                 'unit_start': literal['unit_start'], 'unit_end': literal['unit_end'],
                                 'basis': [kind], 'certainty': 'source_input_candidate'})
    hits.sort(key=lambda h: (str(h['source']), h['start'], h['end'], h['kind'], h['name']))
    return {'hits': hits, 'queries': {k: sorted(v, key=str) for k, v in active.items()},
            'parsed_sources': sorted(parsed, key=str),
            'expansions': expansions, 'issues': issues,
            'metrics': {'mode': mode, 'source_versions': len(sources),
                        'unique_contents': len(set(metadata.values())), 'parsed_contents': len(cache),
                        'parsed_source_versions': len(parsed), 'parsed_bytes': parse_bytes,
                        'parse_seconds': parse_seconds, 'scan_passes': scan_passes,
                        'scanned_contents': len(scanned_content), 'scanned_bytes': scanned_bytes,
                        'hits': len(hits), 'elapsed_seconds': perf_counter() - started}}


def queries_from_sources(sources, seed_ranges, *, syntax_cache=None):
    """Extract only operation/field/interface names from selected source ranges."""
    by_id = {source['id']: source for source in sources}
    queries = {name: set() for name in ('names', 'owners', 'fields', 'paths', 'seed_sources')}
    cache = {} if syntax_cache is None else syntax_cache
    for seed in seed_ranges:
        source = by_id[seed['source']]
        queries['seed_sources'].add(source['id'])
        grammar = _grammar(source['path'])
        if grammar is None:
            continue
        key = grammar, hashlib.sha256(source['raw']).hexdigest()
        if key not in cache:
            cache[key] = _shallow(grammar, source['raw'])
        syntax = cache[key]
        aliases = _aliases(syntax['imports'])
        for operation in syntax['operations']:
            if seed['start'] <= operation['start'] and operation['end'] <= seed['end']:
                field = 'names' if operation['kind'] in {'call', 'jsx_element'} else 'fields'
                queries[field].add(operation['name'])
                canonical = _canonical(operation['target'], aliases)
                if operation['kind'] in {'call', 'jsx_element'} and canonical != operation['name']:
                    queries['names'].add(canonical)
                if operation['kind'] == 'jsx_element':
                    queries['fields'].update(operation['fields'])
        for literal in syntax['literals']:
            if seed['start'] <= literal['start'] and literal['end'] <= seed['end']:
                if '/' in literal['value']:
                    queries['paths'].add(literal['value'])
                # Embedded programs remain inputs. Call-shaped text is a
                # retrieval hint, not a claim that those calls executed.
                queries['names'].update(re.findall(r'\b([A-Za-z_$][\w$]*)\s*\(', literal['value']))
                queries['fields'].update(re.findall(r'\.([A-Za-z_$][\w$]*)', literal['value']))
    return queries
