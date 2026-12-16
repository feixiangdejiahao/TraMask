"""Agent validation carriers, identified before searching for other materials."""
from collections import defaultdict
from difflib import SequenceMatcher
import ast
import hashlib
from pathlib import Path, PurePosixPath
import re

from .anchors import SUFFIXES, changed_lines, parse_source
from .artifacts import read_json, read_manifest
from .blobs import BlobStore
from .history import materials_from_manifest
from .invocations import commands
from .shell import inline_sources, interpreter_entry, resolve_path
from .source_text import decode_material
from .test_units import discover
from .trajectory import TrajectoryGraph, SOURCE_USES


def recorded_source_excerpts(materials):
    """Read-only source printed in observations remains an indexable material."""
    patterns = [('.go', r'(?m)^\s*(?:\d+[:\-]\s*)?(?:package\s+\w+|func\s+(?:\(|\w))'),
                ('.rs', r'(?m)^\s*(?:\d+[:\-]\s*)?(?:(?:pub(?:\([^)]*\))?\s+)?fn\s+\w+|impl\s+)'),
                ('.py', r'(?m)^\s*(?:\d+[:\-]\s*)?(?:async\s+)?def\s+\w+|^\s*class\s+\w+[^\n]*:'),
                ('.ts', r'(?m)^\s*(?:\d+[:\-]\s*)?(?:export\s+)?(?:function\s+\w+|interface\s+\w+|class\s+\w+[^\n]*\{|type\s+\w+\s*=)')]
    result = []
    for material in materials:
        if material['kind'] != 'output' or material['text'] is None or material['action_id'] is None:
            continue
        for suffix, pattern in patterns:
            if re.search(pattern, material['text']):
                identity = material['source']
                result.append({'id': identity, 'path': '<' + material['origin'] + '-source-output:' +
                               material['action_id'] + '>' + suffix,
                               'raw': material['text'].encode(), 'kind': 'recorded_source_excerpt',
                               'origin': {'source': identity},
                               'context': {'action': material['action_id'], 'basis': material['origin'] + '_source_excerpt'},
                               'authored': False, 'initial': None, 'creator': None,
                               'creators': [material['action_id']], 'writes_code': False,
                               'consumed_actions': []})
                break
    return result


def changed_ranges(before, after):
    """Changed UTF-8 byte ranges; unchanged tests in a rewritten file stay stock."""
    if before is None:
        return [(0, len(after))]
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    offsets = [0]
    for line in new:
        offsets.append(offsets[-1] + len(line))
    return [(offsets[b], offsets[d]) for kind, _, _, b, d in
            SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes() if kind != 'equal']


def _intersects(start, end, changes):
    return any(a < end and start < b or a == b and start <= a < end for a, b in changes)


_EDITOR_CALLS = {'open', 'write', 'writelines', 'read', 'readlines', 'read_text', 'write_text', 'read_bytes', 'write_bytes',
                 'Path', 'replace', 'split', 'splitlines', 'join', 'strip', 'rstrip',
                 'lstrip', 'startswith', 'endswith', 'find', 'rfind', 'index', 'count', 'print', 'range', 'len',
                 'enumerate', 'str', 'int', 'list', 'set', 'dict', 'append', 'extend',
                 'mkdir', 'unlink', 'rename', 'remove', 'exists', 'is_file', 'encode', 'decode'}


def _python_edit_guards(tree):
    """Recognize local text guards before that text is edited or previewed.

    Local assignments, finite literal loops, line-building loops and
    ``with open(...)`` aliases retain text origins. Source-text guards may own an edit branch; those
    possible writes classify an editor, never establish that a branch ran.
    A direct print of the transformed text is an edit preview, including for
    documentation and configuration files; printing unmodified text is not.
    Direct calls to local helpers carry parameter and global text origins.
    Assertions after a write to their own source and unresolved origins keep
    the program eligible as a possible validation program.
    """
    paths, origins, edited, bindings, guard_values, literals = {}, {}, {}, {}, {}, {}
    unknown = object()
    guards, writes, previews = [], [], []
    local_functions, active_functions = {}, set()
    position = 0
    regex_functions = {'compile', 'sub', 'subn', 'search', 'match', 'fullmatch',
                       'findall', 'finditer', 'split', 'escape'}

    def regex_binding(node):
        if isinstance(node, ast.Name):
            return bindings.get(node.id)
        if isinstance(node, ast.Attribute):
            receiver = regex_binding(node.value)
            if receiver == ('re_module',) and node.attr in regex_functions:
                return ('re_function', node.attr)
            if receiver == ('re_pattern',) and node.attr in regex_functions - {'compile', 'escape'}:
                return ('pattern_function', node.attr)
        if isinstance(node, ast.Call) and regex_binding(node.func) == ('re_function', 'compile'):
            return ('re_pattern',)
        return None

    def editor_calls(node):
        for call in (child for child in ast.walk(node) if isinstance(child, ast.Call)):
            # A finite literal iteration is exact only while its containers
            # remain unchanged, including through another bound name/helper.
            if (isinstance(call.func, ast.Attribute) and isinstance(literal_value(call.func.value), list)
                    and not text_origins(call)):
                return False
            # Iteration and scalar reductions can locate source edit ranges.
            # Only an unshadowed builtin has this role, never object.next()
            # or a project function imported under the same spelling.
            if isinstance(call.func, ast.Name) and call.func.id in {
                    'next', 'iter', 'reversed', 'sorted', 'min', 'max', 'sum', 'any', 'all'}:
                if call.func.id in bindings:
                    return False
                if (call.func.id in {'sorted', 'min', 'max'}
                        and any(keyword.arg == 'key' for keyword in call.keywords)
                        or call.func.id == 'iter' and len(call.args) == 2):
                    # These forms invoke an explicit callback implicitly.
                    # It may validate project behavior rather than edit text.
                    return False
                continue
            binding = regex_binding(call.func)
            if binding in local_functions:
                # Direct local-helper statements are handled by visit. In an
                # expression or loop control, a shadowed whitelist spelling
                # does not establish the builtin editor operation.
                return False
            if binding is not None and binding[0] in {'re_function', 'pattern_function'}:
                continue
            name = call.func.id if isinstance(call.func, ast.Name) else (
                call.func.attr if isinstance(call.func, ast.Attribute) else None)
            if name not in _EDITOR_CALLS:
                return False
        return True

    def literal_value(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return literals.get(node.id, unknown) if not origins.get(node.id) else unknown
        if isinstance(node, (ast.Tuple, ast.List)):
            values = [literal_value(value) for value in node.elts]
            if any(value is unknown for value in values):
                return unknown
            return tuple(values) if isinstance(node, ast.Tuple) else values
        if isinstance(node, ast.JoinedStr):
            pieces = []
            for piece in node.values:
                if isinstance(piece, ast.Constant):
                    pieces.append(piece.value)
                elif isinstance(piece, ast.FormattedValue) and piece.format_spec is None:
                    value = literal_value(piece.value)
                    if value is unknown:
                        return unknown
                    pieces.append({-1: str, 115: str, 114: repr, 97: ascii}[piece.conversion](value))
                else:
                    return unknown
            return ''.join(pieces)
        return unknown

    def path_value(node):
        value = literal_value(node)
        if isinstance(value, str):
            return value
        if isinstance(node, ast.Name):
            return paths.get(node.id)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {'Path', 'open'}:
            return path_value(node.args[0]) if node.args else None
        return None

    def text_origins(node):
        result = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                result.update(origins.get(child.id, ()))
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and child.func.attr in {'read', 'readlines', 'read_text', 'read_bytes'}):
                path = path_value(child.func.value)
                if path is not None:
                    result.add(path)
        return result

    def guard_origins(node):
        return text_origins(node) | {path for child in ast.walk(node)
                                     if isinstance(child, ast.Name)
                                     for path in guard_values.get(child.id, ())}

    def scalar_result(node):
        if isinstance(node, (ast.Compare, ast.BoolOp)):
            return True
        if isinstance(node, ast.Call):
            return (isinstance(node.func, ast.Name) and node.func.id in {'len', 'int'}
                    or isinstance(node.func, ast.Attribute) and node.func.attr in {
                        'find', 'rfind', 'index', 'count', 'startswith', 'endswith', 'exists', 'is_file'})
        return False

    def text_edits(node):
        result = {path for child in ast.walk(node) if isinstance(child, ast.Name)
                  for path in edited.get(child.id, ())}
        for child in ast.walk(node):
            if (isinstance(child, (ast.Subscript, ast.ListComp)) or isinstance(child, ast.BinOp) and isinstance(child.op, ast.Add)
                    or isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and child.func.attr == 'replace'
                    or isinstance(child, ast.Call) and regex_binding(child.func) in {
                        ('re_function', 'sub'), ('re_function', 'subn'),
                        ('pattern_function', 'sub'), ('pattern_function', 'subn')}):
                result.update(text_origins(child))
        return result

    def bind(target, path, reads, changes, binding=None, scalar_reads=frozenset(), literal=unknown):
        if not isinstance(target, ast.Name):
            return False
        name = target.id
        paths[name], origins[name], edited[name], bindings[name] = path, reads, changes, binding
        guard_values[name] = scalar_reads
        literals[name] = literal
        return True

    def bind_literal(target, value):
        if isinstance(target, ast.Name):
            return bind(target, value if isinstance(value, str) else None, set(), set(), literal=value)
        if (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (tuple, list))
                and len(target.elts) == len(value)):
            return all(bind_literal(child, item) for child, item in zip(target.elts, value))
        return False

    def visit(statements, function_globals=None, guarded_reads=frozenset()):
        nonlocal position
        for statement in statements:
            position += 1
            if isinstance(statement, ast.FunctionDef):
                if function_globals is not None or statement.decorator_list:
                    return False
                args = statement.args
                if args.vararg or args.kwarg or args.kwonlyargs:
                    return False
                if not all(editor_calls(value) for value in args.defaults):
                    return False
                annotations = [arg.annotation for arg in args.posonlyargs + args.args] + [statement.returns]
                if not all(editor_calls(value) for value in annotations if value is not None):
                    return False
                key = ('local_function', statement.name, statement.lineno)
                parameters = args.posonlyargs + args.args
                defaults = {arg.arg: (path_value(value), text_origins(value), text_edits(value),
                                      regex_binding(value), guard_origins(value), literal_value(value))
                            for arg, value in zip(parameters[-len(args.defaults):], args.defaults)}
                local_functions[key] = statement, defaults
                bind(ast.Name(id=statement.name), None, set(), set(), key)
                continue
            if isinstance(statement, ast.Global):
                if function_globals is None:
                    return False
                continue
            if (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
                    and isinstance(statement.value.func, ast.Name)):
                call = statement.value
                key = bindings.get(call.func.id)
                if key in local_functions:
                    if key in active_functions or any(keyword.arg is None for keyword in call.keywords):
                        return False
                    function, defaults = local_functions[key]
                    parameters = function.args.posonlyargs + function.args.args
                    if len(call.args) > len(parameters):
                        return False
                    values = {arg.arg: value for arg, value in zip(parameters, call.args)}
                    values.update((keyword.arg, keyword.value) for keyword in call.keywords)
                    if set(values) | set(defaults) != {arg.arg for arg in parameters} or not all(editor_calls(v) for v in values.values()):
                        return False
                    arguments = defaults | {name: (path_value(value), text_origins(value), text_edits(value),
                                                    regex_binding(value), guard_origins(value), literal_value(value)) for name, value in values.items()}
                    global_names = {name for node in ast.walk(function) if isinstance(node, ast.Global)
                                    for name in node.names}
                    mappings = paths, origins, edited, bindings, guard_values, literals
                    saved = tuple(mapping.copy() for mapping in mappings)
                    locals_ = {node.id for node in ast.walk(function)
                               if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)} - global_names
                    for name in locals_:
                        bind(ast.Name(id=name), None, set(), set())
                    for name, binding_info in arguments.items():
                        bind(ast.Name(id=name), *binding_info)
                    active_functions.add(key)
                    valid = visit(function.body, global_names, guarded_reads)
                    active_functions.remove(key)
                    # Mutating an existing list does not rebind its Python
                    # name. Keep source-text edits through free variables or
                    # directly passed containers when the helper returns.
                    containers = set()
                    for node in ast.walk(function):
                        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                                and isinstance(node.value, ast.Name)):
                            containers.add(node.value.id)
                        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                              and node.func.attr in {'append', 'extend'}
                              and isinstance(node.func.value, ast.Name)):
                            containers.add(node.func.value.id)
                    mutations = []
                    for name in containers:
                        if name in arguments:
                            argument = values.get(name)
                            caller = argument.id if isinstance(argument, ast.Name) else None
                        else:
                            caller = name if name not in locals_ else None
                        if caller is not None and saved[1].get(caller):
                            mutations.append((caller, origins.get(name, set()), edited.get(name, set())))
                    for mapping, prior in zip(mappings, saved):
                        globals_after = {name: mapping[name] for name in global_names if name in mapping}
                        mapping.clear()
                        mapping.update(prior)
                        mapping.update(globals_after)
                    for name, reads, changes in mutations:
                        origins[name] |= reads
                        edited[name] |= changes
                    if not valid:
                        return False
                    continue
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                for item in statement.names:
                    if isinstance(statement, ast.Import):
                        name = item.asname or item.name.split('.')[0]
                        binding = ('re_module',) if item.name == 're' else None
                    elif item.name != '*':
                        name = item.asname or item.name
                        binding = (
                            ('re_function', item.name) if statement.level == 0 and statement.module == 're'
                            and item.name in regex_functions else None)
                    else:
                        for name in set(paths) | set(bindings) | set(literals):
                            bind(ast.Name(id=name), None, set(), set())
                        continue
                    bind(ast.Name(id=name), None, set(), set(), binding)
                continue
            if isinstance(statement, ast.With):
                for item in statement.items:
                    path = path_value(item.context_expr)
                    if (path is None or not isinstance(item.optional_vars, ast.Name)
                            or not editor_calls(item.context_expr)):
                        return False
                    bind(item.optional_vars, path, set(), set())
                if not visit(statement.body, function_globals, guarded_reads):
                    return False
                continue
            if isinstance(statement, ast.If):
                test = statement.test
                reads = guard_origins(test)
                if not reads or not editor_calls(test):
                    return False
                guards.append((position, reads))
                # Branches start with the same bindings. Retain a text origin
                # afterwards only if both branches still produce that text.
                mappings = paths, origins, edited, bindings, guard_values, literals
                saved = tuple(mapping.copy() for mapping in mappings)
                branch_states = []
                for branch in (statement.body, statement.orelse):
                    if not visit(branch, function_globals, guarded_reads | reads):
                        return False
                    branch_states.append(tuple(mapping.copy() for mapping in mappings))
                    for mapping, prior in zip(mappings, saved):
                        mapping.clear()
                        mapping.update(prior)
                for index in [0, 3, 5]:
                    for name in set(branch_states[0][index]) | set(branch_states[1][index]):
                        missing = unknown if index == 5 else None
                        first, second = (state[index].get(name, missing) for state in branch_states)
                        mappings[index][name] = first if first == second else missing
                for index in [1, 4]:
                    for name in set(branch_states[0][index]) | set(branch_states[1][index]):
                        mappings[index][name] = branch_states[0][index].get(name, set()) & branch_states[1][index].get(name, set())
                for name in set(branch_states[0][2]) | set(branch_states[1][2]):
                    edited[name] = (branch_states[0][2].get(name, set()) | branch_states[1][2].get(name, set())) & origins.get(name, set())
                continue
            if isinstance(statement, (ast.While, ast.For)):
                control = statement.test if isinstance(statement, ast.While) else statement.iter
                values = literal_value(control)
                if isinstance(statement, ast.For) and isinstance(values, (tuple, list)):
                    if any(isinstance(node, (ast.Break, ast.Continue)) for node in ast.walk(statement)):
                        return False
                    for value in values:
                        if (not bind_literal(statement.target, value)
                                or not visit(statement.body, function_globals, guarded_reads)):
                            return False
                    if not visit(statement.orelse, function_globals, guarded_reads):
                        return False
                    continue
                reads = guard_origins(control)
                if not reads or not editor_calls(control):
                    return False
                guards.append((position, reads))
                if isinstance(statement, ast.For):
                    targets = statement.target.elts if isinstance(statement.target, (ast.Tuple, ast.List)) else [statement.target]
                    enumerated = (isinstance(control, ast.Call) and isinstance(control.func, ast.Name)
                                  and control.func.id == 'enumerate' and len(targets) == 2)
                    for index, target in enumerate(targets):
                        if not bind(target, None, set() if enumerated and index == 0 else text_origins(control),
                                    text_edits(control) if len(targets) == 1 else set(), scalar_reads=reads):
                            return False
                if (not visit(statement.body, function_globals, guarded_reads | reads)
                        or not visit(statement.orelse, function_globals, guarded_reads | reads)):
                    return False
                continue
            if isinstance(statement, ast.Raise):
                error = statement.exc
                if (not guarded_reads or statement.cause is not None
                        or not isinstance(error, ast.Call) or not isinstance(error.func, ast.Name)
                        or error.func.id not in {'SystemExit', 'AssertionError'}
                        or regex_binding(error.func) in local_functions
                        or not all(editor_calls(argument) for argument in error.args)):
                    return False
                guards.append((position, guarded_reads))
                continue
            if isinstance(statement, ast.Assert):
                guards.append((position, guard_origins(statement.test)))
            elif not isinstance(statement, (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign,
                                            ast.Import, ast.ImportFrom, ast.Break, ast.Continue)):
                return False
            if not editor_calls(statement):
                return False
            for node in ast.walk(statement):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in {'write', 'writelines', 'write_text', 'write_bytes'} and node.args):
                    path = path_value(node.func.value)
                    if path is not None:
                        writes.append((position, path, text_edits(node.args[0])))
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == 'print'):
                    # A bare edited-text binding retains the complete output.
                    # Printing a derived length, slice or API result does not
                    # establish this role merely by mentioning that binding.
                    for argument in node.args:
                        if isinstance(argument, ast.Name) and edited.get(argument.id):
                            previews.append((position, edited[argument.id]))
            if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None:
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                path, reads, changes = path_value(statement.value), text_origins(statement.value), text_edits(statement.value)
                scalar_reads = guard_origins(statement.value)
                if scalar_result(statement.value):
                    reads, changes = set(), set()
                binding = regex_binding(statement.value)
                call_binding = regex_binding(statement.value.func) if isinstance(statement.value, ast.Call) else None
                if (literal_value(statement.value) is unknown and not reads
                        and any(isinstance(node, ast.Name) and isinstance(literal_value(node), (tuple, list))
                                for node in ast.walk(statement.value))):
                    # An unresolved operation on a literal container may
                    # expose/mutate an alias; it cannot establish finite rows.
                    return False
                for target in targets:
                    if isinstance(target, ast.Name):
                        bind(target, path, reads, changes, binding, scalar_reads, literal_value(statement.value))
                    elif (isinstance(target, (ast.Tuple, ast.List))
                          and literal_value(statement.value) is not unknown):
                        if not bind_literal(target, literal_value(statement.value)):
                            return False
                    elif (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                          and origins.get(target.value.id)):
                        name = target.value.id
                        edited[name] = edited.get(name, set()) | origins[name] | changes
                        origins[name] = origins[name] | reads
                    elif (isinstance(target, (ast.Tuple, ast.List)) and len(target.elts) == 2
                          and call_binding in {('re_function', 'subn'), ('pattern_function', 'subn')}):
                        # subn returns (complete edited text, replacement count).
                        # The count can guard an edit but is not a text preview.
                        if (not bind(target.elts[0], None, reads, changes)
                                or not bind(target.elts[1], None, set(), set(), scalar_reads=scalar_reads)):
                            return False
                    else:
                        return False
            elif isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
                name = statement.target.id
                reads = text_origins(statement)
                bind(statement.target, None, reads, reads, scalar_reads=guard_origins(statement))
            elif (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
                  and isinstance(statement.value.func, ast.Attribute)
                  and isinstance(statement.value.func.value, ast.Name)
                  and statement.value.func.attr in {'append', 'extend'}):
                call = statement.value
                name = call.func.value.id
                reads = text_origins(call)
                origins[name] = origins.get(name, set()) | reads
                edited[name] = edited.get(name, set()) | reads
        return True

    visited = visit(tree.body)
    sinks = [(at, {path}) for at, path, changed in writes if path in changed] + previews
    # A pure literal code producer is not the test encoded in its string.
    # Without a transform, an actual source assertion still remains a check.
    code_producer = not guards and any(PurePosixPath(path).suffix in SUFFIXES
                                      for _, path, _ in writes)
    return visited and (bool(sinks) or code_producer) and all(reads and not any(write_at < at and path in reads
                                for write_at, path, _ in writes)
               and any(at < sink_at and reads & changed for sink_at, changed in sinks)
               for at, reads in guards)


def _editor_only(source, parsed):
    """Source-editing roles do not become project-behavior validations.

    Python editor intent comes from its source, including guarded potential
    edits. It does not establish that a write occurred during execution.
    Other languages retain the observed code-write requirement.
    """
    if parsed['parse_errors']:
        return False
    if PurePosixPath(source['path']).suffix == '.py':
        try:
            tree = ast.parse(source['raw'])
        except SyntaxError:
            return False
        return _python_edit_guards(tree)
    elif not source['writes_code']:
        return False
    calls = {name for unit in parsed['units'] for name in unit['calls']}
    return bool(calls) and calls <= _EDITOR_CALLS | {'sub'}


def _program_paths(argv, cwd):
    """Explicit source entry paths in one actual or recorded argv."""
    executable, paths = Path(argv[0]).name, set()
    interpreters = {'node', 'nodejs', 'tsx', 'ts-node', 'ruby', 'perl', 'php', 'bash', 'sh', 'zsh'}
    if executable == 'go' and argv[1:2] == ['run']:
        position = 2
        while position < len(argv) and argv[position].startswith('-'):
            position += 2 if argv[position] in {'-exec', '-tags', '-mod', '-modfile', '-overlay',
                                                '-gcflags', '-ldflags', '-asmflags', '-compiler',
                                                '-buildmode', '-pkgdir'} else 1
        while position < len(argv) and argv[position].endswith('.go'):
            paths.add(resolve_path(argv[position], cwd))
            position += 1
    elif re.fullmatch(r'python(?:[23](?:\.\d+)?)?', executable) or executable in interpreters:
        role, entry, _ = interpreter_entry(argv)
        if role == 'file':
            paths.add(resolve_path(entry, cwd))
    else:
        paths.add(resolve_path(argv[0], cwd))
    return paths


def _program_entries(invocations):
    """Explicit script files and inline bodies, excluding imported/input files."""
    files, inline = defaultdict(set), defaultdict(set)
    for invocation in invocations:
        signal = invocation['signal']
        if signal['kind'] not in {'script_invocation', 'executable_file_candidate', 'inline_executable_script'}:
            continue
        argv, cwd = signal['lexical_tokens'], invocation['working_directory']
        action = invocation['action_id']
        if signal['kind'] == 'inline_executable_script':
            start, end = invocation['command_offsets']
            inline[action].update(row['text'].encode() for row in inline_sources(
                invocation['shell_command'][start:end])['sources'])
        else:
            files[action].update(_program_paths(argv, cwd))
    return files, inline


def _runner(argv):
    name = Path(argv[0]).name
    if name.endswith('.test') or name in {'pytest', 'py.test', 'unittest', 'vitest', 'jest', 'mocha'}:
        return True
    if re.fullmatch(r'python(?:[23](?:\.\d+)?)?', name):
        role, entry, _ = interpreter_entry(argv)
        return (role == 'module' and entry in {'pytest', 'unittest'}
                or role == 'file' and Path(entry).name in {'pytest', 'py.test', 'unittest'})
    if name in {'node', 'nodejs', 'bun'}:
        role, entry, _ = interpreter_entry(argv)
        return role == 'file' and any(part in {'pytest', 'unittest', 'vitest', 'jest', 'mocha'}
                                      or Path(part).stem in {'vitest', 'jest', 'mocha'}
                                      for part in PurePosixPath(entry).parts)
    return False


def _runner_selection(argv, cwd):
    """Positive runner file/directory/module selectors in the actual argv."""
    if not _runner(argv):
        return False, set(), set()
    values = {'-m', '-k', '-c', '-o', '-p', '-t', '--pattern', '--top-level-directory',
              '--override-ini', '--rootdir', '--confcutdir', '--ignore', '--ignore-glob',
              '--deselect', '--basetemp', '--junitxml', '--junit-xml', '--log-file', '--tb',
              '--maxfail', '--import-mode', '--color', '--capture'}
    paths, modules, position = set(), set(), 1
    while position < len(argv):
        token = argv[position]
        if token in values:
            position += 2
            continue
        if not token.startswith('-'):
            target = token.split('::')[0]
            if '/' in target or PurePosixPath(target).suffix in SUFFIXES or target in {'.', 'tests', 'test', 'spec'}:
                if (path := resolve_path(target, cwd)) is not None:
                    paths.add(path)
            elif re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+', target):
                modules.add(target)
        position += 1
    if 'discover' in argv and not any(token in {'-s', '--start-directory'} for token in argv):
        paths.add(cwd)
    return True, paths, modules


def _analyzer_targets(argv, cwd):
    """The code targets of an actual analyzer argv; option values are not targets."""
    tools = {'bandit', 'mypy', 'ruff', 'pyright'}
    tool, args = Path(argv[0]).name, argv[1:]
    if re.fullmatch(r'python(?:[23](?:\.\d+)?)?', tool):
        role, entry, args = interpreter_entry(argv)
        tool = entry.split('.')[0] if role == 'module' else Path(entry).stem if role == 'file' else None
    if tool not in tools:
        return None, []
    values = {
        'bandit': {'-c', '--configfile', '--ini', '-p', '--profile', '-t', '--tests', '-s', '--skip',
                   '-x', '--exclude', '-f', '--format', '-o', '--output', '-n', '--number',
                   '--msg-template', '--cache-dir', '--cache-size-limit'},
        'mypy': {'--config-file', '--python-version', '--platform', '--follow-imports', '--cache-dir',
                 '--exclude', '--python-executable', '--junit-xml', '-m', '--module', '-p', '--package'},
        'ruff': {'--config', '--select', '--ignore', '--extend-select', '--extend-ignore', '--exclude',
                 '--extend-exclude', '--target-version', '--line-length', '--stdin-filename',
                 '--cache-dir', '--output-format', '--output-file', '-o'},
        'pyright': {'-p', '--project', '-t', '--typeshedpath', '--pythonversion', '--pythonplatform',
                    '--venvpath', '--pythonpath', '--level', '--createstub'},
    }[tool]
    targets, position = [], 0
    while position < len(args):
        arg = args[position]
        if arg == '--shadow-file' and tool == 'mypy':
            position += 3
        elif arg in values:
            position += 2
        elif arg.startswith('-') or tool == 'ruff' and position == 0 and arg in {'check', 'format', 'analyze'}:
            position += 1
        else:
            if (path := resolve_path(arg, cwd)) is not None:
                targets.append(path)
            position += 1
    return tool, targets


def _validation_inputs(graph, version_sources, repository_paths):
    """Bind fixture/analyzer inputs to the process that actually read them."""
    tools = {'bandit', 'mypy', 'ruff', 'pyright'}
    implementations = {tool: set() for tool in tools}
    for path in repository_paths:
        relative = PurePosixPath(path).relative_to('/app')
        parts = relative.parts
        for tool in tools:
            roots = {tool, tool + '-internal'}
            package = (parts[0] in roots or len(parts) > 1 and parts[0] in {'src', 'packages', 'crates'}
                       and parts[1] in roots)
            entry = relative.stem == tool and len(parts) <= 2
            if (package or entry) and relative.suffix in SUFFIXES:
                implementations[tool].add(path)
    analyzers, reads = {}, defaultdict(list)
    for identity, event in graph.events.items():
        if event['kind'] == 'exec':
            tool, targets = _analyzer_targets(event['argv'], event['cwd'])
            if targets:
                analyzers[identity] = tool, targets
        elif event['kind'] in {'read', 'mapped'}:
            reads[event['execution']].append(event)
    owned = set()
    for execution, (tool, _) in analyzers.items():
        if not implementations[tool]:
            continue
        context = graph.context(execution)
        if any(path in implementations[tool]
               and any(context['source_basis'][material] in {'read', 'mapped', 'compiled_source_relation'}
                       for material in versions)
               for path, versions in context['input_versions'].items()):
            owned.add(execution)
    consumed, consumers, runner_actions = defaultdict(set), defaultdict(set), defaultdict(set)
    for execution, events in reads.items():
        process = graph.events[execution]
        runner, explicit, modules = _runner_selection(process['argv'], process['cwd'])
        for event in events:
            material = graph.materials[event['material']]
            key = material['path'], material['sha256']
            if key not in version_sources:
                continue
            source = version_sources[key]
            path = material['path']
            module = (path[len(process['cwd'].rstrip('/')) + 1:-3].replace('/', '.')
                      if path.startswith(process['cwd'].rstrip('/') + '/') and path.endswith('.py') else None)
            if runner and (any(path == prefix or path.startswith(prefix.rstrip('/') + '/') for prefix in explicit)
                           or module is not None and any(name == module or name.startswith(module + '.') for name in modules)):
                runner_actions[source].add(event['action'])
            fixture = any(part in {'testdata', 'fixtures', '__snapshots__', 'snapshots'}
                          for part in PurePosixPath(path).parts)
            target = execution in owned and any(path == prefix or path.startswith(prefix.rstrip('/') + '/')
                                                for prefix in analyzers[execution][1])
            if fixture and runner or target:
                consumed[source].add(event['action'])
                consumers[source].add(execution)
    return ({s: sorted(v) for s, v in consumed.items()}, {s: sorted(v) for s, v in consumers.items()},
            {s: sorted(v) for s, v in runner_actions.items()})


def validation_candidates(sources, actions, consumed_inputs):
    """Select authored tests, invoked programs and validation-consumed input.

    ``sources`` are normalized source versions with explicit provenance and
    initial bytes. ``consumed_inputs`` contains observed validation input IDs;
    their role is established at the collection adapter, not guessed here.
    No issue, Patch keywords, manual labels or test outcomes select carriers.
    """
    discovery = commands(actions)
    program_files, inline_programs = _program_entries(discovery['invocations'])
    candidates, issues, cache = [], [], {}
    for source in sources:
        if not source['authored'] or 'raw' not in source:
            continue
        path, raw = source['path'], source['raw']
        suffix = PurePosixPath(path).suffix
        changes = changed_ranges(source['initial'], raw)
        if not changes:
            continue
        program_actions = [action for action in source['consumed_actions']
                           if (source['kind'] == 'inline_script' and source['creator'] == action
                               and raw in inline_programs[action]
                               or source['kind'] != 'inline_script' and path in program_files[action])]
        formal = []
        if suffix in SUFFIXES and (source['id'] not in consumed_inputs or program_actions or source['runner_actions']):
            key = suffix, hashlib.sha256(raw).hexdigest()
            if key not in cache:
                cache[key] = discover(path, raw, normalized=True)
            definitions = cache[key]
            if definitions['status'] == 'unresolved':
                issues.append({'source': source['id'], 'reason': definitions['reason']})
            units = [(unit, definitions['ranges'][unit['id']]) for unit in definitions['units']]
            units.extend((unit, definitions['unknown_ranges'][unit['id']])
                         for unit in definitions.get('unknown_units', []))
            for unit, (start, end) in units:
                if unit['framework'] == 'script' or not _intersects(start, end, changes):
                    continue
                formal.append((start, end))
                candidates.append({'source': source['id'], 'name': unit['name'],
                                   'start': start, 'end': end,
                                   'kind': ('registration_unknown' if unit.get('registration_status') == 'unknown'
                                            else 'formal_test'),
                                   'execution_actions': sorted(set(program_actions + source['runner_actions'])),
                                   'basis': 'changed_test_definition'})
                if unit.get('registration_status') == 'unknown':
                    candidates[-1]['registration_scope'] = unit['registration_scope']
                if 'unknown_registration_contexts' in unit:
                    candidates[-1]['unknown_registration_contexts'] = [
                        {'source': source['id'], 'path': path, 'sha256': key[1], 'range': span}
                        for span in unit['unknown_registration_contexts']]
        if program_actions and not formal and suffix in SUFFIXES | {'.sh'}:
            parsed = parse_source(path, raw) if suffix in SUFFIXES else None
            if parsed is not None and _editor_only(source, parsed):
                issues.append({'source': source['id'], 'reason': 'editor_supplies_validation_code'})
            else:
                candidates.append({'source': source['id'], 'name': '<program>',
                                   'start': 0, 'end': len(raw), 'kind': 'direct_script',
                                   'execution_actions': sorted(program_actions),
                                   'basis': 'authored_program_invocation'})
        if source['id'] in consumed_inputs:
            candidates.append({'source': source['id'], 'name': '<validation-input>',
                               'start': 0, 'end': len(raw), 'kind': 'validation_input',
                               'execution_actions': consumed_inputs[source['id']],
                               'basis': 'observed_input_of_validation_process'})
    return {'candidates': candidates, 'issues': issues,
            'metrics': {'authored_sources': sum(s['authored'] for s in sources),
                        'definition_parses': len(cache), 'carriers': len(candidates)}}


def _python_write_targets(tree, cwd):
    """Resolve direct Python write destinations from local path expressions.

    Output bytes may be assembled dynamically. Only the destination must bind
    to a literal/local path; imported runners' writes cannot borrow this role.
    """
    values, targets = {}, set()

    def value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return values.get(node.id)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {'Path', 'open'}:
            return value(node.args[0]) if node.args else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            left, right = value(node.left), value(node.right)
            if left is not None and right is not None:
                return left + right if isinstance(node.op, ast.Add) else str(PurePosixPath(left) / right)
        return None

    def visit(statements):
        # A with body executes in sequence and may name its open file handle.
        # Branches, loops and functions still do not establish direct writes.
        for statement in statements:
            if isinstance(statement, ast.With):
                for item in statement.items:
                    if isinstance(item.optional_vars, ast.Name):
                        values[item.optional_vars.id] = value(item.context_expr)
                visit(statement.body)
                continue
            if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None:
                bindings = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                for binding in bindings:
                    if isinstance(binding, ast.Name):
                        values[binding.id] = value(statement.value)
            if not isinstance(statement, (ast.Expr, ast.Assign, ast.AnnAssign)):
                continue
            pending = [statement]
            while pending:
                node = pending.pop()
                if isinstance(node, (ast.Lambda, ast.GeneratorExp, ast.ListComp, ast.SetComp,
                                     ast.DictComp, ast.IfExp, ast.BoolOp)):
                    continue
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in {'write', 'write_text', 'write_bytes'}):
                    path = value(node.func.value)
                    if path is not None:
                        targets.add(resolve_path(path, cwd))
                pending.extend(ast.iter_child_nodes(node))
    visit(tree.body)
    return targets


def _source_provenance(graph, inline_versions, authored_paths, program_files, store):
    """Attribute code writes to the program that actually executed them.

    A shell action can run an editor, pytest and a package installer. Only the
    observed inline body or explicit entry of the writing execution owns its
    output; other processes in that action do not inherit Agent authorship.
    """
    authored, creators, issues = set(), defaultdict(set), []
    programs, inline, inline_sources_used, outputs = (defaultdict(set) for _ in range(4))
    entry_paths = {identity: _program_paths(event['argv'], event['cwd'])
                   for identity, event in graph.events.items() if event['kind'] == 'exec'}
    for identity, info in graph.materials.items():
        if info['kind'] not in {'file', 'code_input'}:
            continue
        key = info['path'], info['sha256']
        if info['producer'] is not None:
            producer = graph.events[info['producer']]
            action = info['producer'] if producer['kind'] == 'action' else producer['action']
            creators[key].add(action)
            if info['kind'] == 'file':
                if info['path'] in authored_paths:
                    authored.add(key)
                if (producer['kind'] in {'write', 'file_open', 'file_change', 'file_copy', 'rename'}
                        and PurePosixPath(info['path']).suffix in SUFFIXES | {'.sh'}):
                    outputs[producer['execution']].add(key)
        for event_id, kind in graph.after[identity]:
            if kind not in SOURCE_USES:
                continue
            event = graph.events[event_id]
            execution, action = event['execution'], event['action']
            if info['kind'] == 'code_input' and kind == 'uses_code' and (action, info['sha256']) in inline_versions:
                inline[execution].add((action, info['sha256']))
                inline_sources_used[execution].add(key)
                authored.add(key)
            elif (info['kind'] == 'file' and info['path'] in entry_paths[execution]
                  and info['path'] in program_files[action]):
                programs[execution].add(key)
    # A pytest.main() wrapper can share an execution with fixture writes. Only
    # destinations named by the inline/entry's own direct writes establish new
    # authorship; execution alone establishes writes_code, not authorship.
    destinations = defaultdict(set)
    direct_sources = {}
    for execution, versions in inline.items():
        for version in versions:
            source = inline_versions[version]
            if outputs[execution] and PurePosixPath(source['path']).suffix == '.py':
                direct_sources[execution, source['path'], version[1]] = source['text'].encode()
    for execution, versions in programs.items():
        for path, digest in versions:
            if outputs[execution] and PurePosixPath(path).suffix == '.py':
                direct_sources[execution, path, digest] = store.read(digest)
    for (execution, path, digest), raw in direct_sources.items():
        try:
            tree = ast.parse(raw)
        except SyntaxError as error:
            issues.append({'execution': execution, 'path': path, 'sha256': digest,
                           'reason': 'python_write_targets_unresolved', 'message': str(error)})
            continue
        destinations[execution].update(_python_write_targets(tree, graph.events[execution]['cwd']))
    # An Agent inline body may write an editor and then explicitly execute it.
    # Propagate only across these observed program entries, never process trees.
    owned = set(inline)
    while True:
        owned.update(execution for execution, inputs in programs.items() if inputs & authored)
        generated = {key for execution in owned for key in outputs[execution]
                     if key[0] in destinations[execution]}
        if generated <= authored:
            break
        authored.update(generated)
    writers = {key for execution, inputs in programs.items() if outputs[execution] for key in inputs}
    writers.update(key for execution, inputs in inline_sources_used.items() if outputs[execution] for key in inputs)
    inline_writers = {key for execution, inputs in inline.items() if outputs[execution] for key in inputs}
    return authored, creators, writers, inline_writers, issues


def collection_sources(manifest_path, *, catalog_only=False):
    """Read current A once, retaining physical-version and origin references."""
    manifest_path = Path(manifest_path).resolve()
    manifest = read_manifest(manifest_path)
    graph = TrajectoryGraph(manifest['trajectory'])
    # Raw pipe chunks remain in A and are read through selected trajectory
    # links. They are not separate code-search documents; aggregate command
    # output and code-input programs remain searchable.
    materials = materials_from_manifest(manifest_path, manifest, graph.data,
                                        include_streams=False, read_files=not catalog_only)
    actions = [{'id': m['action_id'], 'command': m['text'], 'expected': m['expected']}
               for m in materials if m['kind'] == 'command']
    discovery = commands(actions)
    edited_paths = {r['path'] for r in discovery['source_mutations']}
    inline_versions = {(a['id'], hashlib.sha256(s['text'].encode()).hexdigest()): s
                       for a in actions for s in inline_sources(a['command'])['sources']}
    patch = (Path(manifest['replay']) / 'inputs/model.patch').read_text()
    changed_paths = {'/app/' + p for p in changed_lines(patch)}
    initial = {p: graph.materials[m] for p, m in graph.data['initial'].items()}
    store = BlobStore(manifest_path.parent / 'blobs')
    program_files, _ = _program_entries(discovery['invocations'])
    authored, creators, writers, inline_writers, authorship_issues = _source_provenance(
        graph, inline_versions, edited_paths | changed_paths, program_files, store)
    consumed_actions = defaultdict(set)
    for identity, info in graph.materials.items():
        if info['kind'] not in {'file', 'code_input'}:
            continue
        for event, kind in graph.after[identity]:
            if kind in SOURCE_USES:
                consumed_actions[info['path'], info['sha256']].add(graph.events[event]['action'])
    baseline, sources, lookup = {}, [], {}
    for material in materials:
        if material['kind'] != 'file' or (not catalog_only and material['text'] is None):
            continue
        path, digest = material['path'], material['sha256']
        key = path, digest
        if key in lookup:
            continue
        if (key in authored or not catalog_only) and path not in baseline:
            if path in initial:
                text, error = decode_material(path, store.read(initial[path]['sha256']))
                baseline[path] = None if error is not None else text.encode()
            else:
                baseline[path] = None
        source = {'id': material['source'], 'path': path,
                  'kind': 'collected_version', 'origin': {'source': material['source']},
                  'context': material['source'], 'authored': key in authored,
                  'initial': baseline.get(path), 'creator': None,
                  'creators': sorted(creators[key]), 'writes_code': key in writers,
                  'consumed_actions': sorted(consumed_actions[key])}
        if catalog_only:
            source['sha256'] = digest
            if key in authored:
                raw = store.read(digest)
                source['original_raw'] = raw
                text, _ = decode_material(path, raw)
                if text is not None:
                    source['raw'] = text.encode()
        else:
            source['raw'] = material['text'].encode()
        lookup[key] = source
        sources.append(source)
    command_materials = {m['action_id']: m for m in materials if m['kind'] == 'command'}
    for action in actions:
        material = command_materials[action['id']]
        writes = [w for w in discovery['source_literals'] if w['action_id'] == action['id']]
        literals = [('write', n, w['path'], w['content']) for n, w in enumerate(writes)]
        literals.extend(('inline', n, w['path'], w['text'])
                        for n, w in enumerate(inline_sources(action['command'])['sources']))
        for role, index, path, text in literals:
            raw = text.encode()
            key = path, hashlib.sha256(raw).hexdigest()
            if role == 'write' and key in lookup:
                continue
            identity = material['source'] + ':' + role + ':' + str(index)
            source = {'id': identity, 'path': path, 'raw': raw,
                      'kind': 'inline_script' if role == 'inline' else 'recorded_write',
                      'origin': {'source': material['source'], role: index},
                      'context': {'action': action['id'], 'basis': 'recorded_command'},
                      'authored': True, 'initial': baseline.get(path), 'creator': action['id'],
                      'creators': [action['id']],
                      'writes_code': (action['id'], key[1]) in inline_writers if role == 'inline' else key in writers,
                      'consumed_actions': sorted(consumed_actions[key])}
            if role == 'inline' and action['id'] not in source['consumed_actions']:
                source['consumed_actions'].append(action['id'])
            sources.append(source)
    sources.extend(recorded_source_excerpts(materials))
    by_version = {key: source['id'] for key, source in lookup.items()}
    repository_paths = {path for path in initial if path.startswith('/app/')} | changed_paths
    consumed, input_consumers, runner_actions = _validation_inputs(graph, by_version, repository_paths)
    for source in sources:
        source['runner_actions'] = runner_actions.get(source['id'], [])
    return {'manifest_path': str(manifest_path), 'manifest': manifest, 'sources': sources, 'materials': materials,
            'actions': actions, 'trajectory': graph,
            'authorship_issues': authorship_issues, 'patch': patch,
            'version_sources': by_version,
            'consumed_inputs': consumed, 'input_consumers': input_consumers}
