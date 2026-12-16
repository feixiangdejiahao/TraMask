"""Find tests that can check an operation's output against its original input.

A passes an operation's return to a consumer. B uses that same consumer port
and checks the return against a separate expression rooted in the operation's
input. Receipts refer to UTF-8 byte ranges in each recovered primary text.
"""

import ast
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import PurePosixPath

from .python_source_links import _bound_names, _called_imports, _import_bindings


@dataclass(frozen=True)
class _Value:
    definition: ast.AST
    roots: frozenset
    result: ast.Call | None = None
    definitions: tuple = ()


def _slots(call):
    yield from enumerate(call.args)
    for kw in call.keywords:
        yield kw.arg, kw.value


def _shape(node):
    """Keep actual literal context while abstracting the material's local names."""
    if isinstance(node, ast.Name):
        return ('value',)
    if isinstance(node, ast.Constant):
        return ('literal', repr(node.value))
    return (type(node).__name__, *(_shape(c) for c in ast.iter_child_nodes(node)))


def _roots(node, variables, imports):
    """Independent origins survive local aliases, pure syntax and scalar conversions."""
    if isinstance(node, ast.Name):
        value = variables.get(node.id)
        return None if value is None or value.result else value.roots
    if isinstance(node, ast.Constant):
        return frozenset()
    if isinstance(node, ast.Call) and imports.get(node) in _CONVERSIONS and len(node.args) == 1 and not node.keywords:
        return _roots(node.args[0], variables, imports)
    if isinstance(node, (ast.BinOp, ast.UnaryOp, ast.JoinedStr, ast.FormattedValue)):
        inputs = [_roots(c, variables, imports) for c in ast.iter_child_nodes(node)
                  if not isinstance(c, (ast.operator, ast.unaryop))]
        if all(v is not None for v in inputs):
            return frozenset().union(*inputs)
    return None


_CONVERSIONS = {('builtins', name) for name in ('str', 'int', 'float', 'bytes', 'bool')}


def _span_fn(text):
    lines = [0]
    for line in text.splitlines(keepends=True):
        lines.append(lines[-1] + len(line.encode()))

    def span(node):
        return [lines[node.lineno - 1] + node.col_offset, lines[node.end_lineno - 1] + node.end_col_offset]

    return span


def segment_ranges(program, raw):
    """Local byte intervals for the newline-joined source slices."""
    offset = 0
    for lo, hi in program.get("ranges") or ((0, len(raw)),):
        stop = offset + hi - lo
        yield offset, stop
        offset = stop + 1


def _primary_tree(program):
    """Keep method indentation and project any synthetic indentation back out."""
    raw = program["text"].encode()
    line = 1
    statements = []
    for lo, hi in segment_ranges(program, raw):
        part = raw[lo:hi].decode()
        # Some slices start at the first decorator token rather than the
        # beginning of its line. Python requires the same indentation on the
        # decorators and their declaration. Only that first prefix is missing.
        prefix = ""
        if part.startswith("@") and (decl := re.search(
            r"(?m)^([ \t]*)(?:class|(?:async[ \t]+)?def)[ \t]+", part
        )):
            prefix = decl[1]
        first = next(
            (s for s in part.splitlines() if s.strip() and not s.lstrip().startswith("#")),
            "",
        )
        indented = bool(prefix) or first.startswith((" ", "\t"))
        try:
            tree = ast.parse(("if True:\n" if indented else "") + prefix + part)
        except SyntaxError as error:
            if error.lineno is not None:
                error.lineno += line - 1 - indented
            raise
        if prefix:
            for node in ast.walk(tree):
                if getattr(node, "lineno", None) == 2:
                    node.col_offset -= len(prefix)
                if getattr(node, "end_lineno", None) == 2:
                    node.end_col_offset -= len(prefix)
        ast.increment_lineno(tree, line - 1 - indented)
        statements.extend(tree.body[0].body if indented else tree.body)
        line += part.count("\n") + 1
    return ast.Module(statements, [])


def _definitions(expr, variables):
    return tuple(dict.fromkeys(stmt for node in ast.walk(expr) if isinstance(node, ast.Name)
                               and node.id in variables for stmt in variables[node.id].definitions))


def _routes(program, tree):
    text = program['text']
    span = _span_fn(text)
    def import_target(node):
        if isinstance(node, ast.ImportFrom) and node.level:
            base = PurePosixPath(program['path']).parents[node.level - 1]
            return _import_bindings(node, (str(base), node.module or ''))
        return _import_bindings(node)

    imports = {call: target for call, target in _called_imports(tree, import_target,
               builtin_names={name for _, name in _CONVERSIONS}) if '*' not in target}
    if not any(target not in _CONVERSIONS for target in imports.values()):
        return
    if program['kind'] == 'direct_script' or program['name'] == '<program>':
        scopes = [(tree.body, {})]
    else:
        scopes = [(fn.body, {arg.arg: _Value(arg, frozenset({arg})) for arg in (
            *fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs, fn.args.vararg, fn.args.kwarg) if arg is not None})
                  for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and fn.name == program['name'].rsplit('::', 1)[-1].rsplit('.', 1)[-1]]
        if len(scopes) != 1:
            return

    def block(body, variables):
        # Events and checks belong to one straight-line region.
        events, equalities, references = {}, defaultdict(list), defaultdict(list)
        for stmt in body:
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                local = dict(variables)
                for item in stmt.items:
                    if isinstance(item.optional_vars, ast.Name):
                        var = item.optional_vars
                        local[var.id] = _Value(var, frozenset({var}))
                yield from block(stmt.body, local)
            if isinstance(stmt, ast.Assert):
                test = stmt.test
                if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
                    for left, right in ((test.left, test.comparators[0]), (test.comparators[0], test.left)):
                        saved = variables.get(left.id) if isinstance(left, ast.Name) else None
                        if saved is None or saved.result not in events:
                            continue
                        other = variables.get(right.id) if isinstance(right, ast.Name) else None
                        if other and other.result in events:
                            equalities[saved.result].append((other.result, test))
                        else:
                            origins = _roots(right, variables, imports)
                            if origins:
                                references[saved.result].append((origins, right, test, _definitions(right, variables)))
                continue
            if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for name in _bound_names(stmt):
                    variables.pop(name, None)
                continue
            if not isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Expr)):
                events.clear()
                equalities.clear()
                references.clear()
                for name in _bound_names(stmt):
                    variables.pop(name, None)
                continue

            value = stmt.value
            if value is None:
                continue
            if isinstance(value, ast.Call) and value in imports and imports[value] not in _CONVERSIONS:
                for port, arg in _slots(value):
                    src = variables.get(arg.id) if isinstance(arg, ast.Name) else None
                    if src is None or src.result not in events:
                        continue
                    terminal = src.result
                    same_value = {terminal: []}
                    pending = deque([terminal])
                    while pending:
                        current = pending.popleft()
                        for other, check in equalities[current]:
                            if other not in same_value:
                                same_value[other] = [*same_value[current], check]
                                pending.append(other)
                    receiver, last, _ = events[terminal]
                    for first, (obj, signature, inputs) in events.items():
                        if obj != receiver or span(first)[0] > span(terminal)[0]:
                            continue
                        for slot, expr, defs, shape, steps in inputs:
                            key = (signature, slot, last, imports[value], port)
                            independent = []
                            if first in same_value:
                                for result, checks in same_value.items():
                                    for roots, original, comparison, ref_steps in references[result]:
                                        common = defs & roots
                                        if common:
                                            independent.append({
                                                'reference': span(original), 'comparison': span(comparison),
                                                'reference_roots': sorted(span(n) for n in common),
                                                'reference_definitions': [span(n) for n in ref_steps],
                                                'output_equalities': [span(c) for c in same_value[first]],
                                                'comparison_equalities': [span(c) for c in checks]})
                            yield key, shape, {'input': span(expr), 'input_shape': shape,
                                               'input_definitions': [span(n) for n in steps],
                                               'receiver_definition': span(receiver), 'first': span(first),
                                               'terminal': span(terminal), 'consumer': span(value),
                                               'consumed_argument': span(arg), 'independent': independent}

            target = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                target = stmt.targets[0]
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                target = stmt.target
            if target is None:
                for name in _bound_names(stmt):
                    variables.pop(name, None)
                continue
            steps = (*_definitions(value, variables), stmt)
            if isinstance(value, ast.Name) and value.id in variables:
                source = variables[value.id]
                assigned = _Value(source.definition, source.roots, source.result, steps)
            else:
                origins = _roots(value, variables, imports)
                assigned = _Value(target, frozenset({target}) if origins is None else origins | {target},
                                  definitions=steps)
            if (isinstance(value, ast.Call) and value not in imports
                    and isinstance(value.func, ast.Attribute) and isinstance(value.func.value, ast.Name)
                    and value.func.value.id in variables and all(i is not None and not isinstance(arg, ast.Starred)
                                                                for i, arg in _slots(value))):
                receiver = variables[value.func.value.id].definition
                fixed = tuple((i, repr(arg.value)) for i, arg in _slots(value) if isinstance(arg, ast.Constant))
                inputs = [(i, arg, _roots(arg, variables, imports) or frozenset(), _shape(arg),
                           _definitions(arg, variables))
                          for i, arg in _slots(value) if not isinstance(arg, ast.Constant)]
                events[value] = (receiver, (value.func.attr, fixed), inputs)
                assigned = _Value(target, frozenset(), value, steps)
            variables[target.id] = assigned

    for body, inputs in scopes:
        yield from block(body, inputs)


def reference_observation_pairs(programs, eligible_ids):
    """Return all distinct A+B nominations and parse failures, given admitted material IDs."""
    pool = [p for p in programs if p['path'].endswith('.py')
            and p['kind'] in {'direct_script', 'formal_test', 'repository_test'}]
    if not any(p['id'] in eligible_ids for p in pool):
        return [], []
    hosts, donors, unresolved = defaultdict(list), defaultdict(list), []
    ordered = sorted(pool, key=lambda p: p['id'] not in eligible_ids)
    for program in ordered:
        identity = program['id']
        if identity not in eligible_ids and (not hosts or 'assert' not in program['text']):
            continue
        try:
            tree = _primary_tree(program)
        except SyntaxError as exc:
            unresolved.append({'program': identity, 'reason': 'primary_python_syntax_error', 'line': exc.lineno})
            continue
        for key, shape, receipt in _routes(program, tree):
            if receipt['independent']:
                donors[key].append((identity, shape, receipt))
            elif identity in eligible_ids:
                hosts[key].append((identity, shape, receipt))
    pairs = defaultdict(list)
    for key in hosts.keys() & donors.keys():
        first, slot, terminal, consumer, port = key
        for a, variant, host in hosts[key]:
            for b, ordinary, donor in donors[key]:
                if a == b or variant == ordinary:
                    continue
                pairs[a, b].append({'first_method': first, 'input_slot': slot, 'terminal_method': terminal,
                                    'consumer': consumer, 'consumer_slot': port,
                                    'A_path': host, 'B_path': donor})
    offers = [{'A': a, 'B': b, 'relations': sorted(rows, key=lambda r: (
        r['A_path']['first'], r['B_path']['first'], r['A_path']['consumer'], r['B_path']['consumer'],
        str(r['input_slot']), str(r['consumer_slot'])))} for (a, b), rows in sorted(pairs.items())]
    return offers, unresolved
