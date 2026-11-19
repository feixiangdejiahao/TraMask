"""Static test definitions; runtime instances and reachability are separate."""
from __future__ import annotations

import ast
from collections import Counter
import hashlib
from pathlib import PurePosixPath
import re

from .anchors import JS_REGISTRATION_TOKEN, js_test_registration, js_registration_contexts
from .source_text import decode_source


def _row(path, raw, name, start, end, framework):
    return {'id': hashlib.sha256((path + '\0' + name + '\0' + str(start)).encode()).hexdigest()[:24],
            'path': path, 'name': name, 'first_line': start, 'last_line': end,
            'framework': framework, 'source_sha256': hashlib.sha256(raw).hexdigest()}


def _parsed(units, spans):
    counts = Counter(unit['id'] for unit in units)
    ranges = {}
    for unit, span in zip(units, spans):
        if counts[unit['id']] > 1:
            unit['id'] = hashlib.sha256((unit['id'] + '\0' + str(span[0])).encode()).hexdigest()[:24]
        ranges[unit['id']] = span
    return {'units': units, 'ranges': ranges, 'status': 'parsed'}


def discover(path, raw, *, normalized=False, factory_definitions=None):
    """Parse function declarations without importing the subject repository."""
    suffix = PurePosixPath(path).suffix
    try:
        if suffix == '.py':
            return _python(path, raw, raw.decode('utf-8') if normalized else decode_source(path, raw))
        if suffix in {'.go', '.rs', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}:
            return _treesitter(path, raw, factory_definitions=factory_definitions)
    except (SyntaxError, UnicodeError) as error:
        return {'units': [], 'status': 'unresolved', 'reason': str(error)}
    return {'units': [], 'status': 'not_test_source'}


def _python(path, raw, text):
    normalized = text.encode('utf-8')
    tree = ast.parse(text)
    units, spans = [], []
    lines = normalized.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def visit(body, parents=(), is_test_class=False):
        for node in body:
            if isinstance(node, ast.ClassDef):
                test_class = node.name.startswith('Test') or any(ast.unparse(b).endswith('TestCase') for b in node.bases)
                visit(node.body, (*parents, node.name), test_class)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                name = '::'.join((*parents, node.name))
                if node.name.startswith('test') and (not parents or is_test_class):
                    unit = _row(path, raw, name, start, node.end_lineno, 'pytest_or_unittest')
                    units.append(unit)
                    spans.append([offsets[start - 1], offsets[node.end_lineno - 1] + node.end_col_offset])
    visit(tree.body)
    # Preserve assertion-bearing standalone scripts as a separate kind. The
    # presence of an assert is not a claim that execution reached that assert.
    def module_assertions(nodes):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Assert):
                return True
            if module_assertions(list(ast.iter_child_nodes(node))):
                return True
        return False
    if not units and module_assertions(tree.body):
        unit = _row(path, raw, '<script>', 1, len(raw.splitlines()), 'script')
        units.append(unit)
        spans.append([0, len(normalized)])
    return _parsed(units, spans)


def _treesitter(path, raw, *, factory_definitions=None):
    from tree_sitter import Language, Parser
    if path.endswith('.go'):
        import tree_sitter_go
        grammar, language = tree_sitter_go.language(), 'go'
    elif path.endswith('.rs'):
        import tree_sitter_rust
        grammar, language = tree_sitter_rust.language(), 'rust'
    else:
        import tree_sitter_typescript
        grammar = tree_sitter_typescript.language_tsx() if path.endswith(('.tsx', '.jsx')) else tree_sitter_typescript.language_typescript()
        language = 'javascript'
    root = Parser(Language(grammar)).parse(raw).root_node
    if root.has_error:
        raise SyntaxError('source_parse_error:' + path)
    units, spans = [], []
    unknown_units, unknown_spans, unknown_contexts = [], [], []
    if language == 'javascript' and not factory_definitions and not JS_REGISTRATION_TOKEN.search(raw):
        return {**_parsed([], []), 'unknown_units': [], 'unknown_ranges': {}, 'unknown_contexts': []}
    contexts, unknown = js_registration_contexts(raw, root) if language == 'javascript' else ({}, {})

    def add(name, node, framework, start=None):
        unit = _row(path, raw, name, node.start_point.row + 1, node.end_point.row + 1, framework)
        units.append(unit)
        spans.append([node.start_byte if start is None else start, node.end_byte])

    def text(node):
        return raw[node.start_byte:node.end_byte].decode() if node is not None else ''

    def visit(node, parents=()):
        if language == 'go' and node.type == 'function_declaration':
            name = text(node.child_by_field_name('name'))
            if name != 'TestMain' and re.match(r'^(?:Test|Example|Fuzz)(?:[^a-z]|$)', name):
                add(name, node, 'go')
        elif language == 'rust':
            if node.type == 'mod_item':
                parents = (*parents, text(node.child_by_field_name('name')))
            elif node.type == 'function_item':
                attrs, sibling, start = [], node.prev_named_sibling, node.start_byte
                while sibling is not None and sibling.type in {'attribute_item', 'line_comment', 'block_comment'}:
                    if sibling.type == 'attribute_item':
                        attrs.append(text(sibling))
                        start = sibling.start_byte
                    sibling = sibling.prev_named_sibling
                if any(re.search(r'#\[\s*(?:[\w:]+::)?test\s*(?:\(|\])', a) for a in attrs):
                    name = '::'.join((*parents, text(node.child_by_field_name('name'))))
                    add(name, node, 'rust', start)
        elif language == 'javascript' and node.type == 'call_expression':
            registration = js_test_registration(raw, node)
            args = node.child_by_field_name('arguments')
            values = [child for child in args.named_children if child.type != 'comment'] if args is not None else []
            if registration:
                literal = values[0].type == 'string'
                label = text(values[0])[1:-1] if literal else '<dynamic@' + str(node.start_point.row + 1) + '>'
                if registration in {'describe', 'suite', 'context'}:
                    parents = (*parents, label)
                elif (not contexts.get(node.id, {}).get('container', False)
                      and not _inside_registration_factory(node, contexts)):
                    add(' > '.join((*parents, label)), node, 'javascript')
                    ancestors = _conditional_registration_contexts(node, contexts)
                    if ancestors:
                        units[-1]['registration_status'] = 'unknown'
                        units[-1]['registration_scope'] = 'source_call'
                        units[-1]['unknown_registration_contexts'] = ancestors
                    # A real author's test owns its whole callback behavior.
                    # Calls used as stimuli/steps inside it are not independent
                    # top-level registrations merely because they share a root.
                    return []
            elif node.id in unknown:
                unit = _row(path, raw, '<unknown callback@' + str(node.start_point.row + 1) + '>',
                            node.start_point.row + 1, node.end_point.row + 1, 'javascript_unknown')
                unit['registration_status'] = 'unknown'
                unit['registration_scope'] = ('function_template' if _inside_registration_factory(node)
                                              else 'source_call')
                span = [node.start_byte, node.end_byte]
                if contexts.get(node.id, {}).get('conditional_container', False):
                    unknown_contexts.append({**unit, 'range': span,
                                             'basis': 'pure_unknown_callback_source_frame'})
                else:
                    unknown_units.append(unit)
                    unknown_spans.append(span)
                    ancestors = _conditional_registration_contexts(node, contexts)
                    if ancestors:
                        unit['unknown_registration_contexts'] = ancestors
                if contexts.get(node.id, {}).get('leaf_boundary', False):
                    return []
        return [(child,parents) for child in node.named_children]
    todo=[(root,())]
    while todo:
        node,parents=todo.pop()
        todo.extend(reversed(visit(node,parents)))
    parsed = _parsed(units, spans)
    if language == 'javascript':
        ambiguous = _parsed(unknown_units, unknown_spans)
        parsed['unknown_units'], parsed['unknown_ranges'] = ambiguous['units'], ambiguous['ranges']
        parsed['unknown_contexts'] = unknown_contexts
    if language == 'javascript' and factory_definitions:
        _factory_units(path, raw, root, factory_definitions, parsed, contexts, unknown)
    return parsed


def _conditional_registration_contexts(node, contexts):
    ancestors, parent = [], node.parent
    while parent is not None:
        if contexts.get(parent.id, {}).get('conditional_container', False):
            ancestors.append([parent.start_byte, parent.end_byte])
        parent = parent.parent
    return list(reversed(ancestors))


def _inside_registration_factory(node, contexts=None):
    parent = node.parent
    while parent is not None:
        if parent.type in {'function_declaration', 'generator_function_declaration', 'method_definition'}:
            return True
        if parent.type in {'arrow_function', 'function_expression'}:
            arguments = parent.parent
            call = arguments.parent if arguments is not None and arguments.type == 'arguments' else None
            # An ordinary suite can invoke a callback through a custom helper.
            # Its static test registrations still exist even when that helper
            # is not one of the builtin suite spellings. Only an uncalled
            # function value is a standalone registration template here.
            if call is None or call.type != 'call_expression':
                return True
            if contexts is not None and contexts.get(call.id, {}).get('leaf_boundary', False):
                return True
        parent = parent.parent
    return False


def _factory_units(path, raw, root, definitions, parsed, caller_contexts, caller_unknown):
    """Connect a real factory invocation to its source registration templates.

    This is source binding, not JavaScript execution. Object properties and
    literal arrays can be followed through formal parameters and for-of loops;
    computed/dynamic values retain an unresolved receipt. No factory or fixture
    property spelling participates in discovery.
    """
    from .anchors import _parser
    from .program_bindings import JavaScriptBindings

    caller_bindings = JavaScriptBindings(raw, root)
    files = {(path, raw): (root, caller_bindings, caller_contexts, caller_unknown)}
    templates_by_range = {}

    def nodes(root):
        pending = [root]
        while pending:
            node = pending.pop()
            yield node
            pending.extend(reversed(node.named_children))

    def text(ref):
        return ref['raw'][ref['node'].start_byte:ref['node'].end_byte].decode()

    def receipt(ref):
        return {k: ref[k] for k in ('source', 'path')} | {
            'range': [ref['node'].start_byte, ref['node'].end_byte],
            'text': text(ref)}

    def child(ref, node):
        return {**ref, 'node': node}

    def key(ref):
        value = text(ref)
        return value[1:-1] if ref['node'].type in {'string', 'string_literal'} else value

    def binding_key(ref, *, declaration=None):
        name = text(ref)
        return (ref['source'], ref['path'], *ref['binding_model'].key(
            name, declaration or ref['node'], declaration=declaration is not None))

    def value(ref, env, active=()):
        node = ref['node']
        if node.type in {'identifier', 'shorthand_property_identifier'}:
            name = binding_key(ref)
            if name in active:
                return None
            bound = env.get(name)
            return value(bound, env, (*active, name)) if bound is not None else ref
        if node.type in {'parenthesized_expression', 'as_expression', 'satisfies_expression'}:
            return value(child(ref, node.named_children[0]), env, active)
        if node.type == 'member_expression':
            base = value(child(ref, node.child_by_field_name('object')), env, active)
            member = node.child_by_field_name('property')
            if base is None or base['node'].type != 'object' or member is None:
                return None
            wanted = text(child(ref, member))
            for entry in base['node'].named_children:
                if entry.type == 'pair' and key(child(base, entry.child_by_field_name('key'))) == wanted:
                    return value(child(base, entry.child_by_field_name('value')), env, active)
                if entry.type == 'shorthand_property_identifier' and text(child(base, entry)) == wanted:
                    return value(child(base, entry), env, active)
            return None
        return ref

    def bind(pattern, actual, env, reference):
        if pattern.type in {'required_parameter', 'optional_parameter'}:
            pattern = pattern.child_by_field_name('pattern')
        if pattern.type in {'identifier', 'shorthand_property_identifier_pattern'}:
            env[binding_key(child(reference, pattern))] = actual
        elif pattern.type == 'object_pattern':
            bound = value(actual, env)
            if bound is None or bound['node'].type != 'object':
                return
            properties = {key(child(bound, entry.child_by_field_name('key'))):
                          child(bound, entry.child_by_field_name('value'))
                          for entry in bound['node'].named_children if entry.type == 'pair'}
            for entry in pattern.named_children:
                target = entry.child_by_field_name('value') if entry.type == 'pair_pattern' else entry
                name = entry.child_by_field_name('key') if entry.type == 'pair_pattern' else entry
                if key(child(reference, name)) in properties:
                    bind(target, properties[key(child(reference, name))], env, reference)

    for call in nodes(root):
        if call.type != 'call_expression':
            continue
        function = call.child_by_field_name('function')
        spelling = raw[function.start_byte:function.end_byte].decode()
        candidates = definitions.get((spelling, call.start_byte), ())
        if not candidates:
            continue
        # A declaration containing registrations is a template. Its invocation
        # supplies the actual inputs; merely parsing the declaration is not one.
        if _inside_registration_factory(call, caller_contexts):
            continue
        for definition in candidates:
            body_raw = definition['raw']
            file_key = (definition['path'], body_raw)
            if file_key not in files:
                tree = _parser(PurePosixPath(definition['path']).suffix).parse(body_raw).root_node
                bindings = JavaScriptBindings(body_raw, tree)
                contexts, unknown = js_registration_contexts(body_raw, tree, bindings)
                files[file_key] = tree, bindings, contexts, unknown
            tree, definition_bindings, context_calls, ambiguous_templates = files[file_key]
            span = tuple(definition['range'])
            template_key = (file_key, span)
            if template_key not in templates_by_range:
                target = tree.named_descendant_for_byte_range(*span)
                # Preorder selects the outermost named node at these exact coordinates.
                while target.parent is not None and (target.parent.start_byte, target.parent.end_byte) == span:
                    target = target.parent
                assert (target.start_byte, target.end_byte) == span
                def owned_template(node):
                    parent = node.parent
                    while parent is not None and parent != target:
                        if parent.type in {'function_declaration', 'generator_function_declaration', 'method_definition'}:
                            return False
                        if parent.type in {'arrow_function', 'function_expression'}:
                            arguments = parent.parent
                            call = arguments.parent if arguments is not None and arguments.type == 'arguments' else None
                            if call is None or call.id not in context_calls:
                                return False
                            if context_calls[call.id]['leaf_boundary']:
                                return False
                        parent = parent.parent
                    return True

                templates = [node for node in nodes(target)
                             if (js_test_registration(body_raw, node) in {'it', 'test', 'specify'}
                                 or node.id in ambiguous_templates)
                             and not context_calls.get(node.id, {}).get('container', False)
                             and not context_calls.get(node.id, {}).get('conditional_container', False)
                             and owned_template(node)]
                templates_by_range[template_key] = target, templates
            target, templates = templates_by_range[template_key]
            if not templates:
                continue
            body_sha256 = hashlib.sha256(body_raw).hexdigest()
            reference = {**definition, 'node': target, 'binding_model': definition_bindings}
            actuals = [node for node in call.child_by_field_name('arguments').named_children if node.type != 'comment']
            parameters = target.child_by_field_name('parameters')
            formals = ([node for node in parameters.named_children if node.type != 'comment'] if parameters is not None
                       else [target.child_by_field_name('parameter')])
            env, arguments = {}, []
            for formal, actual in zip(formals, actuals):
                actual_ref = {'path': path, 'source': None, 'raw': raw, 'node': actual,
                              'binding_model': caller_bindings}
                bind(formal, actual_ref, env, reference)
                arguments.append({'formal': receipt(child(reference, formal)),
                                  'actual': receipt(actual_ref)})
            local_values = {}
            for node in nodes(target):
                if node.type == 'variable_declarator':
                    name, expression = node.child_by_field_name('name'), node.child_by_field_name('value')
                    if name.type == 'identifier' and expression is not None:
                        local_values[binding_key(child(reference, name), declaration=node)] = child(reference, expression)
            cases, unresolved = [], []
            for template in templates:
                unknown_frames = [
                    {'source': definition['source'], 'path': definition['path'],
                     'sha256': body_sha256, 'range': span}
                    for span in _conditional_registration_contexts(template, context_calls)]
                loops, parent = [], template.parent
                while parent is not None and parent != target:
                    if parent.type == 'for_in_statement':
                        loops.append(parent)
                    parent = parent.parent
                contexts = [({**local_values, **env}, [])]
                for loop in reversed(loops):
                    expanded = []
                    for bindings, iterations in contexts:
                        collection = value(child(reference, loop.child_by_field_name('right')), bindings)
                        operator = loop.child_by_field_name('operator')
                        if (operator is None or text(child(reference, operator)) != 'of'
                                or collection is None or collection['node'].type != 'array'):
                            unresolved.append({'reason': 'factory_iteration_not_literal_array',
                                               'template': receipt(child(reference, template)),
                                               'iteration': receipt(child(reference, loop))})
                            if unknown_frames:
                                unresolved[-1]['unknown_registration_contexts'] = unknown_frames
                            continue
                        for item in collection['node'].named_children:
                            if item.type == 'comment':
                                continue
                            instance = dict(bindings)
                            item_ref = child(collection, item)
                            bind(loop.child_by_field_name('left'), item_ref, instance, reference)
                            expanded.append((instance, iterations + [receipt(item_ref)]))
                    contexts = expanded
                for bindings, iterations in contexts:
                    label_node = next(node for node in template.child_by_field_name('arguments').named_children
                                      if node.type != 'comment')
                    label = value(child(reference, label_node), bindings)
                    reads = []
                    for node in nodes(template):
                        if node.type == 'member_expression':
                            resolved = value(child(reference, node), bindings)
                            if resolved is not None and resolved['source'] is None:
                                reads.append({'read': receipt(child(reference, node)), 'actual': receipt(resolved)})
                    cases.append({'name': key(label) if label is not None else '<dynamic>',
                                  'template': receipt(child(reference, template)),
                                  'iterations': iterations, 'bindings': reads,
                                  'registration_status': ('unknown' if unknown_frames or template.id in ambiguous_templates
                                      and (label is None or label['node'].type not in {'string', 'template_string'})
                                      else 'source_named_callback')})
                    if unknown_frames:
                        cases[-1]['unknown_registration_contexts'] = unknown_frames
            if not cases and not unresolved:
                continue
            registration = {'factory': receipt(reference),
                            'invocation': receipt({'source': None, 'path': path, 'raw': raw, 'node': call}),
                            'arguments': arguments,
                            'cases': cases, 'unresolved': unresolved,
                            'basis': 'source_invocation_parameter_and_iteration_bindings'}
            label = spelling + ' [' + str(len(cases)) + ' registrations]'
            unit = _row(path, raw, label, call.start_point.row + 1, call.end_point.row + 1,
                        'javascript_factory')
            unit['factory_registration'] = registration
            if (any(case['registration_status'] == 'unknown' for case in cases)
                    or any(issue.get('unknown_registration_contexts') for issue in unresolved)):
                unit['registration_status'], unit['registration_scope'] = 'unknown', 'factory_invocation'
                parsed['unknown_units'].append(unit)
                parsed['unknown_ranges'][unit['id']] = [call.start_byte, call.end_byte]
            else:
                parsed['units'].append(unit)
                parsed['ranges'][unit['id']] = [call.start_byte, call.end_byte]
