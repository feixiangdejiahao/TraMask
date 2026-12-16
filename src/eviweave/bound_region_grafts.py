"""One bound input value joined to an existing unary consumer context.

This optional adapter appends source-supported complete-after plans for supplied
actual A+B pairs. It does not create programs, execute source, infer an oracle,
or establish that an external embedded name is a resolved builtin. Host input
resolution and located embedded syntax were extracted from the earlier connected
source prototype; archived experiment code remains an immutable research record.
"""
from collections import defaultdict
from pathlib import PurePosixPath
import hashlib
import json

from .anchors import _parser
from .program_bindings import GoBindings
from .program_relations import (KEYWORDS, STRINGS, _embedded_facets, _embedded_relations,
                                embedded_syntax)
from .regions import _decode_literal

FUNCTIONS = {'function_declaration', 'method_declaration', 'func_literal', 'function_definition', 'lambda'}
PYTHON_UNMODELED_SCOPES = {'class_definition', 'list_comprehension', 'set_comprehension', 'dictionary_comprehension', 'generator_expression'}
SCOPES = FUNCTIONS | PYTHON_UNMODELED_SCOPES | {'module', 'source_file'}
SUPPORTED_HOSTS = {'.go', '.py'}
COMMENTS = {'comment', 'line_comment', 'block_comment'}


def span(node):
    return node.start_byte, node.end_byte


def scope_identity(node):
    return node.type, node.start_byte, node.end_byte


def walk(node, stop_functions=False):
    yield node
    for child in node.named_children:
        if stop_functions and child.type in FUNCTIONS:
            continue
        yield from walk(child, stop_functions)


def unwrap(node):
    while node.type in {'literal_element', 'expression_list', 'parenthesized_expression'}:
        children = [child for child in node.named_children if child.type not in COMMENTS]
        if len(children) != 1:
            break
        node = children[0]
    return node


def bound_names(node):
    """Python target/parameter names, excluding defaults and annotations."""
    if node.type == 'identifier':
        return [node]
    if node.type in {'attribute', 'subscript', 'type'}:
        return []
    name = node.child_by_field_name('name')
    if name is not None:
        return bound_names(name)
    return [name for child in node.named_children for name in bound_names(child)]


def write_targets(node):
    """Names/member targets in an assignment LHS, never its RHS."""
    if node.type in {'identifier', 'attribute', 'subscript', 'selector_expression', 'index_expression'}:
        return [node]
    return [target for child in node.named_children if child.type not in COMMENTS
            for target in write_targets(child)]


class InputCone:
    """Small exact-RHS resolver, not interprocedural symbolic execution.

    Reuses Go's lexical identities. Python local identities are reserved for
    the entire function, with unsupported class/comprehension/global bindings
    left unresolved. Conditional writes and mutations are not guessed through.
    """
    def __init__(self, program):
        self.program = program
        self.raw = program['text'].encode()
        self.suffix = PurePosixPath(program['path']).suffix
        self.root = _parser(self.suffix).parse(self.raw).root_node
        self.nodes = list(walk(self.root))
        self.at = {span(node): node for node in self.nodes}
        self.scopes = {scope_identity(node): node for node in self.nodes if node.type in SCOPES}
        self.definitions = defaultdict(list)
        self.locals = defaultdict(set)
        self.issues = []
        self.mutations = defaultdict(list)
        self.member_writes = []
        self.literal_writes = None
        self.unsupported_scopes = set()
        if self.root.has_error:
            self.issues.append({'kind': 'host_source_parse_error', 'range': span(self.root)})
            return
        self.go = GoBindings(self.raw, self.root) if self.suffix == '.go' else None
        if self.go is None:
            for node in self.nodes:
                if node.type in {'assignment', 'augmented_assignment', 'named_expression', 'for_statement', 'for_in_clause'}:
                    left = node.child_by_field_name('left') or node.child_by_field_name('name')
                    if left is not None:
                        self.locals[self.owner(node)].update(self.text(name) for name in bound_names(left))
                if node.type == 'as_pattern':
                    self.locals[self.owner(node)].update(self.text(name) for name in bound_names(node.child_by_field_name('alias')))
                if node.type in {'import_statement', 'import_from_statement'}:
                    for name in node.children_by_field_name('name'):
                        alias = name.child_by_field_name('alias')
                        self.locals[self.owner(node)].add(self.text(alias) if alias is not None else self.text(name).split('.')[0])
                if node.type in PYTHON_UNMODELED_SCOPES | {'global_statement', 'nonlocal_statement'}:
                    self.unsupported_scopes.add(self.owner(node))
                if node.type in FUNCTIONS | {'class_definition'}:
                    name = node.child_by_field_name('name')
                    if name is not None:
                        self.locals[self.owner(node.parent)].add(self.text(name))
                    params = node.child_by_field_name('parameters')
                    if params is not None:
                        self.locals[scope_identity(node)].update(self.text(n) for n in bound_names(params))
        for node in self.nodes:
            if node.type in {'function_declaration', 'function_definition'}:
                name = node.child_by_field_name('name')
                self.definitions[self.key(name, declaration=True, owner=node.parent)].append((node, node))
            elif node.type in {'short_var_declaration', 'assignment_statement', 'var_spec', 'assignment',
                               'augmented_assignment', 'named_expression', 'range_clause',
                               'for_in_clause', 'inc_statement', 'dec_statement'} or (
                    self.go is None and node.type == 'for_statement'):
                left = node.child_by_field_name('left')
                if node.type == 'named_expression':
                    left = node.child_by_field_name('name')
                if node.type in {'inc_statement', 'dec_statement'}:
                    left = node.named_children[0]
                right = node.child_by_field_name('right') or node.child_by_field_name('value')
                names = node.children_by_field_name('name') if left is None else write_targets(left)
                values = [] if right is None else (right.named_children if right.type == 'expression_list' else [right])
                operator = node.child_by_field_name('operator')
                exact_value = (node.type in {'short_var_declaration', 'assignment_statement', 'var_spec',
                                            'assignment', 'named_expression'}
                               and (operator is None or self.text(operator) == '=')
                               and (left is None or left.type in {'identifier', 'expression_list'}))
                for index, name in enumerate(names):
                    if name.type == 'identifier':
                        value = (node if node.type == 'var_spec' and right is None else
                                 values[index] if exact_value and len(names) == len(values) else None)
                        declaration = node.type in {'short_var_declaration', 'var_spec'} or (
                            node.type == 'range_clause' and any(child.type == ':=' for child in node.children))
                        key = self.key(name, declaration=declaration)
                        self.definitions[key].append((node, value))
                    elif name.type in {'subscript', 'index_expression', 'attribute', 'selector_expression'}:
                        base = name
                        while base.type in {'subscript', 'index_expression', 'attribute', 'selector_expression'}:
                            base = unwrap(base.child_by_field_name('value') or base.child_by_field_name('operand')
                                          or base.child_by_field_name('object'))
                        if base.type == 'identifier':
                            self.mutations[self.key(base)].append(node)
                            self.member_writes.append((node, base))
            elif node.type == 'import_spec':
                path = node.child_by_field_name('path')
                name = node.child_by_field_name('name')
                spelling = self.text(name) if name is not None else self.text(path).strip('"').rsplit('/', 1)[-1]
                key = (*self.go.file, spelling)
                self.definitions[key].append((node, None))
            elif node.type == 'as_pattern':
                for name in bound_names(node.child_by_field_name('alias')):
                    self.definitions[self.key(name)].append((node, None))
            elif node.type in {'import_statement', 'import_from_statement'}:
                for name in node.children_by_field_name('name'):
                    alias = name.child_by_field_name('alias')
                    spelling = self.text(alias) if alias is not None else self.text(name).split('.')[0]
                    self.definitions[(*self.owner(node), spelling)].append((node, None))

    def text(self, node):
        return self.raw[node.start_byte:node.end_byte].decode()

    def owner(self, node):
        while node is not None and node.type not in SCOPES:
            node = node.parent
        return scope_identity(node) if node is not None else scope_identity(self.root)

    def key(self, node, declaration=False, owner=None):
        name = self.text(node)
        if self.go is not None:
            if owner is not None:
                return self.go.key(name, owner, declaration=True)
            parent = node.parent
            if declaration and parent.type == 'expression_list':
                parent = parent.parent
            return self.go.key(name, parent if declaration else node, declaration=declaration)
        scope = self.owner(node if owner is None else owner)
        if declaration:
            return (*scope, name)
        current = self.scopes[scope]
        while True:
            if name in self.locals[scope_identity(current)] or current == self.root:
                return (*scope_identity(current), name)
            scope = self.owner(current.parent)
            current = self.scopes[scope]

    def controls(self, node):
        result = []
        while node is not None and node.type not in FUNCTIONS:
            if node.type in {'if_statement', 'for_statement', 'while_statement', 'try_statement', 'except_clause'}:
                result.append(span(node))
            node = node.parent
        return set(result)

    def resolve(self, node, at=None, *, issues=None):
        issues = self.issues if issues is None else issues
        if node.type != 'identifier':
            return node, []
        scope = self.scopes[self.owner(node)]
        while scope is not None:
            if scope_identity(scope) in self.unsupported_scopes:
                issues.append({'kind': 'python_binding_scope_not_modeled', 'scope': span(scope), 'reference': span(node)})
                return None, []
            scope = None if scope == self.root else self.scopes[self.owner(scope.parent)]
        at = node.start_byte if at is None else at
        key = self.key(node)
        owners, current = set(), self.scopes[self.owner(node)]
        while True:
            owners.add(scope_identity(current))
            if current == self.root:
                break
            current = self.scopes[self.owner(current.parent)]

        def definition_owner(statement):
            return self.owner(statement.parent if statement.type in {'function_declaration', 'function_definition'} else statement)

        # Source order inside a different callable is not execution order. In
        # particular, a nested function's assignment cannot supply the outer
        # caller's input merely because its body occurs earlier in the file.
        crossed = [statement for statement, _ in self.definitions[key]
                   if definition_owner(statement) not in owners and statement.start_byte < at]
        future_capture_writes = [statement for statement, _ in self.definitions[key]
            if definition_owner(statement) in owners - {self.owner(node)} and statement.start_byte >= at]
        if crossed or future_capture_writes:
            issues.append({'kind': 'cross_activation_input_write_not_ordered', 'name': self.text(node),
                'reference': span(node), 'writes': [span(statement) for statement in crossed + future_capture_writes]})
            return None, []
        choices = [(statement, value) for statement, value in self.definitions[key]
                   if definition_owner(statement) in owners and
                   (statement.end_byte <= at or statement.type == 'function_declaration' or
                    statement.type == 'for_statement' and statement.child_by_field_name('body').start_byte <= at)]
        if not choices:
            return None, []
        statement, value = max(choices, key=lambda pair: pair[0].start_byte)
        if not self.controls(statement) <= self.controls(node):
            issues.append({'kind': 'ambiguous_input_binding', 'name': self.text(node),
                                'reference': span(node), 'definition': span(statement)})
            return None, []
        mutations = [mutation for mutation in self.mutations[key] if statement.end_byte < mutation.start_byte < at]
        if mutations:
            issues.append({'kind': 'input_binding_member_written', 'name': self.text(node),
                'reference': span(node), 'definition': span(statement), 'writes': [span(write) for write in mutations]})
            return None, []
        if value is None:
            issues.append({'kind': 'input_write_value_not_modeled', 'name': self.text(node),
                'reference': span(node), 'definition': span(statement), 'write_kind': statement.type})
        return value, [{'binding': key, 'reference': span(node), 'definition': span(statement)}]

    def literal_changed(self, literal, read):
        """Explicit local alias/member writes to this exact mutable literal.

        Alias RHS identifiers use their capture-time definitions; the container
        itself remains shared until this read. No call effects or points-to
        guesses enter this index.
        """
        if self.literal_writes is None:
            self.literal_writes = defaultdict(list)
            for statement, base in self.member_writes:
                value, seen = base, set()
                while value is not None and value.type == 'identifier' and value.id not in seen:
                    seen.add(value.id)
                    # Unresolved writes to other objects are not issues on the
                    # queried literal. Only a proved same origin invalidates it.
                    value, _ = self.resolve(value, issues=[])
                    if value is not None:
                        value = unwrap(value)
                if value is not None and value.type in {'composite_literal', 'dictionary'}:
                    self.literal_writes[value.id].append(statement)
        changes = [statement for statement in self.literal_writes[literal.id]
                   if statement.start_byte < read.start_byte or self.owner(statement) != self.owner(read)]
        if changes:
            self.issues.append({'kind': 'mutable_literal_source_written', 'literal_range': span(literal),
                'reference': span(read), 'writes': [span(statement) for statement in changes]})
        return bool(changes)

    def leaves(self, node, path=(), seen=frozenset(), *, read=None):
        read = node if read is None else read
        node = unwrap(node)
        if node.id in seen:
            return []
        if node.type == 'identifier':
            value, links = self.resolve(node)
            if value is None:
                self.issues.append({'kind': 'input_reference_unresolved', 'range': span(node), 'name': self.text(node)})
            return [] if value is None else self.leaves(value, (*path, *links), seen | {node.id}, read=read)
        if node.type in STRINGS:
            return [(node, path)]
        if node.type == 'dictionary' or (
                node.type == 'composite_literal' and node.child_by_field_name('type').type == 'map_type'):
            return [] if self.literal_changed(node, read) else [(node, path)]
        if node.type in FUNCTIONS:
            self.issues.append({'kind': 'function_value_body_not_invoked', 'range': span(node)})
            return []
        if node.type == 'named_expression':
            return self.leaves(node.child_by_field_name('value'), path, seen | {node.id}, read=read)
        if node.type == 'selector_expression' and self.go is not None:
            values = self.table_field(node)
            return [(value, (*path, receipt)) for value, receipt in values]
        if node.type in {'attribute', 'index_expression', 'subscript'}:
            self.issues.append({'kind': 'member_input_not_supported', 'range': span(node)})
            return []
        if node.type == 'var_spec' and node.child_by_field_name('value') is None:
            return []
        self.issues.append({'kind': 'whole_input_expression_not_supported', 'range': span(node),
                            'expression_kind': node.type})
        return []

    def table_field(self, selector):
        """One actual range-row field of a literal anonymous-struct table."""
        def unknown(reason):
            self.issues.append({'kind': reason, 'range': span(selector)})
            return []

        operand = selector.child_by_field_name('operand')
        if operand.type != 'identifier':
            return unknown('table_operand_not_identifier')
        binding = self.key(operand)
        iterations = []
        for node in self.nodes:
            if node.type != 'range_clause':
                continue
            left = node.child_by_field_name('left')
            names = [] if left is None else [n for n in left.named_children if n.type not in COMMENTS]
            if (len(names) == 2 and names[1].type == 'identifier'
                    and self.key(names[1], declaration=True) == binding):
                iterations.append(node)
        if len(iterations) != 1:
            return unknown('table_iteration_binding_not_unique')
        iteration, = iterations
        changes = [statement for statement, _ in self.definitions[binding]] + self.mutations[binding]
        if any(iteration.end_byte <= node.start_byte < selector.start_byte for node in changes):
            return unknown('table_row_changed_before_read')
        source, links = self.resolve(iteration.child_by_field_name('right'))
        if source is None or source.type != 'composite_literal':
            return unknown('table_source_not_literal')
        if self.literal_changed(source, selector):
            return unknown('table_literal_changed_before_read')
        typ = source.child_by_field_name('type')
        if typ.type != 'slice_type' or typ.child_by_field_name('element').type != 'struct_type':
            return unknown('table_element_not_anonymous_struct')
        declarations = typ.child_by_field_name('element').named_children[0]
        fields = [self.text(name) for declaration in declarations.named_children
                  for name in declaration.children_by_field_name('name')]
        wanted = self.text(selector.child_by_field_name('field'))
        if fields.count(wanted) != 1:
            return unknown('table_field_not_unique')
        index, answer = fields.index(wanted), []
        for element in source.child_by_field_name('body').named_children:
            if element.type in COMMENTS:
                continue
            row = unwrap(element)
            if row.type != 'literal_value':
                return unknown('table_row_not_literal')
            values = [value for value in row.named_children if value.type not in COMMENTS]
            if any(value.type == 'keyed_element' for value in values):
                selected = [unwrap(value.child_by_field_name('value')) for value in values
                            if value.type == 'keyed_element' and
                            self.text(unwrap(value.child_by_field_name('key'))) == wanted]
                if len(selected) != 1:
                    return unknown('table_row_field_not_unique')
                value, = selected
            else:
                if len(values) != len(fields):
                    return unknown('table_row_arity_mismatch')
                value = unwrap(values[index])
            if value.type not in STRINGS:
                self.issues.append({'kind': 'table_field_value_not_literal', 'range': span(value)})
                continue
            answer.append((value, {'kind': 'exact_struct_table_field', 'field': wanted,
                'field_index': index, 'row_range': span(row), 'table_range': span(source),
                'iteration_range': span(iteration), 'read_range': span(selector),
                'binding': binding, 'source_links': links}))
        return answer

    def fields(self, node):
        body = node.child_by_field_name('body') if node.type == 'composite_literal' else node
        result = []
        for pair in body.named_children:
            if pair.type not in {'keyed_element', 'pair'}:
                continue
            key, value = unwrap(pair.child_by_field_name('key')), unwrap(pair.child_by_field_name('value'))
            if key.type not in STRINGS:
                continue
            decoded, _, _, reason = _decode_literal(self.raw, key, self.suffix)
            if reason:
                self.issues.append({'kind': 'mapping_key_decode', 'range': span(key), 'reason': reason})
                continue
            result.append({'key': decoded.decode(), 'key_range': span(key), 'value_range': span(value),
                           'field_range': span(pair), 'map_range': span(node), '_value': value})
        return result



def embedded_connections(text):
    """Narrow, located refinement of existing embedded lexical relations."""
    syntax = embedded_syntax(text)
    facts = _embedded_relations(text, syntax=syntax)
    if syntax['issues']:
        return {'calls': [], 'handlers': [], 'issues': syntax['issues'], 'syntax': syntax}
    tokens, matching = syntax['tokens'], syntax['matching']
    spelling = [token[0] for token in tokens]
    arrows = [token for token in tokens if token[0] == '=>']
    if arrows:
        return {'calls': [], 'handlers': [], 'syntax': syntax, 'issues': [{
            'kind': 'embedded_scope', 'reason': 'arrow_function_scope_not_modeled',
            'decoded_range': token[2:]} for token in arrows]}
    opening_for = {end: start for start, end in matching.items()}
    functions = []
    for i, token in enumerate(spelling):
        if token not in {'func', 'function'}:
            continue
        opening = i + 1 + (i + 1 < len(tokens) and tokens[i + 1][1] == 'identifier')
        if opening not in matching:
            continue
        body = matching[opening] + 1
        if body in matching:
            functions.append((body, matching[body], set(spelling[opening + 1:matching[opening]])))

    def location(start, end):
        return tokens[start][2], tokens[end - 1][3]

    def free_names(start, end):
        return sorted({name for at, (name, kind, _, _) in enumerate(tokens[start:end], start)
                       if kind == 'identifier' and name not in KEYWORDS
                       and (at == start or spelling[at - 1] not in {'.', '::'})
                       and not (at + 1 < end and spelling[at + 1] == '(')})

    def expression_start(at):
        if at in opening_for:
            opening = opening_for[at]
            if opening and (tokens[opening - 1][1] == 'identifier' or spelling[opening - 1] in {')', ']'}):
                return expression_start(opening - 1)
            return opening
        if at > 1 and spelling[at - 1] == '.':
            return expression_start(at - 2)
        return at

    def expression_end(at):
        end = matching[at] + 1 if at in matching else at + 1
        while end < len(tokens):
            if spelling[end] in {'(', '['} and end in matching:
                end = matching[end] + 1
            elif spelling[end] == '.' and end + 1 < len(tokens) and tokens[end + 1][1] == 'identifier':
                end += 2
            else:
                break
        return end

    # Catch declarations must exist before resolving any call or reference:
    # the same table owns donor qualification, host shadowing and public roots.
    handler_scopes = []
    for i, token in enumerate(spelling):
        if token != 'try' or i + 1 not in matching or spelling[i + 1] != '{':
            continue
        finish = matching[i + 1]
        catch = finish + 1
        if catch >= len(tokens) or spelling[catch] != 'catch':
            continue
        binding_at = catch + 1
        if binding_at < len(tokens) and spelling[binding_at] == '(':
            binding_at += 1
        if binding_at >= len(tokens) or tokens[binding_at][1] != 'identifier' or spelling[binding_at] in KEYWORDS:
            continue
        body = binding_at + 1
        while body < len(tokens) and spelling[body] != '{':
            body += 1
        if body in matching:
            handler_scopes.append((i, finish, binding_at, body, matching[body]))

    declarations = [(spelling[binding_at], binding_at, (body, body_end))
                    for _, _, binding_at, body, body_end in handler_scopes]
    for at, (name, kind, _, _) in enumerate(tokens):
        if kind != 'identifier':
            continue
        if (at and spelling[at - 1] in {'var', 'let', 'const', 'func', 'function'}
                or at + 1 < len(tokens) and spelling[at + 1] == ':='):
            scopes = [(start, end) for start, end in matching.items() if spelling[start] == '{' and start < at < end]
            declarations.append((name, at, max(scopes, default=(-1, len(tokens)))))

    def binding_at(name, at):
        candidates = [(position, scope) for other, position, scope in declarations
                      if other == name and position <= at and scope[0] < at < scope[1]]
        return max(candidates, key=lambda item: (item[1][0], item[0]))[0] if candidates else None

    # An otherwise free plain assignment establishes a local name in this
    # narrow lexical grammar. Assigning an existing catch/local is a write,
    # not a new declaration that shadows that same binding.
    for at, (name, kind, _, _) in enumerate(tokens[:-1]):
        if kind == 'identifier' and spelling[at + 1] == '=' and binding_at(name, at) is None:
            scopes = [(start, end) for start, end in matching.items() if spelling[start] == '{' and start < at < end]
            declarations.append((name, at, max(scopes, default=(-1, len(tokens)))))

    def written(at):
        if at and spelling[at - 1] in {'++', '--'}:
            return True
        end, operator = at + 1, ''
        while end < len(tokens) and tokens[end][1] == 'operator' and set(spelling[end]) <= set('+-*/%&|^<>=!:?'):
            if end > at + 1 and tokens[end - 1][3] != tokens[end][2]:
                break
            operator += spelling[end]
            if operator in {'=', ':=', '+=', '-=', '*=', '/=', '%=', '**=', '&=', '|=', '^=',
                            '<<=', '>>=', '>>>=', '&^=', '&&=', '||=', '??=', '++', '--'}:
                return True
            end += 1
        return False

    calls = []
    for i, (name, kind, _, _) in enumerate(tokens[:-1]):
        if kind != 'identifier' or name in KEYWORDS or spelling[i + 1] != '(' or i + 1 not in matching:
            continue
        if i and spelling[i - 1] in {'.', '::', 'func', 'function'}:
            continue
        end = matching[i + 1] + 1
        nested = any(start < i < finish for start, finish, _ in functions)
        local = binding_at(name, i) is not None
        calls.append({'kind': 'call', 'callee': name, 'range': location(i, end),
                      'callee_range': location(i, i + 1), 'free_variables': free_names(i + 2, end - 1),
                      'callee_origin': 'local_declaration' if local else 'external_name',
                      'deferred_function_body': nested,
                      '_start': i, '_end': end})
    handlers = []
    for i, finish, binding_position, body, body_end in handler_scopes:
        binding = spelling[binding_position]
        consumers = []
        for call in calls:
            if not body < call['_start'] < call['_end'] <= body_end:
                continue
            if call['deferred_function_body']:
                continue
            references = [at for at in range(call['_start'] + 2, call['_end'] - 1)
                          if tokens[at][1] == 'identifier' and spelling[at] == binding
                          and spelling[at - 1] not in {'.', '::'}]
            # Nested callbacks/catches and reassignment need their own binding
            # proof. Do not treat same spelling there as this catch variable.
            references = [at for at in references if not any(start < at < end
                          for start, end, _ in functions)
                          and binding_at(binding, at) == binding_position and not written(at)]
            overwritten = any(spelling[at] == binding and spelling[at - 1] not in {'.', '::'}
                              and written(at) and binding_at(binding, at) == binding_position
                              for at in range(body + 1, call['_start']))
            if references and not overwritten:
                consumers.append({**{key: value for key, value in call.items() if not key.startswith('_')},
                                  'binding_references': [location(at, at + 1) for at in references]})
        producers = [{key: value for key, value in call.items() if not key.startswith('_')}
                     for call in calls if i + 1 < call['_start'] < call['_end'] <= finish
                     and not any(start < call['_start'] < end for start, end, _ in functions)]
        for at in range(i + 2, finish):
            if any(start < at < end for start, end, _ in functions):
                continue
            token = spelling[at]
            if token in {'+', '-', '*', '/', '%', '==', '!=', '<', '>', '<=', '>='} and i + 2 < at < finish - 1:
                start, end = expression_start(at - 1), expression_end(at + 1)
                producers.append({'kind': 'binary', 'operator': token, 'range': location(start, end),
                                  'free_variables': free_names(start, end)})
            elif token == '.' and i + 2 < at < finish - 1 and tokens[at + 1][1] == 'identifier' and (
                    at + 2 == finish or spelling[at + 2] != '('):
                start, end = expression_start(at - 1), expression_end(at + 1)
                producers.append({'kind': 'member_access', 'member': spelling[at + 1], 'range': location(start, end),
                                  'free_variables': free_names(start, end)})
            elif token == '[' and at in matching and at > i + 2 and (
                    tokens[at - 1][1] == 'identifier' or spelling[at - 1] in {')', ']'}):
                start, end = expression_start(at - 1), matching[at] + 1
                producers.append({'kind': 'index_access', 'range': location(start, end),
                                  'free_variables': free_names(start, end)})
        if producers and consumers:
            handlers.append({'range': location(i, body_end + 1), 'try_body_range': location(i + 1, finish + 1),
                             'catch_entity': ('embedded_catch', *location(binding_position, binding_position + 1), binding),
                             'catch_binding': binding, 'catch_range': location(body, body_end + 1),
                             'producers': producers, 'consumers': consumers})
    return {'calls': [{key: value for key, value in call.items() if not key.startswith('_')} for call in calls],
            'handlers': handlers, 'issues': [], 'existing_relations': facts, 'syntax': syntax,
            'declarations': [{'name': name, 'range': tokens[position][2:],
                'scope': (0, len(text.encode())) if start < 0 else location(start, end + 1)}
                for name, position, (start, end) in declarations]}


def _unary_contexts(embedded):
    """Immediate external-name calls; no resolution-to-builtin assertion."""
    if embedded['issues']:
        return []
    tokens, matching = embedded['syntax']['tokens'], embedded['syntax']['matching']
    positions = {token[2]: index for index, token in enumerate(tokens)}
    result = []
    for call in embedded['calls']:
        if call['deferred_function_body'] or call['callee_origin'] != 'external_name':
            continue
        first = positions[call['callee_range'][0]]
        opening, closing = first + 1, matching[first + 1]
        if opening + 1 == closing:
            continue
        at, multiple = opening + 1, False
        while at < closing:
            if at in matching:
                at = matching[at] + 1
            else:
                multiple |= tokens[at][0] == ','
                at += 1
        if not multiple:
            result.append({**call, 'hole': (tokens[opening + 1][2], tokens[closing - 1][3]),
                           'context_key': ('unary_external_name', call['callee'], 'arg0')})
    return result


def _input_shape(text, embedded):
    """Only located, unshadowed catch binders are alpha-normalized here."""
    bound = {}
    for number, handler in enumerate(embedded['handlers']):
        bound[tuple(handler['catch_entity'][1:3])] = ('catch_binding', number)
        for consumer in handler['consumers']:
            for reference in consumer['binding_references']:
                bound[tuple(reference)] = ('catch_binding', number)
    return tuple(bound.get((start, end), (kind, word))
                 for word, kind, start, end in embedded['syntax']['tokens'])


def _after_ports(row, slot, before, after, shape):
    """One complete frame, with the edited input's lexical facts recomputed."""
    ports = {name: set(atoms) for name, atoms in row['ports']}
    before_facts = set(before['existing_relations']) | set(_embedded_facets(before['text']))
    after_facts = set(after['existing_relations']) | set(_embedded_facets(after['text']))
    ports[slot].difference_update(('condition', fact) for fact in before_facts)
    ports[slot].update(('condition', fact) for fact in after_facts)
    ports[slot].add(('bound_input_region', shape))
    return tuple((name, tuple(sorted(atoms, key=repr))) for name, atoms in sorted(ports.items()))


def build_bound_region_grafts(programs, analyses, projection, pairs):
    """Append frame relations for supplied actual A+B pairs only.

    Inputs follow the existing projection contract (ports already tuples).
    Output ``pair_relations`` is indexed by the unchanged supplied pair index;
    each row is ``{target, port: 'frame', atom, receipt}``. One atom is a whole
    after frame, with one surviving physical embedded root. Carrier copies and
    alternate donor operands add receipts, not cells. Existing plans/materials
    are untouched. Only primary texts with supported host input syntax are read;
    no source catalog, extra package, task label or model is consulted.
    """
    if projection['lexical_targets']:
        raise ValueError('Bound-region grafts require source-backed public targets')
    unresolved, unknown_keys = [], set()

    def unknown(index, reason, **receipt):
        key = index, reason, repr(receipt)
        if key not in unknown_keys:
            unknown_keys.add(key)
            unresolved.append({'program': programs[index]['id'], 'reason': reason, **receipt})

    cones, input_cache, embedded_cache, host_cache = {}, {}, {}, {}
    receipts = {'literals': [], 'donor_contexts': [], 'host_seams': [], 'after_graphs': []}
    literal_ids, seam_ids, graph_ids, graph_cache = {}, {}, {}, {}
    environments = {}

    def literal_id(index, item):
        key = index, item['literal_range']
        if key not in literal_ids:
            literal_ids[key] = len(receipts['literals'])
            receipts['literals'].append({'program': programs[index]['id'],
                'range': item['literal_range'], 'offset_map': item['offset_map'],
                'decoded_text': item['embedded']['text']})
        return literal_ids[key]

    def cone(index):
        if index not in cones:
            program = programs[index]
            if PurePosixPath(program['path']).suffix not in SUPPORTED_HOSTS:
                unknown(index, 'host_language_not_supported')
                cones[index] = None
            else:
                value = InputCone(program)
                cones[index] = value
                if value.root.has_error:
                    unknown(index, 'host_source_parse_error')
        return cones[index]

    def embedded(text):
        if text not in embedded_cache:
            embedded_cache[text] = {**embedded_connections(text), 'text': text}
        return embedded_cache[text]

    def inputs(index, occurrence):
        key = index, occurrence['api'], tuple(occurrence['range'])
        if key in input_cache:
            return input_cache[key]
        source = cone(index)
        if source is None or source.root.has_error:
            input_cache[key] = []
            return []
        supplied, environment, mutated_input = [], [], False
        for expression in occurrence['input_expressions']:
            if not expression['slot'].startswith('arg'):
                continue
            node = source.at[tuple(expression['range'])]
            before_issues = len(source.issues)
            for leaf, path in source.leaves(node):
                if leaf.type not in STRINGS:
                    environment.extend({'slot': expression['slot'], 'binding_path': tuple(path), **field}
                                       for field in source.fields(leaf))
                    continue
                decoded, mapping, _, reason = _decode_literal(source.raw, leaf, source.suffix)
                if reason:
                    unknown(index, reason, literal_range=span(leaf))
                    continue
                try:
                    value = decoded.decode()
                except UnicodeDecodeError as error:
                    unknown(index, 'decoded_literal_not_utf8', literal_range=span(leaf), detail=str(error))
                    continue
                syntax = embedded(value)
                for issue in syntax['issues']:
                    unknown(index, issue['reason'], literal_range=span(leaf), decoded_range=issue['decoded_range'])
                supplied.append({'api': occurrence['api'], 'slot': expression['slot'],
                    'call_range': tuple(occurrence['range']), 'profile': occurrence['profile'],
                    'literal_range': span(leaf), 'input_range': tuple(expression['range']),
                    'binding_path': tuple(path), 'offset_map': mapping, 'embedded': syntax,
                    'occurrence': occurrence})
            for issue in source.issues[before_issues:]:
                unknown(index, issue['kind'], **{name: value for name, value in issue.items() if name != 'kind'})
                mutated_input |= issue['kind'] in {'input_binding_member_written', 'mutable_literal_source_written'}
        input_cache[key] = [] if mutated_input else supplied
        environments[key] = environment
        return input_cache[key]

    def roots(index):
        if index in host_cache:
            return host_cache[index]
        operations = projection['programs'][index]
        candidates = []
        for occurrence in analyses[index]['occurrences']:
            api = occurrence['api']
            rows = [row for row in operations[api] if row['profile'] == occurrence['profile']
                    and tuple(occurrence['range']) in {tuple(r) for r in row['receipt']['operation_ranges']}]
            public = [(row, target, binding) for row in rows
                      for target, bindings in row['target_bindings'].items() for binding in bindings
                      if binding['basis'] == 'embedded_public_operation']
            if not public:
                continue
            if not occurrence['observations']:
                unknown(index, 'host_observation_boundary_missing', api=api, call_range=tuple(occurrence['range']))
                continue
            literals = inputs(index, occurrence)
            for row, target, binding in public:
                for literal in literals:
                    if (literal['literal_range'] not in {tuple(r) for r in binding['literal_ranges']}
                            or literal['embedded']['issues']):
                        continue
                    in_slot = {item['literal_range'] for item in literals if item['slot'] == literal['slot']}
                    if len(in_slot) != 1:
                        unknown(index, 'host_input_has_multiple_program_literals', api=api,
                                call_range=literal['call_range'], slot=literal['slot'])
                        continue
                    for call in literal['embedded']['calls']:
                        if call['callee'] != target.removeprefix('embedded:'):
                            continue
                        if call['callee_origin'] != 'external_name' or call['deferred_function_body']:
                            unknown(index, 'embedded_public_root_binding_not_external_immediate',
                                    target=target, literal_range=literal['literal_range'], decoded_range=call['range'])
                            continue
                        candidates.append({**literal, 'row': row, 'target': target,
                                           'root': call, 'target_binding': binding})
        # A consumer's recursive copy of an earlier input is not a second
        # physical embedded producer. Keep independent actual carrier calls.
        retained = []
        for item in candidates:
            dependencies = {tuple(provider) for source in item['occurrence']['input_sources']
                            for provider in source['operation_ranges']}
            nested = [other for other in candidates if other['target'] == item['target']
                      and other['literal_range'] == item['literal_range']
                      and (other['api'], *other['call_range']) in dependencies]
            if not nested:
                retained.append(item)
        uses = defaultdict(set)
        for item in retained:
            uses[item['literal_range']].add((item['api'], item['call_range']))
        answer, seen = [], set()
        for item in retained:
            if len(uses[item['literal_range']]) != 1:
                unknown(index, 'literal_has_multiple_independent_carriers', literal_range=item['literal_range'])
                continue
            key = item['target'], item['literal_range'], tuple(item['root']['range']), item['api'], item['call_range']
            if key not in seen:
                answer.append(item)
                seen.add(key)
        host_cache[index] = answer
        return answer

    donor_cache = {}

    def donors(index, api, slot):
        key = index, api, slot
        if key not in donor_cache:
            grouped = {}
            for occurrence in analyses[index]['occurrences']:
                if occurrence['api'] != api:
                    continue
                for literal in inputs(index, occurrence):
                    if literal['slot'] == slot:
                        calls = _unary_contexts(literal['embedded'])
                        if not calls and literal['embedded']['calls']:
                            unknown(index, 'donor_has_no_immediate_unary_context', literal_range=literal['literal_range'])
                        for call in calls:
                            environment = environments[index, api, tuple(occurrence['range'])]
                            providers = [field for field in environment if field['key'] == call['callee']]
                            if providers:
                                unknown(index, 'donor_callee_has_explicit_environment_provider', name=call['callee'],
                                        field_ranges=[field['field_range'] for field in providers])
                                continue
                            group = grouped.setdefault(call['context_key'], {'api': api, 'slot': slot,
                                'program': programs[index]['id'], 'callee': call['callee'], 'proofs': [],
                                'obligations': ['external_callee_resolution_and_environment_compatibility_not_proven'],
                                'callee_origin': 'external_name_in_same_carrier_namespace'})
                            group['proofs'].append({'literal': literal_id(index, literal),
                                'call_range': literal['call_range'], 'input_range': literal['input_range'],
                                'binding_path': literal['binding_path'], 'context_range': call['range'],
                                'hole_range': call['hole'],
                                'other_inputs': [expression for expression in occurrence['input_expressions']
                                                 if expression['slot'].startswith('arg') and expression['slot'] != slot]})
            answer = []
            for group in grouped.values():
                identity = len(receipts['donor_contexts'])
                receipts['donor_contexts'].append(group)
                answer.append(identity)
            donor_cache[key] = answer
        return donor_cache[key]

    pair_relations, source_plans = {}, 0
    for pair_index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        offers = {}
        for host in roots(a):
            if host['api'] not in pair['common']:
                continue
            syntax = host['embedded']
            source = syntax['text'].encode()
            if not syntax['handlers']:
                unknown(a, 'public_root_has_no_supported_bound_handler', literal_range=host['literal_range'],
                        decoded_range=host['root']['range'])
            for handler in syntax['handlers']:
                if not any(tuple(p['range']) == tuple(host['root']['range']) for p in handler['producers']):
                    if any(tuple(c['range']) == tuple(host['root']['range']) for c in handler['consumers']):
                        unknown(a, 'public_root_deleted_by_consumer_graft', target=host['target'],
                                decoded_range=host['root']['range'])
                    continue
                for consumer in handler['consumers']:
                    references = consumer['binding_references']
                    if len(references) != 1:
                        unknown(a, 'host_consumer_not_single_bound_value', decoded_range=consumer['range'])
                        continue
                    matching = next((call for call in _unary_contexts(syntax)
                                     if tuple(call['range']) == tuple(consumer['range'])), None)
                    if matching is None or tuple(matching['hole']) != tuple(references[0]):
                        unknown(a, 'host_consumer_not_unary_bound_value', decoded_range=consumer['range'])
                        continue
                    cut_start, cut_end = consumer['range']
                    # This root is already required to be a retained producer
                    # in the try body, rather than the removed consumer.
                    value = source[slice(*references[0])]
                    root_ordinal = sum(token[2] < host['root']['range'][0] for token in syntax['syntax']['tokens'])
                    seam_key = a, host['target'], host['literal_range'], tuple(host['root']['range']), tuple(consumer['range'])
                    if seam_key not in seam_ids:
                        seam_ids[seam_key] = len(receipts['host_seams'])
                        receipts['host_seams'].append({'program': programs[a]['id'],
                            'carrier': {'api': host['api'], 'slot': host['slot'], 'call_range': host['call_range']},
                            'literal': literal_id(a, host), 'binding_path': host['binding_path'],
                            'seam': {'consumer_range': consumer['range'], 'value_range': references[0],
                                     'catch_entity': handler['catch_entity']},
                            'surviving_root': {'target': host['target'], 'decoded_range': host['root']['range'],
                                               'canonical_ordinal': root_ordinal, 'source_binding': host['target_binding']},
                            'retained_observations': host['occurrence']['observations'],
                            'obligations': ['type_compatibility_not_proven', 'historical_oracle_validity_not_proven'],
                            'execution': 'not_proven'})
                    seam_id = seam_ids[seam_key]
                    for donor_id in donors(b, host['api'], host['slot']):
                        donor = receipts['donor_contexts'][donor_id]
                        callee = donor['callee']
                        shadowed = callee == handler['catch_binding'] or any(
                            declaration['name'] == callee and declaration['range'][0] <= cut_start
                            and declaration['scope'][0] <= cut_start < declaration['scope'][1]
                            for declaration in syntax['declarations'])
                        if shadowed:
                            unknown(a, 'donor_external_name_shadowed_at_host_cut', name=callee,
                                    decoded_range=consumer['range'])
                            continue
                        environment = environments[a, host['api'], host['call_range']]
                        if any(field['key'] == callee for field in environment):
                            unknown(a, 'host_callee_has_explicit_environment_provider', name=callee,
                                    decoded_range=consumer['range'])
                            continue
                        graph_key = seam_id, callee
                        if graph_key not in graph_cache:
                            # Render the proved unary syntax; comments/spacing
                            # from another donor proof are not copied as code.
                            replacement = callee.encode() + b'(' + value + b')'
                            after_text = (source[:cut_start] + replacement + source[cut_end:]).decode()
                            after = embedded(after_text)
                            shape = _input_shape(after_text, after)
                            if shape == _input_shape(syntax['text'], syntax):
                                graph_cache[graph_key] = None
                            else:
                                ports = _after_ports(host['row'], host['slot'], syntax, after, shape)
                                signature = root_ordinal, ports
                                digest = hashlib.sha256(json.dumps(signature, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
                                if digest not in graph_ids:
                                    graph_ids[digest] = len(receipts['after_graphs'])
                                    receipts['after_graphs'].append({'digest': digest, 'canonical_root_ordinal': root_ordinal,
                                        'ports': ports, 'after_literal': after_text,
                                        'status': 'virtual_source_construction_not_new_material_or_execution'})
                                graph_cache[graph_key] = graph_ids[digest]
                        graph_id = graph_cache[graph_key]
                        if graph_id is None:
                            continue
                        atom = 'bound_region_after', receipts['after_graphs'][graph_id]['digest']
                        key = host['target'], atom
                        offer = offers.setdefault(key, {'target': host['target'], 'port': 'frame', 'atom': atom,
                            'receipt': {'basis': 'bound_catch_value_unary_context', 'plans': []}})
                        offer['receipt']['plans'].append({'host_seam': seam_id, 'donor_context': donor_id, 'after_graph': graph_id})
                        source_plans += 1
        if offers:
            pair_relations[pair_index] = list(offers.values())
    return {'pair_relations': pair_relations, 'receipts': receipts, 'unknown': unresolved,
            'summary': {'supplied_pairs': len(pairs), 'pairs_with_grafts': len(pair_relations),
                        'relation_cells': sum(len(rows) for rows in pair_relations.values()),
                        'source_plans': source_plans, 'unresolved': len(unresolved),
                        'budget_unit': 'one_actual_A_plus_at_most_one_B'}}
