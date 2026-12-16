"""Connect imported calls to submitted Python declarations and their providers.

Each donor is one declaration with same-file lexical dependencies. Cross-file
calls produce separate donors and explicit dependency paths, never one combined
repository-sized package. These are source connections, not execution claims.
"""
import ast
from collections import defaultdict, deque
import hashlib
from pathlib import PurePosixPath

from .validation_programs import _closure, _merge_ranges, _source_index


def _dotted(node):
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        parent = _dotted(node.value)
        return (*parent, node.attr) if parent else ()
    return ()


def _bound_names(node, *, outer=None):
    """Names written here, optionally collecting global/nonlocal declarations."""
    writes = set()
    pending = [node]
    while pending:
        item = pending.pop()
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            writes.add(item.name)
        elif isinstance(item, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
                               ast.GeneratorExp)):
            continue
        elif isinstance(item, ast.Import):
            writes.update(a.asname or a.name.split('.')[0] for a in item.names)
        elif isinstance(item, ast.ImportFrom):
            writes.update(a.asname or a.name for a in item.names if a.name != '*')
        elif outer is not None and isinstance(item, (ast.Global, ast.Nonlocal)):
            outer.update(item.names)
        elif isinstance(item, ast.Name):
            if isinstance(item.ctx, (ast.Store, ast.Del)):
                writes.add(item.id)
        else:
            if isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and item.name:
                writes.add(item.name)
            if isinstance(item, ast.MatchMapping) and item.rest:
                writes.add(item.rest)
            pending.extend(ast.iter_child_nodes(item))
    return writes


def _import_bindings(node, target=None):
    if isinstance(node, ast.Import):
        return {item.asname or item.name.split('.')[0]:
                tuple((item.name if item.asname else item.name.split('.')[0]).split('.'))
                for item in node.names}
    target = tuple((node.module or '').split('.')) if target is None else target
    return {item.asname or item.name: (*target, item.name) for item in node.names}


def _definition_evaluations(node):
    """Expressions evaluated while creating a definition, before invocation."""
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *(item.value for item in node.keywords)]
    decorators = [] if isinstance(node, ast.Lambda) else node.decorator_list
    return [*decorators, *node.args.defaults,
            *(value for value in node.args.kw_defaults if value is not None)]


def _called_imports(tree, imports, *, local_calls=None, builtin_names=frozenset(),
                    scope_names=None):
    """Yield calls with an unambiguous visible import binding.

Statements use execution order. Function locals are reserved from entry, and
deferred bodies use stable outer imports rather than a transient class/module
binding. Branch disagreement removes a binding instead of guessing a branch.
"""
    # Clients can share the lexical facts of a recovered tree even when they
    # resolve relative imports against different source contexts.
    if scope_names is None:
        scope_names = {}

    def names(node):
        if node not in scope_names:
            outer = set()
            writes = _bound_names(node, outer=outer)
            scope_names[node] = tuple(writes), tuple(outer)
        return scope_names[node]

    def scope(body, parent, args=()):
        local = {**parent, **dict.fromkeys(args)}
        assignments = defaultdict(list)
        for node in body:
            writes, outer = names(node)
            local.update(dict.fromkeys(writes + outer))
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, target in imports(node).items():
                    if name != '*':
                        assignments[name].append(target)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                assignments[node.name].append(node)
            else:
                for name in writes:
                    assignments[name].append(None)
        stable = dict(local)
        for name, values in assignments.items():
            if all(value == values[0] for value in values):
                stable[name] = values[0]
        return local, stable

    def expression(node, environment, stars, closure):
        if isinstance(node, ast.Lambda):
            for value in _definition_evaluations(node):
                yield from expression(value, environment, stars, closure)
            local = dict(closure)
            local.update(dict.fromkeys(names(node.body)[0]))
            local.update({arg.arg: None for arg in ast.walk(node.args) if isinstance(arg, ast.arg)})
            yield from expression(node.body, local, stars, local)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            local = dict(environment)
            nested = dict(closure)
            for index, generator in enumerate(node.generators):
                yield from expression(generator.iter, environment if index == 0 else local,
                                      stars, nested)
                targets = dict.fromkeys(names(generator.target)[0])
                local.update(targets)
                nested.update(targets)
                for condition in generator.ifs:
                    yield from expression(condition, local, stars, nested)
            values = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            for value in values:
                yield from expression(value, local, stars, nested)
            return
        if isinstance(node, ast.Call):
            parts = _dotted(node.func)
            if parts:
                if parts[0] in environment:
                    target = environment[parts[0]]
                    if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        if local_calls is not None and len(parts) == 1:
                            local_calls.append((node, target))
                    elif target is not None:
                        yield node, (*target, *parts[1:])
                elif not stars and len(parts) == 1 and parts[0] in builtin_names:
                    yield node, ('builtins', parts[0])
                else:
                    for module in sorted(stars):
                        yield node, (*module, '*', *parts)
        for child in ast.iter_child_nodes(node):
            yield from expression(child, environment, stars, closure)

    def statements(body, environment, stars, closure):
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, target in imports(node).items():
                    if name == '*':
                        # A later star import may replace any preceding binding.
                        # Its exact namespace is checked by the source resolver.
                        environment.update(dict.fromkeys(environment))
                        stars.add(target[:-1])
                    else:
                        environment[name] = target
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for value in _definition_evaluations(node):
                    yield from expression(value, environment, stars, closure)
                environment[node.name] = node
                if isinstance(node, ast.ClassDef):
                    # Methods do not close over the class namespace.
                    local = dict(environment)
                    yield from statements(node.body, local, set(stars), closure)
                else:
                    args = (arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg))
                    local, stable = scope(node.body, closure, args)
                    yield from statements(node.body, local, set(stars), stable)
                continue
            if isinstance(node, (ast.If, ast.While, ast.For, ast.AsyncFor, ast.Try, ast.TryStar)):
                if isinstance(node, (ast.If, ast.While)):
                    yield from expression(node.test, environment, stars, closure)
                elif isinstance(node, (ast.For, ast.AsyncFor)):
                    yield from expression(node.iter, environment, stars, closure)
                branches = [node.body, node.orelse]
                if isinstance(node, (ast.Try, ast.TryStar)):
                    branches += [handler.body for handler in node.handlers]
                states = []
                for index, branch in enumerate(branches):
                    branch_env, branch_stars = dict(environment), set(stars)
                    if index == 0 and isinstance(node, (ast.For, ast.AsyncFor)):
                        branch_env.update(dict.fromkeys(names(node.target)[0]))
                    if isinstance(node, (ast.Try, ast.TryStar)) and index >= 2:
                        handler = node.handlers[index - 2]
                        if handler.name:
                            branch_env[handler.name] = None
                    yield from statements(branch, branch_env, branch_stars, closure)
                    states.append((branch_env, branch_stars))
                for name in set().union(*(set(state) for state, _ in states)):
                    values = [state.get(name) for state, _ in states]
                    environment[name] = values[0] if all(value == values[0] for value in values) else None
                stars.intersection_update(*(state for _, state in states))
                if isinstance(node, (ast.Try, ast.TryStar)):
                    yield from statements(node.finalbody, environment, stars, closure)
                continue
            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    yield from expression(item.context_expr, environment, stars, closure)
                    if item.optional_vars is not None:
                        environment.update(dict.fromkeys(names(item.optional_vars)[0]))
                yield from statements(node.body, environment, stars, closure)
                continue
            if isinstance(node, ast.Match):
                yield from expression(node.subject, environment, stars, closure)
                for case in node.cases:
                    local = {**environment, **dict.fromkeys(names(case.pattern)[0])}
                    if case.guard is not None:
                        yield from expression(case.guard, local, stars, closure)
                    yield from statements(case.body, local, set(stars), closure)
                environment.update(dict.fromkeys(names(node)[0]))
                continue
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                environment.update(dict.fromkeys(node.names))
                continue
            yield from expression(node, environment, stars, closure)
            environment.update(dict.fromkeys(names(node)[0]))

    _, stable = scope(tree.body, {})
    yield from statements(tree.body, {}, set(), stable)


def _callable_import_paths(tree, imports, entry):
    """Follow imported calls in one invoked body and explicit local callees.

    Lexical providers remain material, but a nested declaration is not a call
    edge. Constructor dispatch and dynamically selected local callees remain
    unresolved instead of visiting every method or helper in the closure.
    """
    local_calls = []
    imported = defaultdict(list)
    for call, parts in _called_imports(tree, imports, local_calls=local_calls):
        imported[call].append(parts)
    local = dict(local_calls)
    calls, unresolved, seen = [], [], set()
    pending = deque([(entry, ())])
    while pending:
        declaration, path = pending.popleft()
        if declaration in seen:
            continue
        seen.add(declaration)
        if isinstance(declaration, ast.ClassDef):
            unresolved.append((declaration, 'class_constructor_transitive_calls_unresolved'))
            continue
        if isinstance(declaration, ast.AsyncFunctionDef):
            unresolved.append((declaration, 'async_callable_requires_await'))
            continue
        if declaration.decorator_list:
            unresolved.append((declaration, 'decorated_callable_body_unresolved'))
            continue
        # Calling a generator function creates an iterator. This resolver does
        # not prove a resume/consumption edge, so its body is not activated.
        scan, generator = list(declaration.body), False
        while scan:
            node = scan.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            generator |= isinstance(node, (ast.Yield, ast.YieldFrom))
            scan.extend(ast.iter_child_nodes(node))
        if generator:
            unresolved.append((declaration, 'generator_callable_requires_resume'))
            continue
        nodes = list(reversed(declaration.body))
        while nodes:
            node = nodes.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                eager = _definition_evaluations(node)
                if isinstance(node, ast.ClassDef):
                    eager += node.body
                elif not isinstance(node, ast.Lambda):
                    if node.returns is not None or any(argument.annotation is not None
                            for argument in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
                                             *([node.args.vararg] if node.args.vararg else []),
                                             *([node.args.kwarg] if node.args.kwarg else [])]):
                        unresolved.append((node, 'annotation_evaluation_unresolved'))
                for decorator in (node.decorator_list if not isinstance(node, ast.Lambda) else ()):
                    unresolved.append((decorator, 'implicit_decorator_call_unresolved'))
                nodes.extend(reversed(eager))
                continue
            if isinstance(node, ast.GeneratorExp):
                # Only the outermost iterable is evaluated at construction.
                nodes.append(node.generators[0].iter)
                unresolved.append((node, 'generator_expression_requires_iteration'))
                continue
            if isinstance(node, ast.AnnAssign):
                unresolved.append((node.annotation, 'annotation_evaluation_unresolved'))
                nodes.extend([node.target, *([] if node.value is None else [node.value])])
                continue
            nodes.extend(reversed(list(ast.iter_child_nodes(node))))
            if not isinstance(node, ast.Call):
                continue
            for parts in imported[node]:
                calls.append((node, parts, path))
            if node in local:
                target = local[node]
                pending.append((target, (*path, (node, target))))
            elif not imported[node]:
                unresolved.append((node, 'local_callee_body_unresolved'))
    return calls, unresolved


def source_callable_paths(program):
    """Revalidate frozen source-declaration paths against their owned text.

    Returned ranges address the closed program text. This shares the same
    callable traversal as fresh Python donor recovery; it does not reinterpret
    a whole lexical closure as the invoked body's execution scope.
    """
    try:
        tree = ast.parse(program['text'])
    except SyntaxError as error:
        return {'calls': [], 'unresolved': [{'reason': 'python_source_syntax', 'detail': str(error)}]}
    offsets = [0]
    for line in program['text'].splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line.encode()))

    def span(node):
        return (offsets[node.lineno - 1] + node.col_offset,
                offsets[node.end_lineno - 1] + node.end_col_offset)

    start, end = program['body_range']
    offset, body = 0, None
    for begin, stop in program['ranges']:
        if begin <= start < end <= stop:
            body = offset + start - begin, offset + end - begin
            break
        offset += stop - begin + 1
    declarations = [node for node in ast.walk(tree)
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and span(node) == body]
    if len(declarations) != 1:
        return {'calls': [], 'unresolved': [{'reason': 'invoked_declaration_not_bound', 'range': body}]}
    calls, unresolved = _callable_import_paths(tree, _import_bindings, declarations[0])
    return {'calls': [{'range': span(call), 'api': parts,
                       'local_call_path': [{'call_range': span(site), 'definition_range': span(target)}
                                           for site, target in path]}
                      for call, parts, path in calls],
            'unresolved': [{'reason': reason, 'range': span(node)} for node, reason in unresolved]}


class PythonSourceIndex:
    """Resolve Python imports in one submitted view, parsing reached sources only.

    Exact historical sources have their own AST cache. Loading one does not
    select it as the canonical import provider or merge different versions.
    """

    def __init__(self, sources, submitted_sha):
        self.sources = sources
        self.paths = {}
        for sid, source in sources.items():
            path = source['path']
            if path.endswith('.py') and submitted_sha.get(path) == source['sha256']:
                if path not in self.paths or sid < self.paths[path]:
                    self.paths[path] = sid
        self.modules = defaultdict(set)
        for path in self.paths:
            parts = list(PurePosixPath(path).parts)
            parts[-1] = parts[-1][:-3]
            if parts[-1] == '__init__':
                parts.pop()
            for start in range(1, len(parts)):
                self.modules[tuple(parts[start:])].add(path)
        self.parsed, self.source_parsed = {}, {}
        self._source_parents, self._source_calls = {}, {}
        self.unresolved = []

    def module_path(self, name):
        matches = self.modules[tuple(name)]
        if len(matches) == 1:
            return next(iter(matches))
        if matches:
            self.unresolved.append({'kind': 'ambiguous_python_module', 'module': name,
                                    'paths': sorted(matches)})
        return None

    def file_module(self, candidate):
        matches = [path for path in [candidate + '.py', candidate + '/__init__.py'] if path in self.paths]
        return matches[0] if len(matches) == 1 else None

    def imports(self, node, path):
        if isinstance(node, ast.Import):
            return _import_bindings(node)
        if node.level:
            package = PurePosixPath(path).parent
            for _ in range(node.level - 1):
                package = package.parent
            candidate = str(package.joinpath(*(node.module or '').split('.')))
            target = ('@file:' + (self.file_module(candidate) or candidate),)
        else:
            target = tuple((node.module or '').split('.'))
        return _import_bindings(node, target)

    def load(self, path):
        if path not in self.parsed:
            self.parsed[path] = self.load_source(self.paths[path])
        return self.parsed[path]

    def load_source(self, sid):
        if sid not in self.source_parsed:
            source = self.sources[sid]
            path, text = source['path'], source['text']
            try:
                tree = ast.parse(text)
            except SyntaxError as error:
                self.unresolved.append({'kind': 'python_source_syntax', 'source': sid,
                                        'reason': str(error)})
                self.source_parsed[sid] = None
            else:
                bindings, stars, exports = {}, [], None
                for node in tree.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        bindings[node.name] = ('definition', node)
                    elif isinstance(node, (ast.Import, ast.ImportFrom)):
                        for name, target in self.imports(node, path).items():
                            if name == '*':
                                for existing in bindings:
                                    bindings[existing] = ('unknown', node)
                                stars.append(target[:-1])
                            else:
                                bindings[name] = ('import', target)
                    else:
                        names = _bound_names(node)
                        for name in names:
                            bindings[name] = ('assignment', node)
                        if '__all__' in names:
                            try:
                                value = ast.literal_eval(node.value) if isinstance(node, ast.Assign) else None
                            except (ValueError, TypeError):
                                value = None
                            exports = (set(value) if isinstance(value, (list, tuple))
                                       and all(isinstance(item, str) for item in value) else False)
                        elif any(isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                                 and _dotted(child.func.value) == ('__all__',)
                                 for child in ast.walk(node)):
                            exports = False
                offsets = [0]
                for line in text.splitlines(keepends=True):
                    offsets.append(offsets[-1] + len(line.encode()))
                self.source_parsed[sid] = tree, bindings, stars, exports, offsets
        return self.source_parsed[sid]

    def source_span(self, sid, node):
        offsets = self.load_source(sid)[4]
        return [offsets[node.lineno - 1] + node.col_offset,
                offsets[node.end_lineno - 1] + node.end_col_offset]

    def span(self, path, node):
        return self.source_span(self.paths[path], node)

    def source_parents(self, sid):
        if sid not in self._source_parents:
            tree = self.load_source(sid)[0]
            self._source_parents[sid] = {child: node for node in ast.walk(tree)
                                         for child in ast.iter_child_nodes(node)}
        return self._source_parents[sid]

    def source_calls(self, sid, *, builtin_names=frozenset()):
        key = sid, builtin_names
        if key not in self._source_calls:
            data = self.load_source(sid)
            grouped = defaultdict(set)
            if data is not None:
                path = self.sources[sid]['path']
                for call, parts in _called_imports(data[0], lambda node: self.imports(node, path),
                                                   builtin_names=builtin_names):
                    grouped[call].add(parts)
            calls = {}
            for call, parts in grouped.items():
                if len(parts) == 1:
                    calls[call] = next(iter(parts))
                else:
                    self.unresolved.append({'kind': 'ambiguous_python_call_import', 'call_source': sid,
                                            'call_range': self.source_span(sid, call)})
            self._source_calls[key] = calls
        return self._source_calls[key]

    def exported(self, path, name):
        data = self.load(path)
        return (data is not None and data[3] is not False
                and (name in data[3] if data[3] is not None else not name.startswith('_')))

    def resolve(self, parts, chain=(), seen=()):
        if '*' in parts:
            index = parts.index('*')
            prefix, tail = parts[:index], parts[index + 1:]
            path = (prefix[0][6:] if len(prefix) == 1 and prefix[0].startswith('@file:')
                    else self.module_path(prefix))
            return self.symbol(path, tail, chain, seen) if path in self.paths and self.exported(path, tail[0]) else []
        if parts[0].startswith('@file:'):
            return self.symbol(parts[0][6:], parts[1:], chain, seen)
        for size in range(len(parts) - 1, 0, -1):
            path = self.module_path(parts[:size])
            if path is not None:
                return self.symbol(path, parts[size:], chain, seen)
        return []

    def symbol(self, path, names, chain, seen):
        if path not in self.paths or not names:
            return []
        data = self.load(path)
        if data is None:
            return []
        tree, bindings, stars, _, _ = data
        name, tail = names[0], names[1:]
        step = {'source': self.paths[path], 'path': path, 'name': name}
        # A missing submodule can send its re-export back to the same package
        # binding with a growing suffix. Revisiting an alias is productive only
        # when it consumes attributes, as in module.self.self.function().
        if any(p == path and n == name and remaining <= len(tail) for p, n, remaining in seen):
            self.unresolved.append({'kind': 'python_import_resolution_cycle', **step})
            return []
        chain, seen = (*chain, step), (*seen, (path, name, len(tail)))
        if name in bindings:
            kind, value = bindings[name]
            if kind == 'import':
                return self.resolve((*value, *tail), chain, seen)
            if kind == 'definition':
                return [(path, name, value, value, None, chain)] if not tail else []
            if (not tail and isinstance(value, ast.Assign) and len(value.targets) == 1
                    and isinstance(value.targets[0], ast.Name) and isinstance(value.value, ast.Call)
                    and isinstance(value.value.func, ast.Name)):
                classes = [node for node in tree.body if isinstance(node, ast.ClassDef)
                           and node.name == value.value.func.id and node.lineno < value.lineno]
                binding = bindings.get(value.value.func.id)
                if len(classes) == 1 and binding == ('definition', classes[0]):
                    methods = [node for node in classes[0].body
                               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                               and node.name == '__call__']
                    if len(methods) == 1:
                        step['callable_export_range'] = self.span(path, value)
                        return [(path, classes[0].name + '.__call__', methods[0], classes[0], value, chain)]
            return []
        if path.endswith('/__init__.py'):
            target_path = self.file_module(str(PurePosixPath(path).parent / name))
            if target_path is not None and tail:
                return self.symbol(target_path, tail, chain, seen)
        found = []
        for target in stars:
            found.extend(self.resolve((*target, '*', *names), chain, seen))
        unique = {(item[0], item[2].lineno, item[2].col_offset): item for item in found}
        if len(unique) > 1:
            self.unresolved.append({'kind': 'ambiguous_python_export', **step})
            return []
        return list(unique.values())


def recover_python_declarations(programs, sources, submitted_sha):
    """Return declaration donors, rooted import/call paths and parse failures."""
    index = PythonSourceIndex(sources, submitted_sha)
    paths, parsed, unresolved = index.paths, index.parsed, index.unresolved
    imports, load, span, resolve = index.imports, index.load, index.span, index.resolve
    indexes, donors, locations, graph, entries = {}, {}, {}, {}, {}
    connections = []

    def donor(item):
        path, name, node, dependency, assignment, chain = item
        sid, source = paths[path], sources[paths[path]]
        start, end = span(path, node)
        export_key = '' if assignment is None else ':export:' + ':'.join(map(str, span(path, assignment)))
        identity = hashlib.sha256((sid + '\0definition:' + str(start) + ':' + str(end) + export_key).encode()).hexdigest()
        if identity not in donors:
            raw = source['text'].encode()
            if sid not in indexes:
                indexes[sid] = _source_index(path, raw)
            ranges = _closure(indexes[sid], *span(path, dependency))
            if assignment is not None:
                ranges = _merge_ranges([*ranges, span(path, assignment)])
            donors[identity] = {'id': identity, 'source': sid, 'path': path,
                                'sha256': source['sha256'], 'name': name,
                                'kind': 'source_declaration', 'ranges': ranges,
                                'body_range': [start, end],
                                'text': '\n'.join(raw[a:b].decode() for a, b in ranges),
                                'carrier_ids': [], 'execution_actions': [],
                                'support_sources': [sid], 'parts': [],
                                'basis': 'imported_declaration_and_same_source_lexical_providers'}
            locations[identity] = path
            entries[identity] = node
        return identity

    def call_edges(tree, path, call_source, offsets=None, ranges=None, entry=None):
        grouped = defaultdict(list)
        if entry is None:
            calls = [(call, parts, ()) for call, parts in _called_imports(tree, lambda node: imports(node, path))]
        else:
            calls, issues = _callable_import_paths(tree, lambda node: imports(node, path), entry)
            unresolved.extend({'kind': 'python_source_call_path', 'call_source': call_source,
                               'range': span(path, node), 'reason': reason} for node, reason in issues)
        for call, parts, local_path in calls:
            call_range = ([offsets[call.lineno - 1] + call.col_offset,
                           offsets[call.end_lineno - 1] + call.end_col_offset]
                          if offsets is not None else span(path, call))
            if ranges is not None and not any(a <= call_range[0] and call_range[1] <= b for a, b in ranges):
                continue
            for item in resolve(parts):
                grouped[tuple(call_range)].append((parts, item, local_path))
        for call_range, matches in grouped.items():
            unique = {(item[0], tuple(span(item[0], item[2])),
                       None if item[4] is None else tuple(span(item[0], item[4]))): (parts, item, local_path)
                      for parts, item, local_path in matches}
            if len(unique) > 1:
                unresolved.append({'kind': 'ambiguous_python_call_import',
                                   'call_source': call_source, 'call_range': list(call_range)})
                continue
            for parts, item, local_path in unique.values():
                identity = donor(item)
                yield {'B': identity, 'api': '.'.join(part for part in parts if part != '*'), 'resolution': item[-1],
                       'call_source': call_source, 'call_range': list(call_range),
                       'definition_range': donors[identity]['body_range'],
                       'local_call_path': [{'call_range': span(path, site), 'definition_range': span(path, target)}
                                           for site, target in local_path]}

    def downstream(identity):
        if identity not in graph:
            path = locations[identity]
            graph[identity] = list(call_edges(load(path)[0], path, paths[path],
                                               ranges=donors[identity]['ranges'], entry=entries[identity]))
        return graph[identity]

    for program in programs:
        if not program['path'].endswith('.py'):
            continue
        try:
            tree = ast.parse(program['text'])
        except SyntaxError as error:
            unresolved.append({'kind': 'python_validation_syntax', 'program': program['id'],
                               'reason': str(error)})
            continue
        offsets = [0]
        for line in program['text'].splitlines(keepends=True):
            offsets.append(offsets[-1] + len(line.encode()))
        queue = deque((edge,) for edge in call_edges(tree, program['path'],
                                                    {'program': program['id']}, offsets))
        visited = set()
        while queue:
            route = queue.popleft()
            edge, identity = route[-1], route[-1]['B']
            if identity in visited:
                continue
            visited.add(identity)
            connections.append({'kind': 'imported_operation_definition', 'A': program['id'],
                                'B': identity, 'api': route[0]['api'], 'definition_api': edge['api'],
                                'resolution': edge['resolution'],
                                'call_range': route[0]['call_range'],
                                'definition_range': edge['definition_range'],
                                'depth': len(route), 'definition_path': list(route),
                                'certainty': 'static_import_dependency_path_to_submitted_definition'})
            queue.extend((*route, child) for child in downstream(identity) if child['B'] not in visited)
    return {'programs': list(donors.values()), 'connections': connections, 'unresolved': unresolved,
            'metrics': {'parsed_modules': len(parsed), 'declarations': len(donors),
                        'dependency_edges': sum(len(edges) for edges in graph.values()),
                        'rooted_connections': len(connections),
                        'max_depth': max((edge['depth'] for edge in connections), default=0)}}
