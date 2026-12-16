"""Exclude provably unreachable byte intervals in a validation fragment.

The same walk as local definition tracking visits each live subtree. Uncertain
predicates keep both arms. Jumps stop their suite, not its enclosing function,
loop or exception handler. Node identities and original byte offsets survive.
"""

import operator
from bisect import bisect_right

_COMPREHENSIONS = {
    "list_comprehension",
    "set_comprehension",
    "dictionary_comprehension",
    "generator_expression",
}
_CONTROLS = {
    *_COMPREHENSIONS,
    "module",
    "program",
    "block",
    "statement_block",
    "if_statement",
    "elif_clause",
    "while_statement",
    "for_statement",
    "ternary_expression",
    "conditional_expression",
    "binary_expression",
    "boolean_operator",
}

_STOPS = {b"and": False, b"or": True, b"&&": False, b"||": True}
_CONTAINERS = {"list", "tuple", "dictionary", "set"}
_COMPARISONS = {
    b"==": operator.eq,
    b"!=": operator.ne,
    b"<": operator.lt,
    b"<=": operator.le,
    b">": operator.gt,
    b">=": operator.ge,
}


def _ungroup(node):
    while node and node.type == "parenthesized_expression":
        parts = [n for n in node.named_children if n.type != "comment"]
        if len(parts) != 1:
            break
        node = parts[0]
    return node


def _number(node):
    """Read a Python numeric token, never an arbitrary source expression."""
    node = _ungroup(node)
    if node.type in {"false", "true"}:
        return node.type == "true"
    if node.type == "unary_operator":
        sign = node.child_by_field_name("operator").text
        if sign in {b"-", b"+"}:
            value = _number(node.child_by_field_name("argument"))
            if value is not None:
                return -value if sign == b"-" else value
    try:
        if node.type == "integer":
            return int(node.text, 0)
        if node.type == "float":
            return float(node.text)
    except ValueError:
        # The grammar also labels imaginary literals as integer or float.
        return None


def _truth(test):
    """Literal truth, with no evaluation of names or user-defined operators."""
    test = _ungroup(test)
    if test is None or test.has_error:
        return None
    if test.type == "true":
        return True
    if test.type in {"false", "none", "null"}:
        return False
    if test.type in _CONTAINERS:
        items = [n for n in test.named_children if n.type != "comment"]
        if not items:
            return False
        if any(n.type not in {"list_splat", "dictionary_splat"} for n in items):
            return True
    if test.type in {"array", "object"}:
        # JavaScript arrays and objects are truthy even when empty.
        return True
    if (
        test.type in {"integer", "float", "unary_operator"}
        and (value := _number(test)) is not None
    ):
        return bool(value)
    if test.type == "comparison_operator":
        operands = [n for n in test.named_children if n.type != "comment"]
        if len(operands) == 2:
            op = test.child_by_field_name("operators").text
            compare = _COMPARISONS.get(op)
            a, b = map(_number, operands)
            if (
                op in {b"is", b"is not"}
                and "none" in {n.type for n in operands}
                and (a is not None or b is not None)
            ):
                return op == b"is not"
            if compare and a is not None and b is not None:
                return compare(a, b)
    if test.type == "number":
        if test.text in {b"0", b"0.0", b"0n"}:
            return False
        if test.text.isdigit():
            return bool(test.text.strip(b"0"))
    if test.type == "string":
        opening = test.children[0].text.lower()
        if b"f" in opening or b"t" in opening:
            return None
        quotes = opening.lstrip(b"rub")
        content = test.text[len(opening) : -len(quotes)]
        if b"r" in opening:
            return bool(content)
        content = content.replace(b"\\\n", b"").replace(b"\\\r\n", b"")
        if b"\\" not in content:
            return bool(content)
    if test.type in {"binary_expression", "boolean_operator"}:
        operator = test.child_by_field_name("operator")
        if operator and operator.text in _STOPS:
            stop = _STOPS[operator.text]
            left = _truth(test.child_by_field_name("left"))
            if left is stop:
                return stop
            right = _truth(test.child_by_field_name("right"))
            if left is not None or right is stop:
                return right
    if test.type == "not_operator" or (
        test.type == "unary_expression" and test.children[0].type == "!"
    ):
        truth = _truth(test.child_by_field_name("argument"))
        if truth is not None:
            return not truth


def _empty_iterable(loop):
    seq = _ungroup(loop.child_by_field_name("right"))
    return seq and seq.type in {*_CONTAINERS, "string"} and _truth(seq) is False


def _exits(node):
    if node.type in {
        "return_statement",
        "raise_statement",
        "throw_statement",
        "break_statement",
        "continue_statement",
    }:
        return True
    if node.type in {"block", "statement_block", "else_clause"}:
        return any(_exits(stmt) for stmt in node.named_children)
    if node.type == "if_statement" and not node.has_error:
        for branch in (node, *node.children_by_field_name("alternative")):
            if branch.type == "else_clause":
                return _exits(branch)
            test = _truth(branch.child_by_field_name("condition"))
            if test is not False and not _exits(
                branch.child_by_field_name("consequence")
            ):
                return False
            if test is True:
                return True
    return False


def _skipped(node, children, breaks):
    if node.type in {"module", "program", "block", "statement_block"}:
        closed_until = -1
        for stmt in children:
            if stmt.end_byte <= closed_until:
                # JS function declarations are hoisted and may be called
                # before their position in the statement sequence.
                if stmt.type not in {
                    "function_declaration",
                    "generator_function_declaration",
                }:
                    yield stmt
            elif _exits(stmt):
                # Adjoining slices can put an indented test inside an
                # unrelated helper. Its return cannot terminate another slice.
                i = bisect_right(breaks, stmt.start_byte)
                closed_until = breaks[i] if i < len(breaks) else node.end_byte
    elif breaks and bisect_right(breaks, node.start_byte) != bisect_right(
        breaks, node.end_byte - 1
    ):
        return
    elif node.type in {"if_statement", "elif_clause", "ternary_expression"}:
        test = _truth(node.child_by_field_name("condition"))
        if test is False:
            yield node.child_by_field_name("consequence")
        elif test is True:
            yield from node.children_by_field_name("alternative")
        if test is not True and node.type == "if_statement":
            # Python chains elif clauses as siblings.
            closed = False
            for alt in node.children_by_field_name("alternative"):
                if closed:
                    yield alt
                elif _truth(alt.child_by_field_name("condition")) is True:
                    closed = True
    elif node.type == "conditional_expression":
        parts = [n for n in children if n.type != "comment"]
        if len(parts) == 3:
            yes, condition, no = parts
            test = _truth(condition)
            if test is not None:
                yield no if test else yes
    elif node.type in {"while_statement", "for_statement"}:
        if _truth(node.child_by_field_name("condition")) is False or _empty_iterable(
            node
        ):
            yield node.child_by_field_name("body")
            if increment := node.child_by_field_name("increment"):
                yield increment
    elif node.type in _COMPREHENSIONS:
        # The expression comes first in the source but runs after every clause.
        for i, clause in enumerate(children):
            if (clause.type == "for_in_clause" and _empty_iterable(clause)) or (
                clause.type == "if_clause" and _truth(clause.named_child(0)) is False
            ):
                yield node.child_by_field_name("body")
                yield from children[i + 1 :]
                return
    elif node.type in {"binary_expression", "boolean_operator"}:
        operator = node.child_by_field_name("operator")
        if operator and operator.text in _STOPS:
            truth = _truth(node.child_by_field_name("left"))
            if truth is _STOPS[operator.text]:
                yield node.child_by_field_name("right")


def live_children(node, excluded, breaks):
    children = node.named_children
    if node.type not in _CONTROLS or node.has_error:
        return children
    dead = set(_skipped(node, children, breaks))
    if not dead:
        return children
    excluded.extend(item.byte_range for item in dead)
    return [n for n in children if n not in dead]


def reachable_span(excluded, span):
    """The disjoint excluded intervals are sorted by their start position."""
    i = bisect_right(excluded, span[0], key=lambda interval: interval[0])
    return not i or span[1] > excluded[i - 1][1]
