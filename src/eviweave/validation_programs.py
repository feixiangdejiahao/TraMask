"""Recover validation programs in their original source coordinate system.

An archived slice inventory is an output of a previous search, not the source
universe.  A recorded validation carrier can be recovered directly from its
named historical source even when that source never entered the old inventory.
"""
from collections import defaultdict
from bisect import bisect_left
import ast
import hashlib
from pathlib import PurePosixPath
import posixpath
import re

from .anchors import (_parser, _call_name, DECLARATIONS, JSX_ELEMENTS, STRINGS, source_parse_errors,
                      js_test_registration, _js_registration_call, JS_TEST_HOOKS,
                      JS_REGISTRATION_TOKEN)
from .directed_index import _aliases, _canonical
from .program_bindings import GoBindings, JavaScriptBindings
from .test_units import SourceTree, discover, _inside_registration_factory
from .validation_materials import _editor_only


def _merge_ranges(ranges):
    result = []
    for start, end in sorted(ranges):
        if result and start <= result[-1][1]:
            result[-1][1] = max(end, result[-1][1])
        else:
            result.append([start, end])
    return result


def _go_build_headers(raw, root):
    header_end = root.end_byte
    for node in root.named_children:
        if node.type != 'comment':
            header_end = node.start_byte
            break
    legacy_end = header_end
    for node in root.named_children:
        if node.start_byte >= header_end:
            break
        if node.type == 'comment' and raw[node.start_byte:node.start_byte + 2] == b'/*':
            legacy_end = node.start_byte
            break
    ranges = []
    for node in root.named_children:
        if node.start_byte >= header_end:
            break
        if node.type != 'comment':
            continue
        line_start = raw.rfind(b'\n', 0, node.start_byte) + 1
        prefix = raw[line_start:node.start_byte]
        if line_start == 0:
            prefix = prefix.removeprefix(b'\xef\xbb\xbf')
        if prefix.strip():
            continue
        text = raw[node.start_byte:node.end_byte]
        modern = re.match(rb'//go:build(?:[ \t\r]|$)', text)
        legacy = re.match(rb'//[ \t]*\+build(?:[ \t\r]|$)', text)
        if not modern and not legacy:
            continue
        end = header_end if modern else legacy_end
        blank = re.search(rb'\r?\n[ \t]*\r?\n', raw[node.end_byte:end])
        # Go ignores a legacy directive without a separating blank line before
        # the first non-line-comment. Dropping that comment must not activate it.
        if legacy and blank is None:
            continue
        ranges.append((node.start_byte, node.end_byte))
        if blank is not None:
            ranges.append((node.end_byte + blank.start(), node.end_byte + blank.end()))
    return ranges


def _js_expression_scaffold(raw, statement, selected, registrations):
    """Project a bounded expression statement using only its original tokens.

    Selected calls are opaque: their bodies/frames are retained by the source
    closure. A sequence item may be removed only when its value is discarded.
    This preserves one shared evaluation of a short-circuit guard.
    """
    expression = next(child for child in statement.named_children if child.type != 'comment')
    selected = {tuple(span) for span in selected
                if expression.start_byte <= span[0] < span[1] <= expression.end_byte}
    registrations = set(map(tuple, registrations))
    failure = []

    def emit(node, value_needed):
        span = node.start_byte, node.end_byte
        if span in selected:
            return [], True
        if span in registrations:
            if any(node.start_byte <= a < b <= node.end_byte for a, b in selected):
                failure.append('registration_contains_selected_expression')
            elif value_needed:
                failure.append('registration_operand_value_required')
            return [], False
        children = [child for child in node.named_children if child.type != 'comment']
        if node.type == 'parenthesized_expression':
            child = children[0]
            ranges, kept = emit(child, value_needed)
            return ([(node.start_byte, child.start_byte), *ranges,
                     (child.end_byte, node.end_byte)] if kept else []), kept
        if node.type == 'sequence_expression':
            items = [(child, *emit(child, value_needed and i == len(children) - 1))
                     for i, child in enumerate(children)]
            kept = [(child, ranges) for child, ranges, keep in items if keep]
            ranges = []
            for i, (child, parts) in enumerate(kept):
                if i:
                    previous = kept[i - 1][0]
                    comma = next(token for token in node.children if token.type == ','
                                 and previous.end_byte <= token.start_byte < child.start_byte)
                    ranges.append((comma.start_byte, comma.end_byte))
                ranges.extend(parts)
            return ranges, bool(kept)
        if node.type == 'binary_expression':
            operator = node.child_by_field_name('operator')
            if raw[operator.start_byte:operator.end_byte] in {b'&&', b'||', b'??'}:
                left, right = node.child_by_field_name('left'), node.child_by_field_name('right')
                before, left_kept = emit(left, True)
                after, right_kept = emit(right, value_needed)
                if not right_kept:
                    return before, left_kept
                return [*before, (left.end_byte, right.start_byte), *after], left_kept
        if node.type == 'ternary_expression':
            condition = node.child_by_field_name('condition')
            consequence = node.child_by_field_name('consequence')
            alternative = node.child_by_field_name('alternative')
            head, _ = emit(condition, True)
            yes, yes_kept = emit(consequence, value_needed)
            no, no_kept = emit(alternative, value_needed)
            if not yes_kept or not no_kept:
                failure.append('conditional_operand_not_projected')
            return [*head, (condition.end_byte, consequence.start_byte), *yes,
                    (consequence.end_byte, alternative.start_byte), *no], True
        if any(node.start_byte <= start < end <= node.end_byte and (start, end) not in selected
               for start, end in registrations):
            failure.append('registration_inside_value_expression_not_projected')
            return [], False
        # Other expression syntax is preserved verbatim around opaque calls.
        gaps, position = [], node.start_byte
        for start, end in _merge_ranges([span for span in selected
                                        if node.start_byte <= span[0] < span[1] <= node.end_byte]):
            gaps.append((position, start))
            position = end
        gaps.append((position, node.end_byte))
        return gaps, True

    ranges, _ = emit(expression, False)
    if failure:
        return [], list(dict.fromkeys(failure))
    return [*ranges, (expression.end_byte, statement.end_byte)], []


def _js_source_scaffold(raw, subject, registrations, expression_projection=None):
    """Original scope/control tokens needed by one retained AST region.

    Lexical blocks survive even when a control expression cannot be projected.
    The branch path also establishes when two selected regions cannot execute
    in the same branch; it never infers arbitrary statement side effects.
    """
    ranges, lexical, unsupported = [], [], []
    branches, child, context = {}, subject, subject
    expression_span = None
    if expression_projection is not None:
        expression_span, expression_ranges = expression_projection
        ranges.extend(expression_ranges)

    def empty_block(block):
        return [(block.start_byte, block.start_byte + 1),
                (block.end_byte - 1, block.end_byte)]

    while child.parent is not None and child.parent.type not in JavaScriptBindings.FUNCTIONS:
        parent = child.parent
        if (expression_span is not None
                and expression_span[0] <= parent.start_byte < parent.end_byte <= expression_span[1]):
            child = parent
            continue
        if parent.type == 'statement_block':
            lexical.extend(empty_block(parent))
        elif parent.type == 'if_statement':
            condition = parent.child_by_field_name('condition')
            if condition.start_byte <= subject.start_byte < subject.end_byte <= condition.end_byte:
                # Evaluating the registration is part of the condition,
                # before either branch. Its own short-circuit parents
                # above already describe any condition on that call.
                child = parent
                continue
            context = parent
            consequence = parent.child_by_field_name('consequence')
            ranges.append((parent.start_byte, consequence.start_byte))
            branch = consequence
            if not consequence.start_byte <= subject.start_byte < subject.end_byte <= consequence.end_byte:
                alternative = parent.child_by_field_name('alternative')
                branch = alternative.named_children[0]
                if consequence.type == 'statement_block':
                    ranges.extend(empty_block(consequence))
                elif raw[consequence.end_byte - 1:consequence.end_byte] == b';':
                    ranges.append((consequence.end_byte - 1, consequence.end_byte))
                else:
                    unsupported.append('else_consequence_has_no_source_empty_statement')
                ranges.append((alternative.start_byte, branch.start_byte))
            branches[parent.start_byte, parent.end_byte] = (branch.start_byte, branch.end_byte)
            if branch.type == 'statement_block':
                ranges.extend(empty_block(branch))
        elif parent.type in {'while_statement', 'for_statement', 'for_in_statement'}:
            context = parent
            body = parent.child_by_field_name('body')
            ranges.append((parent.start_byte, body.start_byte))
            if body.type == 'statement_block':
                ranges.extend(empty_block(body))
        elif parent.type == 'binary_expression':
            right = parent.child_by_field_name('right')
            operator = parent.child_by_field_name('operator')
            if (raw[operator.start_byte:operator.end_byte] in {b'&&', b'||', b'??'}
                    and right.start_byte <= subject.start_byte < subject.end_byte <= right.end_byte):
                context = parent
                if any(parent.start_byte <= start < end <= parent.end_byte
                       and not subject.start_byte <= start < end <= subject.end_byte
                       for start, end in registrations):
                    unsupported.append('short_circuit_expression_contains_other_registration')
                else:
                    ranges.extend([(parent.start_byte, subject.start_byte),
                                   (subject.end_byte, parent.end_byte)])
        elif parent.type == 'ternary_expression':
            condition = parent.child_by_field_name('condition')
            if not condition.start_byte <= subject.start_byte < subject.end_byte <= condition.end_byte:
                context = parent
                if any(parent.start_byte <= start < end <= parent.end_byte
                       and not subject.start_byte <= start < end <= subject.end_byte
                       for start, end in registrations):
                    unsupported.append('conditional_expression_contains_other_registration')
                else:
                    ranges.extend([(parent.start_byte, subject.start_byte),
                                   (subject.end_byte, parent.end_byte)])
        elif parent.type in {'switch_statement', 'try_statement', 'do_statement', 'with_statement'}:
            context = parent
            unsupported.append('source_control_context_not_projected:' + parent.type)
        child = parent
    if unsupported:
        return lexical, ((subject.start_byte, subject.end_byte),
                         (context.start_byte, context.end_byte), unsupported), branches
    return [*lexical, *ranges], None, branches


def _js_import_bindings(raw, root, *, values_only=False):
    """Resolve local ESM names to their original statement, module and export."""
    for statement in root.named_children:
        if statement.type != 'import_statement':
            continue
        if values_only and any(c.type == 'type' for c in statement.children):
            continue
        source = statement.child_by_field_name('source')
        clause = next((c for c in statement.named_children if c.type == 'import_clause'), None)
        if source is None or clause is None:
            continue
        module = raw[source.start_byte + 1:source.end_byte - 1].decode()
        for child in clause.named_children:
            if child.type == 'identifier':
                yield statement, raw[child.start_byte:child.end_byte].decode(), module, 'default'
            elif child.type == 'namespace_import':
                name = next(c for c in child.named_children if c.type == 'identifier')
                yield statement, raw[name.start_byte:name.end_byte].decode(), module, '*'
            elif child.type == 'named_imports':
                for specifier in child.named_children:
                    if specifier.type != 'import_specifier':
                        continue
                    if values_only and any(c.type == 'type' for c in specifier.children):
                        continue
                    name = specifier.child_by_field_name('name')
                    alias = specifier.child_by_field_name('alias') or name
                    yield (statement, raw[alias.start_byte:alias.end_byte].decode(),
                           module, raw[name.start_byte:name.end_byte].decode())


def _jsx_providers(raw, root):
    """Yield original file directives and the value import used by classic JSX."""
    factory = 'React'
    for node in root.named_children:
        if node.type != 'comment':
            break
        comment = raw[node.start_byte:node.end_byte]
        if re.search(rb'@jsx(?:Runtime\s+automatic\b|ImportSource\s+)', comment):
            factory = None
            yield node, None
        elif match := re.search(rb'@jsx\s+([\w$]+)', comment):
            factory = match[1].decode()
            yield node, None
        elif re.search(rb'@jsxRuntime\s+classic\b', comment):
            yield node, None
    if factory is None:
        return
    for node, local, _, _ in _js_import_bindings(raw, root, values_only=True):
        if local == factory:
            yield node, factory
            return


def _source_index(path, raw, root=None, *, source_tree=None):
    """Index lexical providers once for all tests in one source version.

    Providers are concrete declarations, never a parent describe statement.
    Scope containment is a syntactic candidate relation, not a proof of dynamic
    dispatch or object identity.  The original source is retained separately.
    """
    if source_tree is None:
        if root is None:
            root = _parser(PurePosixPath(path).suffix).parse(raw).root_node
        source_tree = SourceTree(raw, root)
    root = source_tree.root
    nodes = []
    todo = [root]
    identifier_types = {'identifier', 'type_identifier', 'field_identifier',
                        'property_identifier', 'shorthand_property_identifier'}
    javascript = path.endswith(('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts'))
    while todo:
        node = todo.pop()
        nodes.append(node)
        todo.extend(reversed([child for child in node.named_children
                              if node.type not in STRINGS
                              or child.type in {'interpolation', 'template_substitution'}]))

    def scopes(node, *, function_scoped=False):
        result = []
        in_python_function = False
        member = (path.endswith('.py') and node.parent is not None
                  and node.parent.type == 'attribute'
                  and node.parent.child_by_field_name('attribute') == node
                  and raw[node.parent.child_by_field_name('object').start_byte:
                          node.parent.child_by_field_name('object').end_byte] in {b'self', b'cls'})
        parent = node.parent
        while parent is not None:
            if parent.type in {'module', 'source_file', 'program', 'class_body', 'declaration_list'}:
                result.append((parent.start_byte, parent.end_byte))
            if parent.type in {'block', 'statement_block'}:
                container = parent.parent.type
                if path.endswith('.py'):
                    if container == 'function_definition':
                        if not member:
                            result.append((parent.start_byte, parent.end_byte))
                        in_python_function = True
                    elif container == 'class_definition' and (not in_python_function or member):
                        result.append((parent.start_byte, parent.end_byte))
                        member = False
                elif not function_scoped or container in {
                        'function_declaration', 'function_expression', 'arrow_function',
                        'generator_function_declaration', 'generator_function', 'method_definition'}:
                    result.append((parent.start_byte, parent.end_byte))
            parent = parent.parent
        return result

    def bindings(node):
        if node is None:
            return []
        if node.type in identifier_types or node.type == 'shorthand_property_identifier_pattern':
            return [raw[node.start_byte:node.end_byte].decode()]
        if node.type in {'attribute', 'member_expression', 'selector_expression', 'field_expression'}:
            return []
        if javascript and node.type == 'computed_property_name':
            return []
        return [name for child in node.named_children for name in bindings(child)]

    providers, hooks, headers, contexts, setups = defaultdict(list), [], [], [], []
    if path.endswith('.go'):
        headers.extend(_go_build_headers(raw, root))
    seen = set()
    if javascript:
        from .js_public_identity import _imports, _reference
        imports = _imports(raw, root)
        js_bindings = source_tree.javascript_bindings
        registration_contexts, ambiguous_calls = source_tree.registrations
        registrations = sorted((node.start_byte, node.end_byte) for node in nodes
                               if js_test_registration(raw, node) or node.id in ambiguous_calls)
        registration_offsets = [start for start, _ in registrations]

        def contains_registration(node):
            return any(end <= node.end_byte for _, end in registrations[
                bisect_left(registration_offsets, node.start_byte):
                bisect_left(registration_offsets, node.end_byte)])

        def setup_statement(call):
            statement = call
            while statement.parent is not None:
                parent = statement.parent
                if parent.type in JavaScriptBindings.FUNCTIONS:
                    return None
                if parent.type == 'program':
                    break
                if parent.type == 'statement_block' and parent.parent.type in JavaScriptBindings.FUNCTIONS:
                    callback = parent.parent
                    arguments = callback.parent
                    registration = arguments.parent if arguments.type == 'arguments' else None
                    if registration is None or registration.id not in registration_contexts:
                        return None
                    break
                statement = parent
            if contains_registration(statement):
                return None
            return statement

    fixtures, fixture_functions, injections = defaultdict(list), set(), defaultdict(list)
    if path.endswith('.py'):
        aliases = _aliases([raw[node.start_byte:node.end_byte].decode() for node in nodes
                            if node.type in {'import_statement', 'import_from_statement'}])
        for node in nodes:
            if node.type != 'function_definition' or node.parent.type != 'decorated_definition':
                continue
            declared = node.child_by_field_name('name')
            for decorator in node.parent.named_children:
                if decorator.type != 'decorator':
                    continue
                expression = decorator.named_children[0]
                function = expression.child_by_field_name('function') if expression.type == 'call' else expression
                if _canonical(raw[function.start_byte:function.end_byte].decode(), aliases) != 'pytest.fixture':
                    continue
                name = raw[declared.start_byte:declared.end_byte].decode()
                autouse = False
                arguments = expression.child_by_field_name('arguments')
                for argument in arguments.named_children if arguments is not None else []:
                    if argument.type != 'keyword_argument':
                        continue
                    key, value = argument.child_by_field_name('name'), argument.child_by_field_name('value')
                    keyword = raw[key.start_byte:key.end_byte]
                    if keyword == b'name':
                        name = ast.literal_eval(raw[value.start_byte:value.end_byte].decode()) if value.type == 'string' else None
                    elif keyword == b'autouse':
                        autouse = value.type == 'true'
                owner = scopes(node.parent)[0]
                fixtures[name].append((node, declared, owner))
                fixture_functions.add(node.id)
                if autouse:
                    hooks.append(((node.parent.start_byte, node.parent.end_byte), owner))
    parameters, parameter_identifiers = [], set()
    for node in nodes:
        if not path.endswith('.py') and node.type in {
                'function_declaration', 'method_declaration', 'func_literal',
                'function_expression', 'arrow_function', 'method_definition'}:
            body = node.child_by_field_name('body')
            if body is None:
                continue
            for field in ('parameters', 'parameter', 'receiver', 'result'):
                parameter_list = node.child_by_field_name(field)
                if parameter_list is None:
                    continue
                entries = ([parameter_list] if parameter_list.type == 'identifier'
                           else parameter_list.named_children)
                for parameter in entries:
                    declared = (parameter.children_by_field_name('name') if path.endswith('.go')
                                else [parameter.child_by_field_name('pattern') or parameter])
                    for binding in declared:
                        parameters.extend((name, (body.start_byte, body.end_byte),
                                           (binding.start_byte, binding.end_byte))
                                          for name in bindings(binding))
                        patterns = [binding]
                        while patterns:
                            pattern = patterns.pop()
                            if pattern.type in identifier_types:
                                parameter_identifiers.add((pattern.start_byte, pattern.end_byte))
                            patterns.extend(pattern.named_children)
        if path.endswith('.py') and node.type == 'function_definition':
            body = node.child_by_field_name('body')
            for parameter in node.child_by_field_name('parameters').named_children:
                binding = parameter.child_by_field_name('name')
                if parameter.type == 'typed_parameter':
                    binding = parameter.named_children[0]
                binding = binding or parameter
                parameters.extend((name, (body.start_byte, body.end_byte),
                                   (binding.start_byte, binding.end_byte))
                                  for name in bindings(binding))
                if (node.id in fixture_functions
                        or raw[node.child_by_field_name('name').start_byte:
                               node.child_by_field_name('name').end_byte].startswith(b'test')):
                    for name in bindings(binding):
                        visible = [(fixture, declared, owner) for fixture, declared, owner in fixtures[name]
                                   if fixture != node and owner in scopes(node)]
                        if visible:
                            nearest = min(owner[1] - owner[0] for _, _, owner in visible)
                            provider = node.parent if node.parent.type == 'decorated_definition' else node
                            for fixture, declared, owner in visible:
                                if owner[1] - owner[0] == nearest:
                                    injections[provider.start_byte, provider.end_byte].append((
                                        raw[declared.start_byte:declared.end_byte].decode(),
                                        declared.start_byte, scopes(declared)))
                patterns = [binding]
                while patterns:
                    pattern = patterns.pop()
                    if pattern.type in identifier_types:
                        parameter_identifiers.add((pattern.start_byte, pattern.end_byte))
                    patterns.extend(pattern.named_children)
    names = [(raw[node.start_byte:node.end_byte].decode(), node.start_byte, node.end_byte,
              scopes(node)) for node in nodes if node.type in identifier_types
             and (node.start_byte, node.end_byte) not in parameter_identifiers
             # Class field/method names do not reference a same-spelling
             # provider. Keep existing object/member retrieval outside this
             # class-definition boundary.
             and not (javascript and node.type == 'property_identifier'
                      and node.parent.type in {'public_field_definition', 'method_definition'}
                      and node.parent.parent.type == 'class_body'
                      and node.parent.child_by_field_name('name') == node)
             and not (path.endswith('.go') and node.type == 'field_identifier')]
    if path.endswith(('.jsx', '.tsx')):
        # JSX has no explicit reference to its compiler-selected factory.
        # Index an implicit use at the element, never a file-wide header.
        for provider, factory in _jsx_providers(raw, root):
            key = ('jsx', factory)
            owner = (root.start_byte, root.end_byte)
            providers[key].append(((provider.start_byte, provider.end_byte), owner, []))
            names.extend((key, node.start_byte, node.end_byte, [owner])
                         for node in nodes if node.type in JSX_ELEMENTS
                         and (factory is None or not js_bindings.bound(factory, node)))
    receiver_methods = {}
    if path.endswith('.go'):
        go_bindings = GoBindings(raw, root)
        local_types = {go_bindings.key(raw[name.start_byte:name.end_byte].decode(), name,
                                      declaration=True): node
                       for node in nodes if node.type in {'type_spec', 'type_alias'}
                       for name in [node.child_by_field_name('name')]}

        def nominal_type(node):
            while node is not None and node.type in {
                    'pointer_type', 'generic_type', 'parenthesized_expression', 'index_expression'}:
                node = (node.child_by_field_name('type') or node.child_by_field_name('operand')
                        or node.named_children[0])
            if node is not None and node.type == 'unary_expression' and raw[node.start_byte:node.start_byte + 1] == b'*':
                node = node.child_by_field_name('operand')
            if node is None or node.type not in {'type_identifier', 'identifier'}:
                return None
            key = go_bindings.key(raw[node.start_byte:node.end_byte].decode(), node)
            return key if key in local_types else None

        def method_key(node):
            key, seen = nominal_type(node), set()
            while key is not None and local_types[key].type == 'type_alias':
                if key in seen:
                    return None
                seen.add(key)
                key = nominal_type(local_types[key].child_by_field_name('type'))
            return None if key is None else ('go_receiver_methods', *key)

        for node in nodes:
            if node.type == 'method_declaration':
                receiver = node.child_by_field_name('receiver').named_children[0]
                receiver_methods[node.id] = method_key(receiver.child_by_field_name('type'))
            used_type = None
            if node.type in {'composite_literal', 'var_spec', 'parameter_declaration'}:
                used_type = node.child_by_field_name('type')
            elif node.type == 'field_declaration' and not node.children_by_field_name('name'):
                # Embedding promotes the embedded type's methods. This edge
                # is followed only when its containing type declaration is
                # reached, and the lexical type key keeps unrelated receivers
                # out of the recovered method set.
                used_type = node.child_by_field_name('type')
            elif node.type == 'selector_expression':
                # T.Method and (*T).Method pass a method as a value without
                # constructing T at this source site.
                used_type = node.child_by_field_name('operand')
            elif node.type == 'call_expression':
                function = node.child_by_field_name('function')
                arguments = node.child_by_field_name('arguments')
                if function.type == 'identifier' and raw[function.start_byte:function.end_byte] in {b'new', b'make'}:
                    used_type = next((child for child in arguments.named_children if child.type != 'comment'), None)
                else:
                    used_type = function
            key = method_key(used_type)
            if key is not None:
                # A local type used to construct or pass a value carries its
                # same-source method set, including implicit interface calls.
                # The qualified binding keeps shadowed types and equal method
                # names on other receivers out of this dependency edge.
                names.append((key, used_type.start_byte, used_type.end_byte, scopes(used_type)))
    names.sort(key=lambda row: row[1])
    offsets = [row[1] for row in names]
    for name, owner, span in parameters:
        providers[name].append((span, owner, []))

    def add(provider, defined):
        span = (provider.start_byte, provider.end_byte)
        owner = scopes(provider, function_scoped=provider.type == 'variable_declaration')[0]
        used = [(name, a, lookup) for name, a, b, lookup in names[bisect_left(offsets, span[0]):bisect_left(offsets, span[1])]
                if b <= span[1]]
        used.extend(injections[span])
        for name in defined:
            key = (name, *span, *owner)
            if key not in seen:
                seen.add(key)
                providers[name].append((span, owner, used))

    for node in nodes:
        if path.endswith('.go') and node.type == 'method_declaration':
            key = receiver_methods[node.id]
            if key is not None:
                add(node, [key])
        elif node.type in DECLARATIONS or (path.endswith('.go') and node.type == 'type_alias'):
            # Go specs bind names, but only their original type declaration is
            # a complete source unit (including grouped type (...) syntax).
            provider = node.parent if node.parent.type in {
                'decorated_definition', 'type_declaration'} else node
            add(provider, bindings(node.child_by_field_name('name')))
            if path.endswith('.py') and node.type == 'function_definition':
                name = raw[node.child_by_field_name('name').start_byte:
                           node.child_by_field_name('name').end_byte].decode()
                owner = scopes(provider)[0]
                class_hook = (provider.parent.type == 'block'
                              and provider.parent.parent.type == 'class_definition'
                              and name in {'setUp', 'tearDown', 'setUpClass', 'tearDownClass',
                                           'setup_method', 'teardown_method', 'setup_class', 'teardown_class'})
                module_hook = (provider.parent.type == 'module'
                               and name in {'setup_function', 'teardown_function', 'setup_module', 'teardown_module'})
                if class_hook or module_hook:
                    hooks.append(((provider.start_byte, provider.end_byte), owner))
        elif node.type in {'variable_declarator', 'assignment', 'annotated_assignment',
                           'let_declaration', 'const_item', 'static_item', 'var_spec', 'const_spec',
                           'short_var_declaration'}:
            binding = (node.child_by_field_name('name') or node.child_by_field_name('left')
                       or node.child_by_field_name('pattern'))
            provider = node.parent if node.parent.type in {
                'lexical_declaration', 'variable_declaration', 'expression_statement',
                'var_declaration', 'const_declaration'} else node
            defined = node.children_by_field_name('name')
            add(provider, [name for child in defined for name in bindings(child)]
                if defined else bindings(binding))
        elif node.type in {'import_statement', 'import_from_statement', 'import_declaration', 'use_declaration'}:
            add(node, bindings(node))
        elif node.type in {'call', 'call_expression'} and _call_name(raw, node) in JS_TEST_HOOKS:
            owner = scopes(node, function_scoped=javascript)[0]
            provider = node.parent if node.parent.type == 'expression_statement' else node
            hooks.append(((provider.start_byte, provider.end_byte), owner))
        if javascript and node.type == 'call_expression':
            if node.id in registration_contexts:
                frame = registration_contexts[node.id]
                for callback in frame['callbacks']:
                    body = callback.child_by_field_name('body')
                    block = body.type == 'statement_block'
                    owner = (body.start_byte, body.end_byte)
                    # Preserve the original table, parameter binder and
                    # registration frame, without sibling test bodies.
                    hooks.extend([((node.start_byte, body.start_byte + block), owner),
                                  ((body.end_byte - block, node.end_byte), owner)])
                    contexts.append((owner, (node.start_byte, node.end_byte)))
                    # Keep direct source setup on this callback's lexical
                    # namespace. No framework operation spelling is needed.
                    blocks = [body] if block else []
                    while blocks:
                        scope = blocks.pop()
                        pending = list(scope.named_children)
                        while pending:
                            child = pending.pop()
                            if child.type in JavaScriptBindings.FUNCTIONS:
                                continue
                            if child.type == 'statement_block':
                                blocks.append(child)
                            else:
                                pending.extend(child.named_children)
                        for statement in scope.named_children:
                            mixed = contains_registration(statement)
                            pending, same_namespace = [statement], False
                            while pending:
                                setup = pending.pop()
                                if setup.type in JavaScriptBindings.FUNCTIONS:
                                    continue
                                if mixed and setup.type == 'statement_block':
                                    continue  # Its own statements are visited as a separate scope.
                                parts = _js_registration_call(raw, setup)
                                if parts is not None and parts[0].type == 'identifier':
                                    head = parts[0]
                                    matching = js_bindings.key(
                                        raw[head.start_byte:head.end_byte].decode(), head
                                    ) in frame['setup_namespaces']
                                    if matching and mixed and not contains_registration(setup):
                                        setups.append(((setup.start_byte, setup.end_byte), owner,
                                                       (scope.start_byte, scope.end_byte)))
                                        continue
                                    same_namespace |= matching
                                pending.extend(setup.named_children)
                            if same_namespace and not mixed:
                                setups.append(((statement.start_byte, statement.end_byte), owner,
                                               (scope.start_byte, scope.end_byte)))
            head, members = _reference(raw, node.child_by_field_name('function'))
            if head is not None and head.type == 'identifier' and not js_bindings.bound(
                    raw[head.start_byte:head.end_byte].decode(), head):
                name = raw[head.start_byte:head.end_byte].decode()
                module, prefix = imports.get(name, (None, ()))
                operation = (list(prefix) + members if module in {'vitest', '@jest/globals'}
                             else ['jest', *members] if module is None and name == 'jest' else [])
                if len(operation) == 2 and operation[0] in {'vi', 'jest'} and operation[1] in {
                        'mock', 'unmock', 'doMock', 'doUnmock', 'resetModules',
                        'enableAutomock', 'disableAutomock'}:
                    provider = setup_statement(node)
                    if provider is not None:
                        hooks.append(((provider.start_byte, provider.end_byte), scopes(provider)[0]))
        if path.endswith('.go') and node.type in {'package_clause', 'import_declaration'}:
            headers.append((node.start_byte, node.end_byte))
    return names, offsets, providers, hooks, headers, contexts, setups


def _closure(index, start, end, extra_ranges=(), scaffold=None):
    names, offsets, providers, hooks, headers, _, _ = index
    ranges, retained, expanded = [], set(), set()
    regions = [(start, end), *headers, *extra_ranges,
               *(span for span, owner in hooks if owner[0] <= start < end <= owner[1])]
    pending = []
    while regions or pending:
        while regions:
            span = tuple(regions.pop())
            if span in retained:
                continue
            retained.add(span)
            ranges.append(span)
            x, y = span
            pending.extend((name, a, lookup) for name, a, b, lookup
                           in names[bisect_left(offsets, x):bisect_left(offsets, y)] if b <= y)
            if scaffold is not None:
                regions.extend(scaffold(span))
        if not pending:
            break
        name, position, lookup = pending.pop()
        if (name, position) in expanded:
            continue
        expanded.add((name, position))
        visible = [provider for provider in providers[name] if provider[1] in lookup]
        if not visible:
            continue
        nearest = min(owner[1] - owner[0] for _, owner, _ in visible)
        for span, owner, used in visible:
            if owner[1] - owner[0] == nearest:
                regions.append(span)
                pending.extend(used)
    return _merge_ranges(ranges)


class _SourcePool:
    """Resolve concrete helper declarations inside one archived source pool.

    A source path with multiple different bodies has no implied historical
    selection. Such dependencies remain named alternatives, rather than being
    merged into a program. Imports and Go package membership are the only
    cross-file edges here; equal spelling elsewhere is not a binding.
    JS classes/interfaces are task implementation/type boundaries, rather than
    test helper declarations. Following every method and its imports would
    replace a named helper closure with an entire application dependency tree.
    """

    def __init__(self, sources, *, compiler_views=None):
        self.sources = sources
        self.compiler_views = compiler_views or {}
        self.paths = defaultdict(list)
        for sid, source in sources.items():
            self.paths[source['path']].append(sid)
        self.trees, self.indices, self.imports, self.name_nodes = {}, {}, {}, {}
        self.closures, self.top_level, self.resolutions = {}, {}, {}
        self.go_packages = {}
        self.go_bindings = {}
        self.source_digests, self.receipts, self.helper_edges = {}, {}, {}
        self.javascript_sites = {}
        self.syntax_errors = {}
        self.range_references = {}

    def tree(self, sid):
        if sid not in self.trees:
            source = self.sources[sid]
            root = _parser(PurePosixPath(source['path']).suffix).parse(source['raw']).root_node
            self.trees[sid] = SourceTree(source['raw'], root)
        return self.trees[sid]

    def root(self, sid):
        return self.tree(sid).root

    def parse_errors(self, sid):
        if sid not in self.syntax_errors:
            self.syntax_errors[sid] = source_parse_errors(self.root(sid))
        return self.syntax_errors[sid]

    def index(self, sid):
        if sid not in self.indices:
            source = self.sources[sid]
            self.indices[sid] = _source_index(source['path'], source['raw'], source_tree=self.tree(sid))
        return self.indices[sid]

    def registration_ranges(self, sid):
        if sid not in self.javascript_sites:
            raw, pending, spans, leaves = self.sources[sid]['raw'], [self.root(sid)], [], []
            contexts, _ = self.tree(sid).registrations
            while pending:
                node = pending.pop()
                pending.extend(node.named_children)
                registration = js_test_registration(raw, node)
                span = (node.start_byte, node.end_byte)
                if registration and not _inside_registration_factory(node, contexts):
                    spans.append(span)
                if (registration in {'it', 'test', 'specify'}
                        and not contexts.get(node.id, {}).get('container', False)):
                    leaves.append(span)
            self.javascript_sites[sid] = spans, set(leaves)
        return self.javascript_sites[sid][0]

    def registration_children(self, sid, start, end):
        self.registration_ranges(sid)
        leaves = self.javascript_sites[sid][1]
        root = self.node(sid, (start, end))
        children, pending = [], [root]
        while pending:
            node = pending.pop()
            span = (node.start_byte, node.end_byte)
            # A named authored child owns all nested registration stimuli.
            if span in leaves:
                if node != root:
                    children.append(self.source_reference(sid, span))
                continue
            if node != root and node.type in JavaScriptBindings.FUNCTIONS:
                arguments = node.parent
                call = arguments.parent if arguments.type == 'arguments' else None
                if (node.type not in {'arrow_function', 'function_expression'}
                        or call is None or call.type != 'call_expression'):
                    continue  # Uncalled source providers are not registered children.
            pending.extend(reversed(node.named_children))
        return children

    def closure(self, sid, start, end, registrations=None):
        """Close providers and their original JS scope/control in one fixed point."""
        index = self.index(sid)
        if not self.sources[sid]['path'].endswith(('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts')):
            return _closure(index, start, end), []
        raw = self.sources[sid]['raw']
        registrations = self.registration_ranges(sid) if registrations is None else registrations
        subjects = {(start, end), *(span for owner, span in index[5]
                                   if owner[0] <= start < end <= owner[1])}
        projections, issues, recorded, expressions = {}, [], set(), {}

        def project(span):
            span = tuple(span)
            if span not in projections:
                node = self.node(sid, span)
                expression = next(((region, ranges) for region, ranges in expressions.items()
                                   if node is not None
                                   and region[0] <= node.start_byte < node.end_byte <= region[1]), None)
                projections[span] = (None if node is None else
                                     _js_source_scaffold(raw, node, registrations, expression))
            return projections[span]

        def scaffold(span):
            projection = project(span)
            if projection is None:
                return []  # An original header/brace fragment is not a full AST node.
            ranges, boundary, _ = projection
            if boundary is not None and tuple(span) not in recorded:
                recorded.add(tuple(span))
                subject, context, details = boundary
                registration = tuple(span) in subjects and self.node(sid, span).type == 'call_expression'
                issues.append({
                    'reason': ('suite_registration_control_context_not_recovered' if registration
                               else 'javascript_source_context_not_recovered'),
                    'registration' if registration else 'subject': self.source_reference(sid, subject),
                    'context': self.source_reference(sid, context), 'details': details})
            return ranges

        selected = project((start, end))
        selected_branches = {} if selected is None else selected[2]
        eligible = []
        for span, owner, block in index[6]:
            if not owner[0] <= start < end <= owner[1]:
                continue
            if not (block[0] <= start < end <= block[1] or span[1] <= start):
                continue
            projection = project(span)
            if projection is not None and any(
                    key in selected_branches and selected_branches[key] != branch
                    for key, branch in projection[2].items()):
                continue
            eligible.append(span)
        active = {*subjects, *eligible, *(span for span, owner in index[3]
                                         if owner[0] <= start < end <= owner[1])}
        groups, rejected = {}, set()
        for span in eligible:
            node = self.node(sid, span)
            if node is None or node.type != 'call_expression':
                continue
            statement, enclosing = None, node
            while enclosing.parent is not None and enclosing.parent.type not in {
                    *JavaScriptBindings.FUNCTIONS, 'statement_block', 'program'}:
                enclosing = enclosing.parent
                if enclosing.type == 'expression_statement':
                    statement = enclosing
                    break
            if statement is None:
                rejected.add(span)
                issues.append({'reason': 'javascript_source_context_not_recovered',
                    'subject': self.source_reference(sid, span),
                    'context': self.source_reference(sid, (enclosing.start_byte, enclosing.end_byte)),
                    'details': ['setup_expression_context_not_projected']})
                continue
            if any(statement.start_byte <= a < b <= statement.end_byte for a, b in registrations):
                group = groups.setdefault((statement.start_byte, statement.end_byte), (statement, []))
                group[1].append(span)
        for region, (statement, spans) in groups.items():
            ranges, failure = _js_expression_scaffold(raw, statement, active, registrations)
            if failure:
                rejected.update(spans)
                for span in spans:
                    issues.append({'reason': 'javascript_source_context_not_recovered',
                        'subject': self.source_reference(sid, span),
                        'context': self.source_reference(sid, region), 'details': failure})
            else:
                expressions[region] = ranges
        projections.clear()
        extras = [region for span in subjects for region in scaffold(span)]
        extras.extend(span for span in eligible if span not in rejected)
        return _closure(index, start, end, extras, scaffold), issues

    def go_scope(self, sid):
        if sid not in self.go_bindings:
            self.go_bindings[sid] = GoBindings(self.sources[sid]['raw'], self.root(sid))
        return self.go_bindings[sid]

    def package(self, sid):
        clause = next((node for node in self.root(sid).named_children if node.type == 'package_clause'), None)
        if clause is None:
            return None
        name = clause.named_children[0]
        return self.sources[sid]['raw'][name.start_byte:name.end_byte]

    def source_digest(self, sid):
        if sid not in self.source_digests:
            self.source_digests[sid] = hashlib.sha256(self.sources[sid]['raw']).hexdigest()
        return self.source_digests[sid]

    def receipt(self, sid, span):
        key = sid, *span
        if key not in self.receipts:
            source = self.sources[sid]
            self.receipts[key] = {'source': sid, 'path': source['path'],
                'sha256': self.source_digest(sid), 'range': list(span),
                'text': source['raw'][span[0]:span[1]].decode()}
        return self.receipts[key]

    def source_reference(self, sid, span):
        return {'source': sid, 'path': self.sources[sid]['path'],
                'sha256': self.source_digest(sid), 'range': list(span)}

    def node(self, sid, span):
        # Only a small fraction of syntax nodes become name or declaration
        # receipts. Seek the innermost named node at the exact byte span.
        lo, hi = span
        key = sid, lo, hi
        if key not in self.name_nodes:
            node = self.root(sid).named_descendant_for_byte_range(lo, hi)
            exact = node is not None and (node.start_byte, node.end_byte) == (lo, hi)
            self.name_nodes[key] = node if exact else None
        return self.name_nodes[key]

    def call_binding(self, sid, reference, other, declaration):
        node = self.node(sid, reference)
        while node is not None and node.type in {'identifier', 'member_expression', 'generic_function',
                                                  'generic_type', 'parenthesized_expression'}:
            node = node.parent
        if node is None or node.type != 'call_expression':
            return {}
        function = node.child_by_field_name('function')
        if not function.start_byte <= reference[0] < reference[1] <= function.end_byte:
            return {}
        target = self.node(other, declaration)
        if target is not None and target.type == 'variable_declarator':
            target = target.child_by_field_name('value')
        elif target is not None and target.type in {'lexical_declaration', 'variable_declaration'}:
            target = next((child.child_by_field_name('value') for child in target.named_children
                           if child.type == 'variable_declarator' and child.child_by_field_name('value') is not None
                           and child.child_by_field_name('value').type in {'arrow_function', 'function_expression'}), None)
        if target is None or target.type not in {'function_declaration', 'arrow_function', 'function_expression'}:
            return {}
        parameters = target.child_by_field_name('parameters')
        formals = (list(parameters.named_children) if parameters is not None
                   else [target.child_by_field_name('parameter')])
        actuals = [child for child in node.child_by_field_name('arguments').named_children if child.type != 'comment']
        slots = []
        for formal in formals:
            if formal.type == 'comment':
                continue
            if self.sources[other]['path'].endswith('.go'):
                names = formal.children_by_field_name('name')
                slots.extend((name, formal, formal.type == 'variadic_parameter_declaration') for name in names)
            else:
                pattern = formal.child_by_field_name('pattern') or formal
                slots.append((pattern, formal, pattern.type == 'rest_pattern'))
        arguments, position = [], 0
        for name, formal, variadic in slots:
            values = actuals[position:] if variadic else actuals[position:position + 1]
            arguments.append({'formal': self.receipt(other, (name.start_byte, name.end_byte)),
                              'parameter': self.receipt(other, (formal.start_byte, formal.end_byte)),
                              'actuals': [self.receipt(sid, (value.start_byte, value.end_byte)) for value in values],
                              'kind': 'variadic' if variadic else 'positional'})
            position += len(values)
        return {'invocation': self.receipt(sid, (node.start_byte, node.end_byte)), 'arguments': arguments,
                'argument_basis': 'lexical_callee_and_source_argument_positions_not_execution'}

    def _imports(self, sid):
        if sid not in self.imports:
            self.imports[sid] = {
                local: (module, name) for _, local, module, name
                in _js_import_bindings(self.sources[sid]['raw'], self.root(sid))
            }
        return self.imports[sid]

    def _declarations(self, sid, name):
        if sid not in self.top_level:
            root, raw = self.root(sid), self.sources[sid]['raw']
            declarations = defaultdict(list)

            def names(node):
                if node is None:
                    return []
                if node.type in {'identifier', 'type_identifier', 'shorthand_property_identifier_pattern'}:
                    return [raw[node.start_byte:node.end_byte].decode()]
                if node.type in {'pair_pattern', 'assignment_pattern'}:
                    return names(node.child_by_field_name('value') or node.child_by_field_name('left'))
                return [name for child in node.named_children for name in names(child)]

            if not root.has_error:
                for top in root.named_children:
                    node = top.child_by_field_name('declaration') if top.type == 'export_statement' else top
                    if node is None:
                        continue
                    span = (node.start_byte, node.end_byte)
                    defined = []
                    if node.type in DECLARATIONS and not (
                            not self.sources[sid]['path'].endswith('.go') and node.type in {
                                'class_declaration', 'interface_declaration', 'type_alias_declaration'}):
                        defined = names(node.child_by_field_name('name'))
                    elif node.type in {'lexical_declaration', 'variable_declaration', 'type_declaration',
                                       'var_declaration', 'const_declaration'}:
                        specs = list(node.named_children)
                        while specs:
                            spec = specs.pop()
                            if spec.type in {'variable_declarator', 'type_spec', 'type_alias', 'var_spec', 'const_spec'}:
                                defined.extend(name for binding in spec.children_by_field_name('name')
                                               for name in names(binding))
                            elif spec.type in {'type_spec_list', 'var_spec_list', 'const_spec_list'}:
                                specs.extend(spec.named_children)
                    for defined_name in defined:
                        if node.type in {'lexical_declaration', 'variable_declaration'}:
                            for spec in node.named_children:
                                if spec.type == 'variable_declarator' and defined_name in names(spec.child_by_field_name('name')):
                                    declarations[defined_name].append((spec.start_byte, spec.end_byte))
                        else:
                            declarations[defined_name].append(span)
            self.top_level[sid] = declarations
        return self.top_level[sid].get(name, ())

    def _selected(self, paths, name, issues, source_view):
        targets = []
        for path in sorted(paths):
            versions = ([source_view[path]] if path in source_view else self.paths[path])
            candidates = [(sid, span) for sid in versions for span in self._declarations(sid, name)]
            # A JS import names its dependency file directly. A broken Go
            # sibling is not a binding for every free/builtin name in a package;
            # discovery retains that source error independently.
            if candidates or not path.endswith('.go'):
                for sid in versions:
                    if self.root(sid).has_error:
                        issues.append({'reason': 'helper_source_parse_error', 'source': sid, 'path': path,
                                       'errors': self.parse_errors(sid)})
            if not candidates:
                continue
            hashes = {self.source_digest(sid) for sid in versions}
            if len(hashes) > 1:
                issues.append({'reason': 'helper_source_version_not_bound', 'path': path, 'name': name,
                               'alternatives': [self.receipt(sid, span) for sid, span in candidates]})
                continue
            # Equal archived occurrences retain their identities in this
            # receipt; one exact byte source supplies the attached declaration.
            sid, span = min(candidates)
            targets.append((sid, span))
        if len(targets) > 1:
            issues.append({'reason': 'helper_declaration_binding_ambiguous', 'name': name,
                           'alternatives': [self.receipt(sid, span) for sid, span in targets]})
            return []
        return targets

    def resolve(self, sid, spelling, issues, source_view=None):
        source_view = source_view or {}
        key = sid, spelling, tuple(sorted(source_view.items()))
        if key not in self.resolutions:
            new_issues = []
            self.resolutions[key] = self._resolve(sid, spelling, new_issues, source_view), new_issues
        targets, records = self.resolutions[key]
        issues.extend(records)
        return targets

    def _resolve(self, sid, spelling, issues, source_view):
        source, root = self.sources[sid], self.root(sid)
        path = PurePosixPath(source['path'])
        if path.suffix == '.go':
            package = self.package(sid)
            package_key = str(path.parent), package
            if package_key not in self.go_packages:
                paths = []
                for candidate in self.paths:
                    if PurePosixPath(candidate).suffix != '.go' or PurePosixPath(candidate).parent != path.parent:
                        continue
                    if any(self.package(other) == package
                           for other in self.paths[candidate]):
                        paths.append(candidate)
                self.go_packages[package_key] = paths
            paths = [candidate for candidate in self.go_packages[package_key] if candidate != str(path)]
            return [(other, span, 'same_directory_go_package')
                    for other, span in self._selected(paths, spelling, issues, source_view)]
        parts = spelling.split('.')
        imported = self._imports(sid).get(parts[0])
        if imported is None:
            return []
        module, name = imported
        if name == '*':
            if len(parts) != 2:
                return []
            name = parts[1]
        elif len(parts) != 1:
            return []
        if not module.startswith('.'):
            return []
        base = posixpath.normpath(str(path.parent / module))
        candidates = [base, *(base + suffix for suffix in
                              ('.ts', '.tsx', '.js', '.jsx', '.mts', '.mjs', '.cts', '.cjs')),
                      *(base + '/index' + suffix for suffix in ('.ts', '.tsx', '.js', '.jsx'))]
        paths = [candidate for candidate in candidates if candidate in self.paths]
        if not paths:
            issues.append({'reason': 'helper_import_source_not_recovered', 'source': sid,
                           'path': str(path), 'module': module, 'name': name})
            return []
        if name == 'default':
            exported = []
            for candidate in paths:
                versions = ([source_view[candidate]] if candidate in source_view else self.paths[candidate])
                for other in versions:
                    for node in self.root(other).named_children:
                        if node.type == 'export_statement' and any(c.type == 'default' for c in node.children):
                            declaration = node.child_by_field_name('declaration') or node.child_by_field_name('value')
                            named = declaration.child_by_field_name('name') if declaration is not None else None
                            if named is not None:
                                exported.append(self.sources[other]['raw'][named.start_byte:named.end_byte].decode())
            if len(set(exported)) != 1:
                return []
            name = exported[0]
        return [(other, span, 'relative_javascript_import')
                for other, span in self._selected(paths, name, issues, source_view)]

    def references(self, sid, ranges):
        """A shared helper range has identical lexical references in every test."""
        for start, end in ranges:
            key = sid, start, end
            if key not in self.range_references:
                self.range_references[key] = tuple(self._range_references(sid, start, end))
            yield from self.range_references[key]

    def _range_references(self, sid, start, end):
        """Only free lexical reads or import-bound names can leave a file."""
        names, offsets, providers, _, _, _, _ = self.index(sid)
        raw = self.sources[sid]['raw']
        go = self.sources[sid]['path'].endswith('.go')
        imports = {} if go else self._imports(sid)
        for name, a, b, lookup in names[bisect_left(offsets, start):bisect_left(offsets, end)]:
            if b > end or not isinstance(name, str):
                continue
            # A JS helper can leave this file only through a relative import.
            if not go and (name not in imports or not imports[name][0].startswith('.')):
                continue
            node = self.node(sid, (a, b))
            if node is None or node.type not in {'identifier', 'type_identifier', 'shorthand_property_identifier'}:
                continue
            parent = node.parent
            while parent is not None and parent.type not in {'import_statement', 'import_declaration', 'program', 'source_file'}:
                parent = parent.parent
            if parent is not None and parent.type in {'import_statement', 'import_declaration'}:
                continue
            if go:
                declaration = node.parent
                if declaration is not None and declaration.type == 'expression_list':
                    declaration = declaration.parent
                if declaration is not None:
                    declared = declaration.children_by_field_name('name')
                    left = declaration.child_by_field_name('left')
                    if (node in declared or declaration.type in {'short_var_declaration', 'range_clause', 'receive_statement'}
                            and left is not None and left.start_byte <= a < b <= left.end_byte
                            and any(child.type == ':=' for child in declaration.children)):
                        continue
            if go and self.go_scope(sid).key(name, node)[:-1] != self.go_scope(sid).file:
                continue
            if not go and self.tree(sid).javascript_bindings.bound(name, node):
                continue
            visible = [(span, owner) for span, owner, _ in providers.get(name, ()) if owner in lookup]
            if go:
                visible = [(span, owner) for span, owner in visible
                           if owner == (self.root(sid).start_byte, self.root(sid).end_byte)]
            if visible:
                nearest = min(owner[1] - owner[0] for _, owner in visible)
                if not all(raw[span[0]:span[1]].lstrip().startswith(b'import ')
                           for span, owner in visible if owner[1] - owner[0] == nearest):
                    continue
            spelling = name
            if node.parent is not None and node.parent.type == 'member_expression' and node.parent.child_by_field_name('object') == node:
                spelling = raw[node.parent.start_byte:node.parent.end_byte].decode()
            yield spelling, (a, b)

    def factory_definitions(self, sid):
        if PurePosixPath(self.sources[sid]['path']).suffix not in {
                '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts'} or self.root(sid).has_error:
            return {}, []
        root, raw = self.root(sid), self.sources[sid]['raw']
        definitions, issues = defaultdict(list), []
        local_templates = bool(JS_REGISTRATION_TOKEN.search(raw))
        imports = {name for name, (module, _) in self._imports(sid).items() if module.startswith('.')}
        if not local_templates and not imports:
            return {}, []
        lookups = None
        pending = [root]
        calls = []
        while pending:
            node = pending.pop()
            pending.extend(reversed(node.named_children))
            if node.type == 'call_expression':
                calls.append(node)
        for call in calls:
            function = call.child_by_field_name('function')
            spelling = raw[function.start_byte:function.end_byte].decode()
            name = function.child_by_field_name('object') if function.type == 'member_expression' else function
            if name.type != 'identifier':
                continue
            identifier = raw[name.start_byte:name.end_byte].decode()
            if not local_templates and identifier not in imports:
                continue
            if lookups is None:
                names, _, providers, _, _, _, _ = self.index(sid)
                lookups = {(a, b): lookup for _, a, b, lookup in names}
            lookup = lookups.get((name.start_byte, name.end_byte), ())
            visible = [(span, owner) for span, owner, _ in providers.get(identifier, ())
                       if owner in lookup]
            targets = []
            if visible:
                nearest = min(owner[1] - owner[0] for _, owner in visible)
                targets = [(sid, span, 'lexical') for span, owner in visible
                           if owner[1] - owner[0] == nearest
                           and not raw[span[0]:span[1]].lstrip().startswith(b'import ')]
            if (not targets and identifier in imports
                    and not self.tree(sid).javascript_bindings.bound(identifier, name)):
                targets = self.resolve(sid, spelling, issues)
            for other, span, _ in targets:
                declaration = self.sources[other]
                if not JS_REGISTRATION_TOKEN.search(declaration['raw'], *span):
                    continue
                target = self.node(other, span)
                if target is None:
                    continue
                if target.type == 'variable_declarator':
                    target = target.child_by_field_name('value')
                elif target.type in {'lexical_declaration', 'variable_declaration'}:
                    variables = [node for node in target.named_children if node.type == 'variable_declarator']
                    target = next((node.child_by_field_name('value') for node in variables
                                   if node.child_by_field_name('value') is not None
                                   and raw[name.start_byte:name.end_byte] == declaration['raw'][
                                       node.child_by_field_name('name').start_byte:node.child_by_field_name('name').end_byte]
                                   and node.child_by_field_name('value').type in {'arrow_function', 'function_expression'}), None)
                if target is not None and target.type in {'function_declaration', 'arrow_function', 'function_expression'}:
                    definitions[spelling, call.start_byte].append({
                        'source': other, 'path': declaration['path'], 'raw': declaration['raw'], 'tree': self.tree(other),
                        'range': [target.start_byte, target.end_byte]})
        return dict(definitions), list({repr(issue): issue for issue in issues}.values())

    def close(self, program):
        if PurePosixPath(program['path']).suffix not in {
                '.go', '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts'}:
            return [], []
        additions, edges, issues = defaultdict(list), [], []
        pending = [(program['source'], program['ranges'])]
        source_view = {
            path: version for path, version in self.compiler_views.get(program['source'], {}).items()
            if version in self.sources
        }
        source_view[program['path']] = program['source']
        visited, declarations = set(), set()
        while pending:
            sid, ranges = pending.pop()
            for spelling, reference in self.references(sid, ranges):
                if (sid, spelling, reference) in visited:
                    continue
                visited.add((sid, spelling, reference))
                for other, span, basis in self.resolve(sid, spelling, issues, source_view):
                    edge_key = sid, *reference, other, *span, basis
                    if edge_key not in self.helper_edges:
                        self.helper_edges[edge_key] = {'reference': self.receipt(sid, reference),
                            'declaration': self.receipt(other, span), 'basis': basis,
                            **self.call_binding(sid, reference, other, span)}
                    edges.append(self.helper_edges[edge_key])
                    key = other, *span
                    if key in declarations:
                        continue
                    declarations.add(key)
                    if key not in self.closures:
                        self.closures[key] = self.closure(other, *span)
                    closure, context_issues = self.closures[key]
                    if context_issues:
                        issues.extend(context_issues)
                        contexts = program.setdefault('unresolved_contexts', [])
                        contexts.extend(issue for issue in context_issues if issue not in contexts)
                        program['source_context_status'] = 'unknown'
                    additions[other].extend(closure)
                    pending.append((other, closure))
        primary = additions.pop(program['source'], [])
        if primary:
            program['ranges'] = _merge_ranges([*program['ranges'], *primary])
            raw = self.sources[program['source']]['raw']
            program['text'] = '\n'.join(raw[a:b].decode() for a, b in program['ranges'])
        program['parts'] = [{'source': sid, 'ranges': _merge_ranges(spans)}
                            for sid, spans in sorted(additions.items())]
        program['support_sources'] = [program['source'], *sorted(additions)]
        program['helper_dependencies'] = edges
        return edges, list({repr(issue): issue for issue in issues}.values())


def recover_validation_programs(carriers, sources, *, compiler_views=None, _pool=None):
    """Return actual carrier bodies and their same-source lexical providers.

    ``sources`` maps original source IDs to ``{'path': str, 'raw': bytes}``.
    Carrier/source fields are the existing validation_materials schema.  Every
    original version retains a separate identity; no execution equivalence is
    inferred from matching text.  Full source bytes stay with the caller.
    """
    pool = _pool or _SourcePool(sources, compiler_views=compiler_views)
    by_source = defaultdict(list)
    for carrier in carriers:
        by_source[carrier['source']].append(carrier)
    programs, unresolved, excluded = [], [], []
    for source_id, members in by_source.items():
        source = sources[source_id]
        raw, path = source['raw'], source['path']
        sha = pool.source_digest(source_id)
        errors = pool.parse_errors(source_id)
        javascript = path.endswith(('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts'))
        registration_ranges = []
        if javascript and not errors:
            registration_ranges.extend(pool.registration_ranges(source_id))
            registration_ranges.extend((c['start'], c['end']) for c in members
                                       if c['kind'] in {'formal_test', 'repository_test', 'registration_unknown'}
                                       and c.get('registration_scope') != 'function_template')
        editor = (PurePosixPath(path).suffix == '.py'
                  and any(c['kind'] in {'direct_script', 'repository_test'} for c in members)
                  and _editor_only(source, {'parse_errors': errors}))
        repository_scripts = set()
        if editor and any(c['kind'] == 'repository_test' for c in members):
            units = discover(path, raw, normalized=True)
            repository_scripts = {tuple(units['ranges'][unit['id']]) for unit in units['units']
                                  if unit['framework'] == 'script'}
        for carrier in members:
            start, end = carrier['start'], carrier['end']
            assert 0 <= start < end <= len(raw), 'Carrier coordinates belong to its named source'
            if editor and (carrier['kind'] == 'direct_script' or
                           carrier['kind'] == 'repository_test' and (start, end) in repository_scripts):
                excluded.append({'carrier': carrier['id'], 'source': source_id,
                                 'reason': 'source_editor_not_validation'})
                continue
            boundaries = []
            if carrier['kind'] in {'formal_test', 'repository_test', 'registration_unknown'} and not errors:
                ranges, boundaries = pool.closure(source_id, start, end, registration_ranges)
                basis = 'carrier_body_and_same_source_lexical_providers'
            else:
                ranges = [[start, end]]
                basis = 'recorded_validation_carrier_body'
            if errors:
                unresolved.append({'carrier': carrier['id'], 'source': source_id,
                                   'reason': 'source_parse_error', 'errors': errors})
            identity = hashlib.sha256((source_id + '\0' + str(start) + ':' + str(end)).encode()).hexdigest()
            programs.append({'id': identity, 'source': source_id, 'path': path,
                             'sha256': sha, 'name': carrier['name'], 'kind': carrier['kind'],
                             'ranges': ranges, 'body_range': [start, end],
                             'text': '\n'.join(raw[a:b].decode() for a, b in ranges),
                             'carrier_ids': [carrier['id']],
                             'execution_actions': carrier['execution_actions'],
                             'support_sources': [source_id], 'parts': [], 'basis': basis})
            program = programs[-1]
            if carrier['kind'] == 'registration_unknown':
                program['registration_status'] = 'unknown'
                program['registration_scope'] = carrier['registration_scope']
                if 'unknown_registration_contexts' in carrier:
                    program['unknown_registration_contexts'] = carrier['unknown_registration_contexts']
                    program['basis'] = 'named_child_with_unknown_callback_source_frames'
                if carrier['registration_scope'] == 'function_template':
                    program['basis'] = 'unknown_template_with_same_source_lexical_providers'
            if 'factory_registration' in carrier:
                program['factory_registration'] = carrier['factory_registration']
                unresolved.extend({'carrier': carrier['id'], 'source': source_id, **issue}
                                  for issue in program['factory_registration']['unresolved'])
                factory = program['factory_registration']
                frames = [frame for item in [*factory['cases'], *factory['unresolved']]
                          for frame in item.get('unknown_registration_contexts', [])]
                if frames:
                    program['unknown_registration_contexts'] = list({
                        (frame['source'], tuple(frame['range'])): frame for frame in frames}.values())
            if (javascript and not errors
                    and (carrier['kind'] == 'registration_unknown' or 'factory_registration' in program)):
                if 'factory_registration' in program:
                    factory = program['factory_registration']
                    templates = {(item['template']['source'], tuple(item['template']['range']))
                                 for item in [*factory['cases'], *factory['unresolved']]}
                    children = {}
                    for sid, span in sorted(templates):
                        named = pool.registration_children(sid, *span)
                        for child in named or [pool.source_reference(sid, span)]:
                            children[child['source'], tuple(child['range'])] = child
                    children = list(children.values())
                else:
                    children = pool.registration_children(source_id, start, end)
                if len(children) > 1:
                    boundary = {'reason': 'multiple_named_registration_bodies_not_separated',
                                'owner': pool.source_reference(source_id, (start, end)), 'children': children}
                    program.setdefault('unresolved_contexts', []).append(boundary)
                    program['source_context_status'] = 'unknown'
                    unresolved.append({'carrier': carrier['id'], 'source': source_id, **boundary})
            if carrier['kind'] in {'formal_test', 'repository_test', 'registration_unknown'} and not errors:
                if boundaries:
                    program.setdefault('unresolved_contexts', []).extend(boundaries)
                    program['source_context_status'] = 'unknown'
                    unresolved.extend({'carrier': carrier['id'], 'source': source_id, **issue}
                                      for issue in boundaries)
                if not (carrier['kind'] == 'registration_unknown'
                        and carrier['registration_scope'] == 'function_template'):
                    _, issues = pool.close(program)
                    unresolved.extend({'carrier': carrier['id'], 'source': source_id, **issue} for issue in issues)
    return {'programs': programs, 'unresolved': unresolved, 'excluded': excluded}


def repository_test_programs(sources, *, discovery_sources=None, compiler_views=None):
    """Recover named tests and explicit ambiguous registration-call materials.

    ``discovery_sources`` limits independent test registration, not the raw
    source universe available to actual imports and helper bindings.
    """
    carriers, unresolved, unknown_contexts = [], [], []
    pool = _SourcePool(sources, compiler_views=compiler_views)
    selected = sources if discovery_sources is None else {sid: sources[sid] for sid in discovery_sources}
    for source_id, source in sources.items():
        if source_id not in selected:
            continue
        factories, issues = pool.factory_definitions(source_id)
        unresolved.extend({'source': source_id, **issue} for issue in issues)
        parsed = discover(source['path'], source['raw'], normalized=True, factory_definitions=factories,
                          source_tree=pool.trees.get(source_id))
        if parsed['status'] == 'unresolved':
            unresolved.append({'source': source_id, 'reason': parsed['reason']})
            continue
        def qualify(value):
            if isinstance(value, dict):
                return {key: source_id if key == 'source' and item is None else qualify(item)
                        for key, item in value.items()}
            if isinstance(value, list):
                return [qualify(item) for item in value]
            return value
        for frame in parsed.get('unknown_contexts', []):
            unknown_contexts.append({**pool.source_reference(source_id, frame['range']),
                                     'registration_status': 'unknown', 'basis': frame['basis']})
        for unit in parsed['units']:
            start, end = parsed['ranges'][unit['id']]
            carriers.append({'id': unit['id'], 'source': source_id, 'name': unit['name'],
                             'start': start, 'end': end,
                             'kind': ('registration_unknown' if 'unknown_registration_contexts' in unit
                                      else 'repository_test'),
                             'execution_actions': []})
            if 'unknown_registration_contexts' in unit:
                carriers[-1]['registration_scope'] = unit['registration_scope']
                carriers[-1]['unknown_registration_contexts'] = [
                    pool.source_reference(source_id, span) for span in unit['unknown_registration_contexts']]
            if 'factory_registration' in unit:
                carriers[-1]['factory_registration'] = qualify(unit['factory_registration'])
        for unit in parsed.get('unknown_units', []):
            start, end = parsed['unknown_ranges'][unit['id']]
            carriers.append({'id': unit['id'], 'source': source_id, 'name': unit['name'],
                             'start': start, 'end': end, 'kind': 'registration_unknown',
                             'registration_scope': unit['registration_scope'],
                             'execution_actions': []})
            if 'factory_registration' in unit:
                carriers[-1]['factory_registration'] = qualify(unit['factory_registration'])
            if 'unknown_registration_contexts' in unit:
                carriers[-1]['unknown_registration_contexts'] = [
                    pool.source_reference(source_id, span) for span in unit['unknown_registration_contexts']]
    recovered = recover_validation_programs(carriers, sources, _pool=pool)
    recovered['unresolved'].extend(unresolved)
    known_frames = {(frame['source'], tuple(frame['range'])) for frame in unknown_contexts}
    for program in recovered['programs']:
        for frame in program.get('unknown_registration_contexts', []):
            key = frame['source'], tuple(frame['range'])
            if key not in known_frames:
                known_frames.add(key)
                unknown_contexts.append({**frame, 'registration_status': 'unknown',
                                         'basis': 'pure_unknown_callback_source_frame'})
    recovered['unknown_registration_contexts'] = unknown_contexts
    return recovered
