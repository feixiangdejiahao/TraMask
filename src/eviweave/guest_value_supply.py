"""Finite syntax and Go result-flow witnesses for previously bound guest inputs."""

import re


NAME = r"[A-Za-z_]\w*"
SCALAR = r"""(?:"[^"\\\n]*"|'[^'\\\n]*'|[0-9]+(?:\.[0-9]+)?|true|false|nil)"""
TOKEN = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`|[A-Za-z_]\w*|[0-9]+(?:\.[0-9]+)?|[^\s]""")


def _tokens(payload):
    return [t for t in TOKEN.findall(payload) if not t.startswith(("//", "/*"))]


def public_raising_calls(issue):
    """Read the exception-producing verb on a public inline unary signature."""
    return set(re.findall(r"`(" + NAME + r")\(" + NAME + r"\)`\s*[-–]\s*(?:throws|raises)\b", issue))


def guest_call(payload, name, argument):
    return _tokens(payload) == [name, "(", argument, ")"] and bool(re.fullmatch(SCALAR, argument))


def handler_supply(binding, raising, callbacks):
    """Check one complete protected expression and its immediately enclosing handler."""
    tokens = _tokens(binding["payload"])
    name = binding["value"]
    keyword = binding["binder"]
    if tokens[:2] != ["try", "{"] or len(tokens) < 12 or not re.fullmatch(NAME, tokens[2]):
        return None
    producer = tokens[2]
    if producer in raising and tokens[3] == "(" and re.fullmatch(SCALAR, tokens[4]) and tokens[5:7] == [")", "}"]:
        actual = tokens[4]
        rest = tokens[7:]
        source = "guest_raising_call"
    elif producer in callbacks and tokens[3:6] == ["(", ")", "}"]:
        actual = callbacks[producer]
        rest = tokens[6:]
        source = "go_callback_panic"
    else:
        return None
    if rest[:2] == [keyword, name]:
        rest = rest[2:]
    elif rest[:4] == [keyword, "(", name, ")"]:
        rest = rest[4:]
    else:
        return None
    if len(rest) > 2 and rest[0] == "is":
        filter_value = rest[1]
        if not all(re.fullmatch(r"""(?:"[^"\\\n]*"|'[^'\\\n]*')""", s) for s in [filter_value, actual]):
            return None
        if filter_value[1:-1] not in actual[1:-1]:
            return None
        rest = rest[2:]
    if rest[-4:-2] == ["finally", "{"] and re.fullmatch(SCALAR, rest[-2]) and rest[-1] == "}":
        rest = rest[:-4]
    if rest == ["{", name, "}"]:
        use = "bare"
    elif (len(rest) == 6 and rest[0] == "{" and re.fullmatch(NAME, rest[1])
          and rest[2:] == ["(", name, ")", "}"]):
        use = rest[1]
    else:
        return None
    return {"source": source, "producer": producer, "actual": actual, "bound": name, "return_use": use}


def _walk(node):
    yield node
    for child in node.named_children:
        yield from _walk(child)


def _text(node):
    return node.text.decode()


def _field(node, name):
    return node.child_by_field_name(name)


def _args(call):
    return _field(call, "arguments").named_children


def _receipt(node):
    return {"range": [node.start_byte, node.end_byte], "text": _text(node)}


def _later_uses(call):
    """Follow an assigned first result inside one statement list until it is overwritten."""
    exprs = call.parent
    if exprs.type != "expression_list" or exprs.named_children != [call]:
        return
    definition = exprs.parent
    if definition.type not in {"short_var_declaration", "assignment_statement"}:
        return
    variable = _field(definition, "left").named_children[0]
    if variable.type != "identifier" or _text(variable) == "_":
        return
    for statement in definition.parent.named_children:
        if statement.start_byte < definition.end_byte:
            continue
        for node in _walk(statement):
            if node.type in {"assignment_statement", "short_var_declaration", "inc_statement", "dec_statement", "var_spec"}:
                lhs = _field(node, "left") or _field(node, "name") or node.named_children[0]
                if any(_text(child) == _text(variable) for child in _walk(lhs)):
                    return
        yield variable, statement
        if statement.type in {"return_statement", "continue_statement", "break_statement"}:
            return


def _same_statement(node):
    """Occurrences evaluated in the statement's current function and scope."""
    yield node
    if node.type not in {"block", "func_literal"}:
        for child in node.named_children:
            yield from _same_statement(child)


class GoGuestResult:
    """Follow direct eval, compile/run and locally returned wrapper results to a value observation."""

    def __init__(self, root, module, *, direct=("Eval",), continuations=None):
        imports = {}
        for declaration in root.named_children:
            if declaration.type == "import_declaration":
                for node in _walk(declaration):
                    if node.type == "import_spec":
                        path = _text(_field(node, "path"))[1:-1]
                        alias = _field(node, "name")
                        imports[_text(alias) if alias else path.split("/")[-1]] = path
        self.modules = imports
        self.module = module
        self.direct = set(direct)
        self.continuations = {"Compile": {"Run"}} if continuations is None else continuations
        self.terminals = self.direct | {n for names in self.continuations.values() for n in names}
        self.helpers = {_text(_field(n, "name")): n for n in root.named_children if n.type == "function_declaration"}
        self.root = root

    def _imported(self, call):
        fun = _field(call, "function")
        if fun.type == "selector_expression":
            return self.modules.get(_text(_field(fun, "operand"))), _text(_field(fun, "field"))
        return None, _text(fun)

    def _first_results(self, call, position, visited):
        module, name = self._imported(call)
        if module == self.module and position == 0:
            if name in self.direct:
                yield call, [_receipt(call)]
            if name in self.continuations:
                for variable, statement in _later_uses(call):
                    for op in _same_statement(statement):
                        if op.type == "call_expression" and self._imported(op) in {(module,n) for n in self.continuations[name]}:
                            if _args(op) and _text(_args(op)[0]) == _text(variable):
                                yield op, [_receipt(call), _receipt(op)]
            return
        fun = _field(call, "function")
        if fun.type != "identifier" or name in visited or name not in self.helpers:
            return
        decl = self.helpers[name]
        params = _field(decl, "parameters").named_children
        if position >= len(params) or any(len(p.named_children) != 2 for p in params):
            return
        param = _text(params[position].named_children[0])
        body = _field(decl, "body")
        for statement in body.named_children[0].named_children:
            if any(n.type in {"assignment_statement", "short_var_declaration"}
                   and any(_text(term) == param for term in _field(n, "left").named_children)
                   for n in _walk(statement)):
                break
            if statement.type not in {"assignment_statement", "short_var_declaration", "return_statement"}:
                continue
            for op in _same_statement(statement):
                if op.type != "call_expression":
                    continue
                for i, arg in enumerate(_args(op)):
                    if _text(arg) != param:
                        continue
                    for result, trace in self._first_results(op, i, visited | {name}):
                        if result.parent.type == "expression_list" and result.parent.parent.type == "return_statement":
                            if result.parent.named_children == [result]:
                                yield call, [*trace, _receipt(result.parent.parent), _receipt(call)]
                        for variable, after in _later_uses(result):
                            if after.type == "return_statement" and after.named_children and _text(after.named_children[0].named_children[0]) == _text(variable):
                                yield call, [*trace, _receipt(after), _receipt(call)]

    def _observer(self, op, value):
        if op.type == "binary_expression" and _text(_field(op, "operator")) in {"==", "!="}:
            return any(_text(_field(op, k)) == value for k in ("left", "right"))
        if op.type != "call_expression":
            return False
        module, name = self._imported(op)
        args = [_text(a) for a in _args(op)]
        if module == "fmt" and name in {"Printf", "Println", "Print"}:
            return value in (args[1:] if name == "Printf" else args)
        if module and module.split("/")[-1] in {"assert", "require"} and name in {"Equal", "EqualValues", "NotEqual"}:
            return value in args[1:3]
        return False

    def observation(self, call, position):
        for value, trace in self._first_results(call, position, set()):
            if value.parent.type == "argument_list" and self._observer(value.parent.parent, _text(value)):
                return [*trace, _receipt(value.parent.parent)]
            for variable, statement in _later_uses(value):
                for op in _same_statement(statement):
                    if self._observer(op, _text(variable)):
                        return [*trace, _receipt(op)]
        return None

    def direct_environment(self, call, position, name):
        return [_receipt(op) for op, _ in self._first_results(call, position, set())
                if self._imported(op) in {(self.module,n) for n in self.terminals}
                and len(_args(op)) > 1 and _text(_args(op)[1]) == name]
