"""Lexical variable identities for source-backed program profiles.

Keys describe source bindings, not runtime values. Unknown free names share a
file key. Variables and constants become visible after their spec; local type names
are visible in their own definitions. No control-flow inference is performed.
"""

from collections import defaultdict


FUNCTIONS = {"function_declaration", "method_declaration", "func_literal"}
IMPLICIT = {"if_statement", "for_statement", "expression_switch_statement",
            "type_switch_statement", "select_statement"}
CASES = {"expression_case", "type_case", "communication_case", "default_case"}
SCOPES = FUNCTIONS | IMPLICIT | CASES


class GoBindings:
    """Resolve ``key(name, node, declaration=False)`` in this exact parsed tree.

    A key is ``(scope_type, start_byte, end_byte, name)``. Pass a declaration
    or its LHS node with ``declaration=True`` to identify its binding before
    it becomes visible. Plain assignment uses the default lookup. Function
    parameters, receivers, named results and outermost body locals share one
    scope. A type-switch guard declares its alias separately in each case;
    use that case node for a declaration lookup of the alias.
    """

    def __init__(self, raw, root):
        self.file = (root.type, root.start_byte, root.end_byte)
        self._scope, self._parents = {}, {self.file: None}
        self._declared = defaultdict(dict)

        def names(node):
            return [node] if node.type == "identifier" else [
                child for child in node.named_children if child.type == "identifier"]

        def declare(scope, nodes, visible):
            for node in nodes:
                name = raw[node.start_byte:node.end_byte].decode()
                if name != "_":
                    self._declared[scope].setdefault(name, visible)

        def walk(node, scope):
            type_parameters = node.child_by_field_name("type_parameters")
            if node.type in {"type_spec", "type_alias"} and type_parameters is not None:
                # The declared type belongs to the outer scope; its parameters
                # belong only to its own parameter list and definition.
                name = node.child_by_field_name("name")
                declare(scope, [name], root.start_byte if scope == self.file else name.start_byte)
                owner = (node.type, node.start_byte, node.end_byte)
                self._parents[owner], self._scope[node.id] = scope, scope
                for parameter in type_parameters.named_children:
                    declare(owner, parameter.children_by_field_name("name"), type_parameters.start_byte)
                for child in node.named_children:
                    walk(child, scope if child == name else owner)
                return
            function_body = (node.type == "block" and node.parent.type in FUNCTIONS
                             and node == node.parent.child_by_field_name("body"))
            if node.type in SCOPES or (node.type == "block" and not function_body):
                owner = (node.type, node.start_byte, node.end_byte)
                self._parents[owner], scope = scope, owner
            self._scope[node.id] = scope
            if node.type in FUNCTIONS:
                body = node.child_by_field_name("body")
                if type_parameters is not None:
                    for parameter in type_parameters.named_children:
                        declare(scope, parameter.children_by_field_name("name"), type_parameters.start_byte)
                for field in ("receiver", "parameters", "result"):
                    parameters = node.child_by_field_name(field)
                    if parameters is not None and parameters.type == "parameter_list":
                        for parameter in parameters.named_children:
                            if parameter.type == "comment":
                                continue
                            declare(scope, parameter.children_by_field_name("name"),
                                    node.end_byte if body is None else body.start_byte)
                            if field == "receiver":
                                kind = parameter.child_by_field_name("type")
                                while kind.type == "pointer_type":
                                    kind = kind.named_children[0]
                                arguments = kind.child_by_field_name("type_arguments")
                                if arguments is not None:
                                    # Generic receiver arguments declare method
                                    # type parameters; no type substitution is inferred.
                                    for argument in arguments.named_children:
                                        if (argument.type == "type_elem" and len(argument.named_children) == 1
                                                and argument.named_children[0].type == "type_identifier"):
                                            declare(scope, argument.named_children, parameters.start_byte)
            elif node.type in {"var_spec", "const_spec"}:
                declare(scope, node.children_by_field_name("name"),
                        root.start_byte if scope == self.file else node.end_byte)
            elif node.type in {"type_spec", "type_alias"}:
                name = node.child_by_field_name("name")
                declare(scope, [name], root.start_byte if scope == self.file else name.start_byte)
            elif node.type == "short_var_declaration" or (
                    node.type in {"range_clause", "receive_statement"}
                    and any(child.type == ":=" for child in node.children)):
                declare(scope, names(node.child_by_field_name("left")), node.end_byte)
            elif node.type == "type_switch_statement":
                alias = node.child_by_field_name("alias")
                if alias is not None:
                    for case in node.named_children:
                        if case.type in CASES:
                            owner = (case.type, case.start_byte, case.end_byte)
                            start = next(child.end_byte for child in case.children if child.type == ":")
                            declare(owner, names(alias), start)
            for child in node.named_children:
                walk(child, scope)

        walk(root, self.file)

    def key(self, name, node, *, declaration=False):
        scope = self._scope[node.id]
        if declaration:
            return (*scope, name)
        while scope is not None:
            visible = self._declared[scope].get(name)
            if visible is not None and visible <= node.start_byte:
                return (*scope, name)
            scope = self._parents[scope]
        return (*self.file, name)


class JavaScriptBindings:
    """Lexical JS/TS variable keys; operation traversal still owns its scopes.

    ``var`` uses its enclosing function/file. ``let`` and ``const`` use the
    surrounding block/loop. Declarations block outer lookup throughout their
    scope, including the temporal dead zone; providers remain source ordered.
    """

    FUNCTIONS = {"function_declaration", "generator_function_declaration",
                 "function_expression", "generator_function", "arrow_function",
                 "method_definition"}
    BLOCKS = {"statement_block", "for_statement", "for_in_statement",
              "switch_body", "catch_clause"}

    def __init__(self, raw, root):
        self.raw = raw
        self.file = (root.type, root.start_byte, root.end_byte)
        self._scope, self._parents = {}, {self.file: None}
        self._declared, self._declaration_scope = defaultdict(set), {}

        def names(node):
            result, pending = [], [] if node is None else [node]
            while pending:
                current = pending.pop()
                if current.type in {"identifier", "shorthand_property_identifier_pattern"}:
                    result.append(raw[current.start_byte:current.end_byte].decode())
                elif current.type in {"pair_pattern", "assignment_pattern", "object_assignment_pattern"}:
                    value = current.child_by_field_name("value") or current.child_by_field_name("left")
                    if value is not None:
                        pending.append(value)
                elif current.type in {"required_parameter", "optional_parameter"}:
                    pattern = current.child_by_field_name("pattern")
                    if pattern is not None:
                        pending.append(pattern)
                else:
                    pending.extend(reversed(current.named_children))
            return result

        pending = [(root, self.file, self.file)]
        while pending:
            node, scope, function = pending.pop()
            if node.type in {"function_declaration", "generator_function_declaration", "class_declaration"}:
                name = node.child_by_field_name("name")
                if name is not None:
                    # The grammar used for JS/TS names classes with a
                    # type_identifier, which also declares a runtime value.
                    self._declared[scope].add(raw[name.start_byte:name.end_byte].decode())
            function_body = (node.type == "statement_block" and node.parent.type in self.FUNCTIONS
                             and node == node.parent.child_by_field_name("body"))
            if node.type in self.FUNCTIONS or node.type in self.BLOCKS and not function_body:
                owner = (node.type, node.start_byte, node.end_byte)
                self._parents[owner], scope = scope, owner
            if node.type in self.FUNCTIONS:
                function = scope
                parameters = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
                self._declared[scope].update(names(parameters))
                if node.type in {"function_expression", "generator_function"}:
                    self._declared[scope].update(names(node.child_by_field_name("name")))
            self._scope[node.id] = scope
            if node.type == "variable_declarator":
                owner = function if node.parent.type == "variable_declaration" else scope
                self._declaration_scope[node.id] = owner
                self._declared[owner].update(names(node.child_by_field_name("name")))
            if node.type == "for_in_statement":
                # JS for-in/of declarations do not have a variable_declarator.
                kind = node.child_by_field_name("kind")
                if kind is not None:
                    owner = function if raw[kind.start_byte:kind.end_byte] == b"var" else scope
                    self._declaration_scope[node.id] = owner
                    self._declared[owner].update(names(node.child_by_field_name("left")))
            if node.type == "catch_clause":
                self._declared[scope].update(names(node.child_by_field_name("parameter")))
            if node.named_child_count:
                for child in reversed(node.named_children):
                    pending.append((child, scope, function))

    def key(self, name, node, *, declaration=False):
        scope = self._declaration_scope.get(node.id, self._scope[node.id]) if declaration else self._scope[node.id]
        if declaration:
            return (*scope, name)
        while scope is not None:
            if name in self._declared[scope]:
                return (*scope, name)
            scope = self._parents[scope]
        return (*self.file, name)

    def bound(self, name, node):
        """Include file-local declarations when distinguishing native globals."""
        return name in self._declared[self.key(name, node)[:-1]]

    def written_keys(self, pattern):
        """Variable write targets, excluding member bases, keys and default RHSs."""
        if pattern.type in {'identifier', 'shorthand_property_identifier_pattern'}:
            return [self.key(self.raw[pattern.start_byte:pattern.end_byte].decode(), pattern)]
        if pattern.type == 'pair_pattern':
            return self.written_keys(pattern.child_by_field_name('value'))
        if pattern.type in {'assignment_pattern', 'object_assignment_pattern'}:
            return self.written_keys(pattern.child_by_field_name('left'))
        if pattern.type in {'array_pattern', 'object_pattern', 'rest_pattern', 'parenthesized_expression'}:
            return [key for child in pattern.named_children if child.type != 'comment'
                    for key in self.written_keys(child)]
        return []  # Assigning an object's property does not rebind the object.
