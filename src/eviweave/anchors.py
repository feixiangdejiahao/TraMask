"""Deterministic, syntactic candidates for a later dependence slice.

Names prioritize slice seeds, not evidence eligibility. Unmatched or unparsed
material remains in B's complete candidate list. No task classifier, manual
evidence, verifier, or model call participates in locating seeds.
"""
from bisect import bisect_right
import codecs
from functools import lru_cache
from pathlib import PurePosixPath
import re
import threading


IDENTIFIER = re.compile(r'[A-Za-z_$][A-Za-z_0-9$]*')
SUFFIXES = {'.py', '.go', '.rs', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}
FUNCTIONS = {'function_definition', 'function_declaration', 'method_declaration',
             'function_item', 'method_definition', 'generator_function_declaration'}
DECLARATIONS = FUNCTIONS | {'class_definition', 'class_declaration', 'type_spec',
                            'struct_item', 'enum_item', 'trait_item', 'interface_declaration',
                            'type_alias_declaration'}
STRINGS = {'string', 'raw_string_literal', 'interpreted_string_literal',
           'string_literal', 'template_string', 'char_literal'}
JS_REGISTRATION_NAMES = {'describe', 'suite', 'context', 'it', 'test', 'specify'}
# Any registered leaf or opaque callback frame contains an original root token.
# A match only admits AST inspection. Comments and strings may match as well.
JS_REGISTRATION_TOKEN = re.compile(rb'\b(?:' + b'|'.join(
    name.encode() for name in sorted(JS_REGISTRATION_NAMES)) + rb')\b')
JSX_ELEMENTS = {'jsx_element', 'jsx_self_closing_element'}
JS_TEST_HOOKS = {'beforeEach', 'afterEach', 'beforeAll', 'afterAll',
                 'before', 'after', 'setup', 'teardown'}


_PARSER_TLS = threading.local()


@lru_cache(maxsize=None)
def _language(suffix):
    from tree_sitter import Language
    if suffix == '.py':
        import tree_sitter_python
        grammar = tree_sitter_python.language()
    elif suffix == '.go':
        import tree_sitter_go
        grammar = tree_sitter_go.language()
    elif suffix == '.rs':
        import tree_sitter_rust
        grammar = tree_sitter_rust.language()
    else:
        import tree_sitter_typescript
        grammar = (tree_sitter_typescript.language_tsx() if suffix in {'.tsx', '.jsx'}
                   else tree_sitter_typescript.language_typescript())
    return Language(grammar)


def _parser(suffix):
    from tree_sitter import Parser
    cache = getattr(_PARSER_TLS, 'parsers', None)
    if cache is None:
        cache = {}
        _PARSER_TLS.parsers = cache
    key = '.tsx' if suffix in {'.tsx', '.jsx'} else (suffix if suffix in {'.py', '.go', '.rs'} else '.ts')
    parser = cache.get(key)
    if parser is None:
        parser = Parser(_language(key))
        cache[key] = parser
    return parser


def _nodes(root):
    """Yield a source subtree in pre-order, visiting named children only."""
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _text(raw, node):
    return raw[node.start_byte:node.end_byte].decode()


def _call_name(raw, node):
    function = node.child_by_field_name('function')
    if node.type == 'new_expression':
        function = node.child_by_field_name('constructor')
    if function is None:
        return None
    while function.type == 'generic_function':
        function = function.child_by_field_name('function')
    if function.type in {'identifier', 'type_identifier'}:
        return _text(raw, function)
    for field in ('attribute', 'field', 'property', 'name'):
        member = function.child_by_field_name(field)
        if member is not None and member.type in {'identifier', 'field_identifier',
                                                  'property_identifier', 'type_identifier'}:
            return _text(raw, member)
    # Calls through a computed expression remain unresolved, rather than
    # interpreting text in a generic argument/string as an API name.
    return None


def rust_macro_calls(raw, root):
    """Locate call-shaped token groups hidden inside Rust macro invocations.

    A balanced ``name(...)`` group provides a retrieval site, not evidence of
    macro expansion or an executed call. Literal contents remain opaque. Source
    coordinates and the owning macro are retained for later interpretation.
    """
    calls = {}
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(node.named_children)
        if node.type != 'macro_invocation':
            continue
        macro = node.child_by_field_name('macro')
        macro_name = _text(raw, macro)
        trees = [c for c in node.named_children if c.type == 'token_tree']
        while trees:
            tree = trees.pop()
            children = tree.children
            trees.extend(c for c in children if c.type == 'token_tree')
            for i, argument_tree in enumerate(children):
                if (argument_tree.type != 'token_tree' or i == 0
                        or raw[argument_tree.start_byte:argument_tree.start_byte + 1] != b'('):
                    continue
                callee = children[i - 1]
                if callee.type not in {'identifier', 'scoped_identifier', 'field_identifier'}:
                    continue
                first = i - 1
                while (first >= 2 and _text(raw, children[first - 1]) in {'.', '::'}
                       and children[first - 2].type in {'identifier', 'scoped_identifier', 'field_identifier',
                                                        'crate', 'self', 'super'}):
                    first -= 2
                begin = children[first].start_byte
                spelling = raw[begin:callee.end_byte].decode()
                arguments, argument = [], []
                for token in argument_tree.children[1:-1]:
                    if _text(raw, token) == ',':
                        if argument:
                            arguments.append([argument[0].start_byte, argument[-1].end_byte])
                        argument = []
                    else:
                        argument.append(token)
                if argument:
                    arguments.append([argument[0].start_byte, argument[-1].end_byte])
                end = argument_tree.end_byte
                calls[begin, end] = {
                    'name': _text(raw, callee).split('::')[-1], 'spelling': spelling,
                    'range': [begin, end], 'arguments': arguments,
                    'macro': macro_name, 'macro_range': [node.start_byte, node.end_byte],
                    'basis': 'balanced_rust_macro_tokens',
                }
    return [calls[key] for key in sorted(calls)]


def _js_registration_call(raw, node):
    """The source spelling and real argument slots of one call chain."""
    if node.type != 'call_expression':
        return None
    callee = node.child_by_field_name('function')
    arguments = node.child_by_field_name('arguments')
    if callee is None or arguments is None:
        return None
    members, head = [], callee
    while head.type in {'member_expression', 'call_expression'}:
        if head.type == 'call_expression':
            head = head.child_by_field_name('function')
        else:
            members.append(_text(raw, head.child_by_field_name('property')))
            head = head.child_by_field_name('object')
    values = [value for value in arguments.named_children if value.type != 'comment']
    return head, list(reversed(members)), values


def js_test_registration(raw, node):
    """Recognize registration argument syntax, without a modifier registry.

    A literal name followed by a callback admits custom test APIs. A callback
    in the first slot is unambiguous only for a direct root or skip/only chain;
    other callback calls remain material candidates in ``js_registration_contexts``.
    This is source syntax, not proof that JavaScript executed the call.
    """
    call = _js_registration_call(raw, node)
    if call is None:
        return None
    head, members, values = call
    if head.type != 'identifier' or _text(raw, head) not in JS_REGISTRATION_NAMES:
        return None
    name = _text(raw, head)
    callbacks = {'arrow_function', 'function_expression'}
    direct = all(member in {'skip', 'only'} for member in members)
    if values and (
            values[0].type in {'string', 'template_string'}
            and any(value.type in callbacks for value in values[1:])
            or direct and any(value.type in callbacks for value in values)
            or members and members[-1] == 'todo'
            and all(member in {'skip', 'only'} for member in members[:-1])
            and values[0].type in {'string', 'template_string'}):
        return name
    return None


def js_registration_contexts(raw, root, bindings=None):
    """Separate callback execution frames from individual registration bodies.

    Contexts retain source structure and lexical namespace identities; they do
    not assert that an arbitrary callback API is a suite. Ambiguous rooted calls
    remain explicit unknown material rather than being discarded by API spelling.
    """
    from .program_bindings import JavaScriptBindings
    if not JS_REGISTRATION_TOKEN.search(raw):
        return {}, {}
    bindings = bindings or JavaScriptBindings(raw, root)
    calls, pending = {}, [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if node.type == 'call_expression':
            calls[node.id] = node
    contexts, unknown = {}, {}

    def namespace(node):
        parts = _js_registration_call(raw, node)
        if parts is None or parts[0].type != 'identifier':
            return None
        head = parts[0]
        return bindings.key(_text(raw, head), head)

    def context(node):
        if node.id not in contexts:
            _, _, values = _js_registration_call(raw, node)
            callbacks = [value for value in values
                         if value.type in {'arrow_function', 'function_expression'}]
            spaces = {namespace(node)}
            for callback in callbacks:
                parameters = callback.child_by_field_name('parameters') or callback.child_by_field_name('parameter')
                entries = ([parameters] if parameters is not None and parameters.type == 'identifier'
                           else parameters.named_children if parameters is not None else [])
                for parameter in entries:
                    pattern = parameter.child_by_field_name('pattern') or parameter
                    if pattern.type == 'identifier':
                        spaces.add(bindings.key(_text(raw, pattern), pattern))
            contexts[node.id] = {'call': node, 'callbacks': callbacks,
                                 'namespaces': spaces, 'setup_namespaces': set(spaces),
                                 'container': False}
        return contexts[node.id]

    def class_evaluation(node):
        """Source evaluated while defining a class, excluding deferred bodies."""
        regions = [child for child in node.named_children if child.type == 'decorator']
        for heritage in node.named_children:
            if heritage.type == 'class_heritage':
                regions.extend(clause.child_by_field_name('value') for clause in heritage.named_children
                               if clause.type == 'extends_clause')
        for member in node.child_by_field_name('body').named_children:
            if member.type in {'decorator', 'class_static_block'}:
                regions.append(member)
                continue
            regions.extend(child for child in member.named_children if child.type == 'decorator')
            name, value = member.child_by_field_name('name'), member.child_by_field_name('value')
            if name is not None and name.type == 'computed_property_name':
                regions.append(name)
            if value is not None and any(child.type == 'static' for child in member.children):
                regions.append(value)
        return regions

    def inert_initializer(node):
        """Only syntax whose evaluation cannot invoke authored behavior.

        An unused value is not a lexical provider. Unknown evaluation therefore
        stays with the outer test, including spreads, coercion and property
        reads. Function parameters/bodies and ordinary method bodies are deferred.
        """
        if node is None or node.type in {'number', 'string', 'true', 'false', 'null',
                                         'function_expression', 'generator_function',
                                         'arrow_function'}:
            return True
        children = [child for child in node.named_children if child.type != 'comment']
        if node.type == 'template_string':
            return not any(child.type == 'template_substitution' for child in children)
        if node.type == 'class':
            return not class_evaluation(node)
        if node.type in {'parenthesized_expression', 'array'}:
            return all(inert_initializer(child) for child in children)
        if node.type == 'object':
            for member in children:
                if member.type not in {'pair', 'method_definition'}:
                    return False
                key = member.child_by_field_name('key') or member.child_by_field_name('name')
                if key.type == 'computed_property_name':
                    return False
                if member.type == 'pair' and not inert_initializer(member.child_by_field_name('value')):
                    return False
            return True
        return False

    def pure_callback(callback, spaces, *, conditional_frames=False):
        """Check the source-only registration/provider container shape.

        A same-namespace call establishes a source frame, not a suite role.
        Ordinary executed expressions, return values and assertion wrappers
        belong to the author's outer test. Declarations used by registrations
        are lexical providers; an unused effectful initializer is own behavior.
        """
        body = callback.child_by_field_name('body')
        # An expression callback returns its value to its caller. Like an
        # explicit return, this is authored behavior, not a discarded grouping.
        if body.type != 'statement_block':
            return False
        reference_bounds, todo = {}, [body]
        while todo:
            part = todo.pop()
            if part.type in {'identifier', 'shorthand_property_identifier'}:
                key = bindings.key(_text(raw, part), part)
                bounds = reference_bounds.setdefault(key, [part.start_byte, part.start_byte])
                bounds[0] = min(bounds[0], part.start_byte)
                bounds[1] = max(bounds[1], part.start_byte)
            todo.extend(part.named_children)
        class_effects, todo = [], [body]
        while todo:
            part = todo.pop()
            if part.type in JavaScriptBindings.FUNCTIONS:
                continue
            if part.type in {'class_declaration', 'class'}:
                # These regions can execute through implicit getters/coercion
                # too; absence of a spelled call is not a purity proof.
                class_effects.extend(region.start_byte for region in class_evaluation(part))
                continue
            todo.extend(part.named_children)
        class_effects.sort()
        pending = [body]
        while pending:
            node = pending.pop()
            kind = node.type
            children = [child for child in node.named_children if child.type != 'comment']
            if kind in {'statement_block', 'expression_statement', 'parenthesized_expression',
                        'await_expression', 'sequence_expression'}:
                pending.extend(children)
            elif kind in {'comment', 'empty_statement', 'function_declaration',
                          'generator_function_declaration',
                          'interface_declaration', 'type_alias_declaration'}:
                continue
            elif kind == 'class_declaration':
                if class_evaluation(node):
                    return False
            elif kind in {'lexical_declaration', 'variable_declaration'}:
                for declaration in children:
                    if declaration.type != 'variable_declarator':
                        continue
                    pattern = declaration.child_by_field_name('name')
                    identifiers, todo = [], [pattern]
                    while todo:
                        part = todo.pop()
                        if part.type in {'identifier', 'shorthand_property_identifier_pattern'}:
                            identifiers.append(part)
                        else:
                            todo.extend(part.named_children)
                    keys = {bindings.key(_text(raw, identifier), identifier, declaration=True)
                            for identifier in identifiers}
                    used = any(key in reference_bounds
                               and (reference_bounds[key][0] < declaration.start_byte
                                    or reference_bounds[key][1] >= declaration.end_byte)
                               for key in keys)
                    first_class = bisect_right(class_effects, declaration.start_byte - 1)
                    class_effectful = first_class < len(class_effects) and class_effects[first_class] < declaration.end_byte
                    if class_effectful or not used and (
                            pattern.type != 'identifier'
                            or not inert_initializer(declaration.child_by_field_name('value'))):
                        return False
            elif kind == 'call_expression':
                if js_test_registration(raw, node) or _call_name(raw, node) in JS_TEST_HOOKS:
                    continue
                parts = _js_registration_call(raw, node)
                callbacks = [value for value in parts[2]
                             if value.type in {'arrow_function', 'function_expression'}]
                if namespace(node) in spaces and not callbacks:
                    continue
                conditional = (conditional_frames and node.id in contexts
                               and contexts[node.id].get('conditional_container', False))
                if (not callbacks or not conditional and (
                        node.id not in inferred or not contexts[node.id]['namespaces'] & spaces)):
                    return False
                # This call is an execution frame. Its result is not consumed
                # by a different call/member expression here.
                pending.extend(value.child_by_field_name('body') for value in callbacks)
            elif kind == 'if_statement':
                pending.extend(child for field in ('consequence', 'alternative')
                               if (child := node.child_by_field_name(field)) is not None)
            elif kind == 'else_clause':
                pending.extend(children)
            elif kind in {'for_statement', 'for_in_statement', 'while_statement', 'do_statement'}:
                pending.append(node.child_by_field_name('body'))
            elif kind == 'switch_statement':
                pending.append(node.child_by_field_name('body'))
            elif kind in {'switch_body', 'switch_case', 'switch_default'}:
                pending.extend(child for child in children if child != node.child_by_field_name('value'))
            elif kind in {'break_statement', 'continue_statement'}:
                continue
            elif kind == 'binary_expression' and _text(raw, node.child_by_field_name('operator')) in {'&&', '||', '??'}:
                pending.append(node.child_by_field_name('right'))
            elif kind == 'ternary_expression':
                pending.extend(node.child_by_field_name(field) for field in ('consequence', 'alternative'))
            else:
                return False
        return True

    inferred = set()
    for node in calls.values():
        registration = js_test_registration(raw, node)
        if registration in {'describe', 'suite', 'context'}:
            context(node)['container'] = True
        elif registration is None:
            head, _, values = _js_registration_call(raw, node)
            if (head.type == 'identifier' and _text(raw, head) in JS_REGISTRATION_NAMES
                    and any(value.type in {'arrow_function', 'function_expression'} for value in values)):
                unknown[node.id] = node

    for node in calls.values():
        if js_test_registration(raw, node) not in {'it', 'test', 'specify'}:
            continue
        space, parent = namespace(node), node.parent
        while parent is not None:
            if parent.type in JavaScriptBindings.FUNCTIONS:
                arguments = parent.parent
                call = (arguments.parent if arguments is not None and arguments.type == 'arguments'
                        else None)
                if parent.type not in {'arrow_function', 'function_expression'} or call is None or call.type != 'call_expression':
                    break
                owner = context(call)
                # A callback is an execution frame. Only the source-shape
                # check below decides whether its owner has no own behavior;
                # this does not assign a suite name to array/helper callbacks.
                if space in owner['namespaces']:
                    inferred.add(call.id)
                owner['setup_namespaces'].add(space)
            parent = parent.parent
    for identity, owner in contexts.items():
        pure = all(pure_callback(callback, owner['setup_namespaces'])
                   for callback in owner['callbacks'])
        owner['container'] |= identity in inferred and pure
        opaque = not owner['container'] and identity not in inferred
        if opaque and js_test_registration(raw, owner['call']) is None:
            unknown[identity] = owner['call']
        owner['leaf_boundary'] = (not owner['container']
                                  and (js_test_registration(raw, owner['call']) in {'it', 'test', 'specify'}
                                       or identity in unknown and (opaque or not pure)))
        if not owner['leaf_boundary'] or identity not in unknown:
            unknown.pop(identity, None)
    # An unknown consumer is not proven to be a suite. Its pure callback can
    # nevertheless supply conditional, individually named source materials.
    # Keep the original unknown owner as provenance, not as an aggregate test.
    # Classify these only after authored test boundaries are fixed: an oracle
    # inside an author's test must never turn that outer test into a container.
    for identity, owner in sorted(contexts.items(),
                                  key=lambda item: item[1]['call'].start_byte, reverse=True):
        if identity in unknown and js_test_registration(raw, owner['call']) is None:
            owner['conditional_container'] = all(
                pure_callback(callback, owner['setup_namespaces'], conditional_frames=True)
                for callback in owner['callbacks'])
            if owner['conditional_container']:
                owner['leaf_boundary'] = False
    return contexts, unknown


def jsx_element_parts(raw, node):
    """JSX construction syntax; a tag does not establish component invocation."""
    def expression_value(value):
        if value.type == 'jsx_expression':
            operands = [child for child in value.named_children if child.type != 'comment']
            if len(operands) == 1:
                return operands[0]
        return value

    opening = node.child_by_field_name('open_tag') if node.type == 'jsx_element' else node
    name = opening.child_by_field_name('name')
    attributes = []
    for number, attribute in enumerate(opening.children_by_field_name('attribute')):
        if attribute.type == 'jsx_attribute':
            key, *values = [child for child in attribute.named_children if child.type != 'comment']
            role = 'property:' + str(number) + ':' + _text(raw, key)
            value = values[0] if values else attribute
        else:
            role, value = 'spread:' + str(number), attribute
        attributes.append((role, expression_value(value)))
    closing = node.child_by_field_name('close_tag')
    children = ([child for child in node.named_children if child not in {opening, closing}]
                if node.type == 'jsx_element' else [])
    children = [expression_value(child) for child in children if child.type != 'comment'
                and not (child.type == 'jsx_expression'
                         and all(operand.type == 'comment' for operand in child.named_children))]
    return name, attributes, children


def source_parse_errors(root):
    errors = []
    if root.has_error:
        todo = [root]
        while todo:
            node = todo.pop()
            if node.is_error or node.is_missing:
                errors.append({'start': node.start_byte, 'end': node.end_byte,
                               'line': node.start_point.row + 1, 'kind': node.type})
            todo.extend(reversed(node.children))
    return errors


def parse_source(path, raw):
    """Index calls, other names and literal carriers in lexical source units.

    A unit is an outer function/method, a JS test registration, or a top-level
    statement. Nested helpers stay in their enclosing function. A source with
    a syntax error is recorded, without indexing its recovered syntax tree.
    """
    root = _parser(PurePosixPath(path).suffix).parse(raw).root_node
    declarations, units = [], []
    if root.has_error:
        return {'units': [], 'declarations': [], 'parse_errors': source_parse_errors(root)}

    def visit(node, current=None, owner=None):
        name = node.child_by_field_name('name')
        if node.type in {'class_definition', 'class_declaration', 'struct_item', 'trait_item', 'interface_declaration'}:
            owner = _text(raw, name) if name is not None else None
        elif node.type == 'impl_item':
            type_node = node.child_by_field_name('type')
            owner = _text(raw, type_node) if type_node is not None else None
        declaration_owner = owner
        if node.type == 'method_declaration':
            receiver = node.child_by_field_name('receiver')
            if receiver is not None:
                identifiers = re.findall(r'[A-Za-z_][A-Za-z_0-9]*', _text(raw, receiver))
                declaration_owner = identifiers[-1] if identifiers else None
        if node.type in DECLARATIONS and name is not None:
            declaration = node.parent if node.parent.type == 'decorated_definition' else node
            declarations.append({'name': _text(raw, name), 'start': declaration.start_byte,
                                 'end': declaration.end_byte, 'first_line': declaration.start_point.row + 1,
                                 'last_line': declaration.end_point.row + 1,
                                 'kind': node.type, 'owner': declaration_owner})
        if node.type in {'variable_declarator', 'assignment', 'assignment_expression'}:
            value = node.child_by_field_name('value') or node.child_by_field_name('right')
            binding = name or node.child_by_field_name('left')
            if value is not None and value.type in {'arrow_function', 'function_expression', 'lambda'}:
                if binding is not None:
                    identifier = (binding.child_by_field_name('property') or
                                  binding.child_by_field_name('attribute') or binding)
                    declarations.append({'name': _text(raw, identifier), 'start': node.start_byte,
                                         'end': node.end_byte, 'first_line': node.start_point.row + 1,
                                         'last_line': node.end_point.row + 1,
                                         'kind': value.type, 'owner': declaration_owner})
        call_name = _call_name(raw, node) if node.type in {'call', 'call_expression', 'new_expression'} else None
        registration = js_test_registration(raw, node) in {'test', 'it', 'specify'}
        outer_function = node.type in FUNCTIONS and (current is None or current['kind'] == 'statement')
        if registration or outer_function:
            current = None
        if current is None and not node.has_error and node.type not in {
            'module', 'source_file', 'program', 'class_definition', 'class_declaration',
            'class_body', 'block', 'declaration_list', 'impl_item', 'mod_item',
            'comment', 'line_comment', 'block_comment', 'decorated_definition'}:
            current = {'start': node.start_byte, 'end': node.end_byte,
                       'first_line': node.start_point.row + 1, 'last_line': node.end_point.row + 1,
                       'name': _text(raw, name) if name is not None else '<' + node.type + '>',
                       'kind': 'function' if node.type in FUNCTIONS or registration else 'statement',
                       'calls': {}, 'uses': {}, 'literals': {},
                       'members': {}, 'keys': {}, 'jsx': {}, 'input_literals': {}, 'defines': []}
            units.append(current)
        if current is not None:
            if node.type in FUNCTIONS and node.start_byte == current['start'] and name is not None:
                current['defines'].append(_text(raw, name))
            if node.type == 'variable_declarator':
                value = node.child_by_field_name('value')
                container = node.parent
                if container.parent is not None and container.parent.type == 'export_statement':
                    container = container.parent
                if (value is not None and value.type in {'arrow_function', 'function_expression'}
                        and name is not None and current['start'] == container.start_byte):
                    current['name'] = _text(raw, name)
                    current['defines'].append(_text(raw, name))
            if current['kind'] == 'statement':
                if node.type in {'assignment', 'augmented_assignment', 'named_expression'}:
                    left = node.child_by_field_name('left') or node.child_by_field_name('name')
                    if left is not None and left.type == 'identifier':
                        current['defines'].append(_text(raw, left))
                elif node.type in {'variable_declarator', 'const_item', 'static_item', 'var_spec'}:
                    binding = node.child_by_field_name('name')
                    if binding is not None and binding.type == 'identifier':
                        current['defines'].append(_text(raw, binding))
                elif node.type in {'import_statement', 'import_from_statement', 'use_declaration'}:
                    todo = list(node.named_children)
                    while todo:
                        child = todo.pop()
                        if child.type in {'identifier', 'type_identifier'}:
                            current['defines'].append(_text(raw, child))
                        elif child.type not in STRINGS:
                            todo.extend(child.named_children)
                elif node.type == 'import_spec':
                    alias = node.child_by_field_name('name')
                    path_node = node.child_by_field_name('path')
                    if alias is not None:
                        current['defines'].append(_text(raw, alias))
                    elif path_node is not None:
                        current['defines'].append(_text(raw, path_node).strip('"`').split('/')[-1])
            if call_name is not None:
                current['calls'].setdefault(call_name, []).append([node.start_byte, node.end_byte])
            if node.type in STRINGS:
                words = sorted(set(IDENTIFIER.findall(_text(raw, node))))
                for word in words:
                    current['literals'].setdefault(word, []).append([node.start_byte, node.end_byte])
                parent = node.parent
                # A string used as an index or object key is an observed or
                # configured field, not just arbitrary test input text.
                is_key = parent is not None and (
                    parent.type in {'subscript', 'subscript_expression', 'index_expression'}
                    and parent.named_children[-1] == node
                    or parent.type in {'pair', 'property_assignment'}
                    and parent.child_by_field_name('key') == node)
                if is_key:
                    for word in words:
                        current['keys'].setdefault(word, []).append([parent.start_byte, parent.end_byte])
                is_label = False
                if parent is not None and parent.type in {'arguments', 'argument_list'}:
                    registration_call = parent.parent
                    registration_name = (_call_name(raw, registration_call)
                                         if registration_call.type in {'call', 'call_expression'} else None)
                    is_label = registration_name in {'test', 'it', 'specify', 'describe', 'suite', 'context'} and parent.named_children[0] == node
                is_docstring = parent is not None and parent.type == 'expression_statement'
                if not is_label and not is_docstring:
                    for word in words:
                        current['input_literals'].setdefault(word, []).append([node.start_byte, node.end_byte])
                return [(child,current,owner) for child in node.named_children
                        if child.type in {'interpolation','template_substitution'}]
            if node.type in {'identifier', 'field_identifier', 'property_identifier',
                             'shorthand_property_identifier', 'shorthand_property_identifier_pattern',
                             'type_identifier'}:
                parent = node.parent
                declares = parent is not None and parent.type in DECLARATIONS and parent.child_by_field_name('name') == node
                if not declares:
                    current['uses'].setdefault(_text(raw, node), []).append([node.start_byte, node.end_byte])
                    word = _text(raw, node)
                    if parent is not None:
                        if parent.type in {'attribute', 'selector_expression', 'field_expression', 'member_expression'}:
                            member = next((parent.child_by_field_name(field) for field in ('attribute', 'field', 'property')
                                           if parent.child_by_field_name(field) is not None), None)
                            if member == node:
                                current['members'].setdefault(word, []).append([parent.start_byte, parent.end_byte])
                        if parent.type in {'pair', 'pair_pattern', 'property_assignment', 'property_signature',
                                           'field_declaration', 'field_definition', 'keyword_argument'}:
                            key = parent.child_by_field_name('key') or parent.child_by_field_name('name')
                            if key == node:
                                current['keys'].setdefault(word, []).append([parent.start_byte, parent.end_byte])
                        if parent.type in {'jsx_opening_element', 'jsx_self_closing_element'} and parent.child_by_field_name('name') == node:
                            current['jsx'].setdefault(word, []).append([parent.start_byte, parent.end_byte])
        return [(child,current,owner) for child in node.named_children]
    todo=[(root,None,None)]
    while todo:
        node,current,owner=todo.pop()
        todo.extend(reversed(visit(node,current,owner)))
    if PurePosixPath(path).suffix == '.rs':
        for call in rust_macro_calls(raw, root):
            begin, end = call['range']
            owners = [u for u in units if u['start'] <= begin and end <= u['end']]
            if owners:
                unit = min(owners, key=lambda u: u['end'] - u['start'])
                unit['calls'].setdefault(call['name'], []).append([begin, end])
    return {'units': units, 'declarations': declarations, 'parse_errors': []}


def changed_lines(patch):
    """Map Git diff paths to new lines, including both boundaries of a deletion."""
    changes, deletions = {}, {}
    path, line, in_hunk = None, 0, False
    for text in patch.splitlines():
        if text.startswith('diff --git '):
            path, in_hunk = None, False
        elif text.startswith('@@ '):
            match = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', text)
            old_left = int(match[2]) if match[2] is not None else 1
            new_left = int(match[4]) if match[4] is not None else 1
            line = int(match[3])
            in_hunk = old_left > 0 or new_left > 0
        elif in_hunk:
            if text.startswith('+'):
                if path != '/dev/null':
                    changes[path].add(line)
                line += 1
                new_left -= 1
            elif text.startswith('-'):
                if path != '/dev/null':
                    changes[path].add(max(1, line))
                    deletions[path].add(max(1, line))
                old_left -= 1
            elif text.startswith(' '):
                line += 1
                old_left -= 1
                new_left -= 1
            if old_left == 0 and new_left == 0:
                in_hunk = False
        elif text.startswith('+++ '):
            header = text[4:]
            if header.startswith('"'):
                encoded = re.match(r'"((?:\\.|[^"\\])*)"', header)[1].encode()
                header = codecs.escape_decode(encoded)[0].decode()
            else:
                header = header.split('\t', 1)[0]
            path = header.removeprefix('b/')
            if path != '/dev/null':
                changes.setdefault(path, set())
                deletions.setdefault(path, set())
    for path in changes:
        for position in deletions[path]:
            changes[path].add(max(1, position - 1))
    return changes


def edited_version_lines(patch):
    """Actual removed/added lines, without assigning deletions to a successor."""
    before, after = {}, {}
    old_path = new_path = None
    old_line = new_line = old_left = new_left = 0
    in_hunk = False

    def path(value, prefix):
        if value.startswith('"'):
            encoded = re.match(r'"((?:\\.|[^"\\])*)"', value)[1].encode()
            value = codecs.escape_decode(encoded)[0].decode()
        else:
            value = value.split('\t', 1)[0]
        return None if value == '/dev/null' else value.removeprefix(prefix)

    for text in patch.splitlines():
        if text.startswith('diff --git '):
            in_hunk = False
            old_path = new_path = None
        elif not in_hunk and text.startswith('--- '):
            old_path = path(text[4:], 'a/')
        elif not in_hunk and text.startswith('+++ '):
            new_path = path(text[4:], 'b/')
        elif text.startswith('@@ '):
            match = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', text)
            old_line, new_line = int(match[1]), int(match[3])
            old_left = int(match[2]) if match[2] is not None else 1
            new_left = int(match[4]) if match[4] is not None else 1
            in_hunk = bool(old_left or new_left)
        elif in_hunk:
            if text.startswith('-'):
                if old_path is not None:
                    before.setdefault(old_path, set()).add(old_line)
                old_line += 1
                old_left -= 1
            elif text.startswith('+'):
                if new_path is not None:
                    after.setdefault(new_path, set()).add(new_line)
                new_line += 1
                new_left -= 1
            elif text.startswith(' '):
                old_line += 1
                new_line += 1
                old_left -= 1
                new_left -= 1
            if old_left == new_left == 0:
                in_hunk = False
    return before, after


def test_path(path):
    parts = PurePosixPath(path).parts
    filename = PurePosixPath(path).name
    return (PurePosixPath(path).stem in {'tests', 'specs'}
            or any(re.search(r'^(?:tests?|specs?|__tests__)$', part, re.I) for part in parts)
            or bool(re.search(r'(?:^test_|_test\.|[.]test[.]|[.]spec[.])', filename)))


def focused_names(issue, changes, final_sources, all_sources, *, family=False):
    """Use issue code, changed declarations and operations, rather than body locals."""
    names = set(IDENTIFIER.findall('\n'.join(re.findall(r'`+([^`]+)`+', issue))))
    owners = set()
    for path, raw, parsed in final_sources:
        lines = changes[path]
        declarations = parsed['declarations']
        for line in lines:
            enclosing = [d for d in declarations if d['first_line'] <= line <= d['last_line']]
            if enclosing and not test_path(path):
                nearest = min(enclosing, key=lambda d: d['end'] - d['start'])
                names.add(nearest['name'])
                if nearest['owner']:
                    owners.add(nearest['owner'])
                    names.add(nearest['owner'])
        starts = [0] + [match.end() for match in re.finditer(b'\n', raw)]
        for unit in parsed['units']:
            for kind in ('calls', 'members', 'keys'):
                for name, spans in unit[kind].items():
                    if any(bisect_right(starts, start) in lines for start, _ in spans):
                        names.add(name)
    if family:
        for source in all_sources:
            for declaration in source['parsed']['declarations']:
                if declaration['owner'] in owners:
                    names.add(declaration['name'])
    return sorted(names)


def target_names(issue, patch, changed_sources):
    """Issue code spans + changed identifiers + enclosing changed declarations."""
    code = re.findall(r'`+([^`]+)`+', issue)
    names = set(IDENTIFIER.findall('\n'.join(code)))
    changes = changed_lines(patch)
    for path, raw, parsed in changed_sources:
        lines = changes[path]
        for declaration in parsed['declarations']:
            if any(declaration['first_line'] <= line <= declaration['last_line'] for line in lines):
                names.add(declaration['name'])
        todo = [_parser(PurePosixPath(path).suffix).parse(raw).root_node]
        while todo:
            node = todo.pop()
            if node.start_point.row + 1 in lines and node.type in {
                'identifier', 'field_identifier', 'property_identifier',
                'shorthand_property_identifier', 'type_identifier'}:
                names.add(_text(raw, node))
            todo.extend(node.named_children)
    # A keyword in one language may be a valid API name or test input in
    # another (e.g. Python type/range). Name retrieval does not discard it.
    return sorted(names)


def rank_units(sources, names, *, mode):
    """Prioritize matching units and retain every matching expression span.

    These are positive hints for slicing, not the complete evidence workset.
    B's unmatched records and parse failures must also reach later analysis.
    Equal unit text in distinct source contexts is not merged.
    """
    targets, rows = set(names), []
    for source in sources:
        for unit in source['parsed']['units']:
            kinds = ('calls',) if mode == 'calls' else ('calls', 'uses', 'literals')
            matched = {kind: sorted(targets & unit[kind].keys()) for kind in kinds}
            if not any(matched.values()):
                continue
            anchors = sorted({tuple(span) for kind in kinds for word in matched[kind]
                              for span in unit[kind][word]})
            rows.append({'source': source['id'], 'path': source['path'],
                         'start': unit['start'], 'end': unit['end'],
                         'first_line': unit['first_line'], 'last_line': unit['last_line'],
                         'name': unit['name'], 'anchors': [list(span) for span in anchors],
                         'matched': matched,
                         'score': sum(len(words) for words in matched.values())})
    rows.sort(key=lambda row: (-row['score'], row['source'], row['start']))
    return rows
