"""Source-bound Python file consumers and transferable input/observation ports.

Constructor and source identity establish eligibility only. Conditions come
from actual file writes or observed exact-version reads; driver rows additionally
require a result observation. Canonical submitted API intent never establishes
historical implementation versions or dynamic object identity.
"""
import ast
from collections import defaultdict, deque
import hashlib
import json
from pathlib import PurePosixPath

from .execution_input_ports import input_structure, _material_bytes
from .python_source_links import PythonSourceIndex, _bound_names, _dotted
from .validation_programs import _SourcePool


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _owner(index, sid, node, kind=(ast.FunctionDef, ast.AsyncFunctionDef)):
    parent = index.source_parents(sid).get(node)
    while parent is not None and not isinstance(parent, kind):
        parent = index.source_parents(sid).get(parent)
    return parent


def _selected(program, index):
    sid = program['source']
    data = index.load_source(sid)
    if data is None:
        return []
    return [node for node in ast.walk(data[0]) if hasattr(node, 'lineno') and any(
        start <= index.source_span(sid, node)[0] < index.source_span(sid, node)[1] <= end
        for start, end in program['ranges'])]


def _entry_function(program, index, nodes):
    begin, end = program['body_range']
    raw = index.sources[program['source']]['text'].encode()
    matches = [node for node in nodes if isinstance(node, ast.FunctionDef)
               and index.source_span(program['source'], node)[1] == end
               and begin <= index.source_span(program['source'], node)[0]
               and not raw[begin:index.source_span(program['source'], node)[0]].strip()]
    return matches[0] if len(matches) == 1 else None


def _assigns(node, receiver):
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor)):
        targets = [node.target]
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        targets = [item.optional_vars for item in node.items if item.optional_vars is not None]
    elif len(receiver) == 1 and isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef,
                                                ast.AsyncFunctionDef, ast.ClassDef)):
        return receiver[0] in _bound_names(node)
    else:
        return False
    if len(receiver) == 1:
        return any(receiver[0] in _bound_names(target) for target in targets)
    return any(_dotted(target) == receiver for target in targets)


def _body_issue(index, sid, function):
    if isinstance(function, ast.AsyncFunctionDef):
        return 'async_callable_requires_await'
    if function.decorator_list:
        return 'decorated_callable_body_unresolved'
    if any(isinstance(node, (ast.Yield, ast.YieldFrom)) and _owner(index, sid, node) is function
           for node in ast.walk(function)):
        return 'generator_callable_requires_resume'
    return None


class _ScopeFlow:
    """Definitions at uses and mandatory prior calls in one Python scope.

    Assignments kill earlier bindings. Branches merge definition alternatives;
    a use is resolved only when one definition reaches it. Nested definitions
    are separate scopes. This deliberately does not infer dynamic call effects.
    """

    def __init__(self, index, sid, scope):
        self.index, self.sid, self.scope = index, sid, scope
        self.at, self.before_calls, self.exits = {}, {}, []
        env = {arg.arg: frozenset({arg}) for arg in ast.walk(scope.args) if isinstance(arg, ast.arg)} if isinstance(
            scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else {}
        _, calls, alive = self.block(scope.body, env, set())
        if alive:
            self.exits.append(frozenset(calls))
        self.exit_calls = set.intersection(*(set(calls) for calls in self.exits)) if self.exits else set()

    def definition(self, node, name=None):
        values = self.definitions(node, name)
        return next(iter(values)) if len(values) == 1 and None not in values else None

    def definitions(self, node, name=None):
        name = node.id if name is None and isinstance(node, ast.Name) else name
        return self.at.get(node, {}).get(name, frozenset({None}))

    def precedes(self, call, node):
        return call in self.before_calls.get(node, ())

    def record(self, node, env, calls):
        self.at[node] = dict(env)
        self.before_calls[node] = frozenset(calls)

    def bind(self, target, definition, env):
        if isinstance(target, ast.Name):
            env[target.id] = frozenset({definition})
        elif isinstance(target, (ast.Tuple, ast.List)):
            for child in target.elts:
                self.bind(child, definition, env)

    def expression(self, node, env, calls):
        if node is None:
            return
        self.record(node, env, calls)
        if isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, ast.NamedExpr):
            self.expression(node.value, env, calls)
            self.bind(node.target, node, env)
            return
        if isinstance(node, ast.IfExp):
            self.expression(node.test, env, calls)
            states = []
            for branch in (node.body, node.orelse):
                local, prior = dict(env), set(calls)
                self.expression(branch, local, prior)
                states.append((local, prior))
            merged, prior = self.merge(states)
            env.clear()
            env.update(merged)
            calls.intersection_update(prior)
            return
        if isinstance(node, ast.BoolOp):
            self.expression(node.values[0], env, calls)
            for value in node.values[1:]:
                local, prior = dict(env), set(calls)
                self.expression(value, local, prior)
                merged, guaranteed = self.merge([(env, calls), (local, prior)])
                env.clear()
                env.update(merged)
                calls.intersection_update(guaranteed)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            local = dict(env)
            self.expression(node.generators[0].iter, local, calls)
            if isinstance(node, ast.GeneratorExp):
                return
            for position, generator in enumerate(node.generators):
                if position:
                    self.expression(generator.iter, local, set(calls))
                self.bind(generator.target, generator, local)
                for condition in generator.ifs:
                    self.expression(condition, local, set(calls))
            for child in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
                self.expression(child, local, set(calls))
            for child in ast.walk(node):
                if isinstance(child, ast.NamedExpr):
                    for name in _bound_names(child.target):
                        env[name] = env.get(name, frozenset({None})) | {child}
            return
        for child in ast.iter_child_nodes(node):
            self.expression(child, env, calls)
        if isinstance(node, ast.Call):
            calls.add(node)

    @staticmethod
    def merge(states):
        env = {}
        for key in {key for state, _ in states for key in state}:
            env[key] = frozenset().union(*(state.get(key, frozenset({None})) for state, _ in states))
        calls = set.intersection(*(set(calls) for _, calls in states)) if states else set()
        return env, calls

    def block(self, body, env, calls):
        for statement in body:
            self.record(statement, env, calls)
            if isinstance(statement, ast.Assign):
                self.expression(statement.value, env, calls)
                for target in statement.targets:
                    self.bind(target, statement, env)
            elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
                self.expression(statement.value, env, calls)
                self.bind(statement.target, statement, env)
            elif isinstance(statement, ast.Expr):
                self.expression(statement.value, env, calls)
            elif isinstance(statement, (ast.Return, ast.Raise)):
                self.expression(statement.value if isinstance(statement, ast.Return) else statement.exc, env, calls)
                if isinstance(statement, ast.Return):
                    self.exits.append(frozenset(calls))
                return env, calls, False
            elif isinstance(statement, (ast.With, ast.AsyncWith)):
                for item in statement.items:
                    self.expression(item.context_expr, env, calls)
                    if item.optional_vars is not None:
                        self.bind(item.optional_vars, statement, env)
                env, calls, alive = self.block(statement.body, env, calls)
                if not alive:
                    return env, calls, False
            elif isinstance(statement, ast.If):
                self.expression(statement.test, env, calls)
                branches = (statement.body, statement.orelse)
                if isinstance(statement.test, ast.Constant):
                    branches = (statement.body if statement.test.value else statement.orelse,)
                outcomes = [self.block(branch, dict(env), set(calls)) for branch in branches]
                states = [(state, prior) for state, prior, alive in outcomes if alive]
                if not states:
                    return env, calls, False
                env, calls = self.merge(states)
            elif isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
                self.expression(statement.test if isinstance(statement, ast.While) else statement.iter, env, calls)
                local = dict(env)
                if not isinstance(statement, ast.While):
                    self.bind(statement.target, statement, local)
                after, prior, alive = self.block(statement.body, local, set(calls))
                env, calls = self.merge([(env, calls), (after, prior)] if alive else [(env, calls)])
                breaks = [node for node in ast.walk(statement) if isinstance(node, ast.Break)
                          and _owner(self.index, self.sid, node, (ast.For, ast.AsyncFor, ast.While)) is statement]
                if not breaks:
                    env, calls, alive = self.block(statement.orelse, env, calls)
                    if not alive:
                        return env, calls, False
                else:
                    for branch in statement.orelse:
                        for name in _bound_names(branch):
                            env[name] = env.get(name, frozenset({None})) | {branch}
            elif isinstance(statement, ast.Try):
                normal = self.block(statement.body, dict(env), set(calls))
                if normal[2]:
                    normal = self.block(statement.orelse, normal[0], normal[1])
                outcomes = [normal]
                outcomes.extend(self.block(handler.body, dict(env), set(calls)) for handler in statement.handlers)
                states = [(state, prior) for state, prior, alive in outcomes if alive]
                if not states:
                    return env, calls, False
                env, calls = self.merge(states)
                env, calls, alive = self.block(statement.finalbody, env, calls)
                if not alive:
                    return env, calls, False
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                env[statement.name] = frozenset({statement})
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                for name in _bound_names(statement):
                    env[name] = frozenset({statement})
            elif isinstance(statement, ast.Delete):
                for target in statement.targets:
                    for name in _bound_names(target):
                        env[name] = frozenset({None})
            elif isinstance(statement, (ast.Break, ast.Continue)):
                return env, calls, False
            elif isinstance(statement, ast.Assert):
                self.expression(statement.test, env, calls)
            else:
                for name in _bound_names(statement):
                    env[name] = env.get(name, frozenset({None})) | {statement}
        return env, calls, True


def _scope_flow(index, sid, node, cache):
    scope = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else _owner(index, sid, node)
    scope = index.load_source(sid)[0] if scope is None else scope
    key = sid, scope
    if key not in cache:
        cache[key] = _ScopeFlow(index, sid, scope)
    return cache[key]


def _open_mode(call):
    supplied = [call.args[1]] if len(call.args) > 1 else []
    supplied.extend(keyword.value for keyword in call.keywords if keyword.arg == 'mode')
    if not supplied:
        return 'r'
    if len(supplied) != 1 or not isinstance(supplied[0], ast.Constant) or not isinstance(supplied[0].value, str):
        return None
    return supplied[0].value


def _python_launches(program, index, pool, unresolved, flows):
    """One implementation for entry-source recovery and consumer projection."""
    if program['kind'] == 'validation_input' or not program['path'].endswith('.py'):
        return []
    sid = program['source']
    launches = [call for call, parts in index.source_calls(sid).items()
                if parts == ('subprocess', 'Popen') and call.args and any(
                    start <= index.source_span(sid, call)[0]
                    < index.source_span(sid, call)[1] <= end
                    for start, end in program['ranges'])]
    if not launches:
        return []
    nodes = _selected(program, index)
    entry = _entry_function(program, index, nodes)
    module_entry = program['name'] == '<program>'
    def receipt(node):
        if sid not in pool.sources:
            source = index.sources[sid]
            pool.sources[sid] = {**source, 'raw': source['text'].encode()}
        return pool.receipt(sid, index.source_span(sid, node))
    result = []
    for call in launches:
        expressions = []
        owner = _owner(index, sid, call)
        issue = None if owner is None else _body_issue(index, sid, owner)
        if issue:
            unresolved.append({'program': program['id'], 'reason': issue, 'callable': receipt(owner)})
            continue
        if isinstance(call.args[0], (ast.List, ast.Tuple)) and (owner is entry or owner is None and module_entry):
            expressions.append((call.args[0], call, None))
        elif isinstance(call.args[0], ast.Name) and isinstance(owner, ast.FunctionDef):
            cls = _owner(index, sid, owner, ast.ClassDef)
            formals = [a.arg for a in owner.args.args]
            declarations = [] if cls is None else [n for n in cls.body if isinstance(n, ast.FunctionDef)
                                                   and n.name == owner.name]
            if (len(declarations) == 1 and declarations[0] is owner and call.args[0].id in formals
                    and formals.index(call.args[0].id) > 0):
                position = formals.index(call.args[0].id) - 1
                flow = _scope_flow(index, sid, call, flows)
                if flow.definition(call.args[0]) is not owner.args.args[position + 1]:
                    unresolved.append({'program': program['id'], 'reason': 'launch_argv_definition_changed',
                                       'subprocess_constructor': receipt(call),
                                       'parameter': receipt(owner.args.args[position + 1])})
                    continue
                for site in nodes:
                    if (isinstance(site, ast.Call) and _dotted(site.func) == (formals[0], owner.name)
                            and _owner(index, sid, site, ast.ClassDef) is cls
                            and _owner(index, sid, site) is entry and position < len(site.args)):
                        expressions.append((site.args[position], site, owner))
        emitted = False
        for expression, site, helper in expressions:
            if (not isinstance(expression, (ast.List, ast.Tuple)) or not expression.elts
                    or not all(isinstance(n, ast.Constant) and isinstance(n.value, str) for n in expression.elts)):
                continue
            result.append({'program': program['id'], 'argv': [n.value for n in expression.elts],
                           'argv_call': receipt(site), 'helper': None if helper is None else receipt(helper),
                           'subprocess_constructor': receipt(call)})
            emitted = True
        if not emitted:
            unresolved.append({'program': program['id'], 'reason': 'literal_Popen_argv_or_invoked_helper_not_bound',
                               'subprocess_constructor': receipt(call)})
    return result


def python_launch_requests(programs, sources):
    """Return exact literal Python launches before console sources are restored.

    The source-data owner may resolve these argv entrypoints against its saved
    catalog. This function never reads that catalog or the filesystem.
    """
    index = PythonSourceIndex(sources, {})
    owning = {p['source'] for p in programs if p['kind'] != 'validation_input' and p['path'].endswith('.py')}
    pool = _SourcePool({sid: {**sources[sid], 'raw': sources[sid]['text'].encode()} for sid in owning})
    unresolved = []
    flows = {}
    requests = [request for program in programs for request in _python_launches(program, index, pool, unresolved, flows)]
    return {'requests': requests, 'unresolved': [*unresolved, *index.unresolved]}


class _ConsumerPorts:
    def __init__(self, programs, analyses, projection, sources, submitted_sha, executions):
        self.programs = programs
        self.analyses = analyses
        self.sources = sources
        self.executions = executions
        self.index = PythonSourceIndex(sources, submitted_sha)
        self.pool = _SourcePool({})
        self.by_id = {program['id']: program for program in programs}
        self.original = {p['id']: rows for p, rows in zip(programs, projection['programs'], strict=True)}
        self.analysis = {p['id']: row for p, row in zip(programs, analyses, strict=True)}
        self.unknown, self.slots, self.rows = [], {}, defaultdict(list)
        self.protocols, self.endpoints, self.cli_cache = {}, defaultdict(list), {}
        self.constructors = defaultdict(list)
        self.flows = {}

    def resolve(self, parts):
        matches = self.index.resolve(tuple(parts))
        if len(matches) != 1:
            return None
        path, _, node, _, _, _ = matches[0]
        return self.index.paths[path], node

    def class_key(self, sid, node):
        source = self.sources[sid]
        return source['path'], source['sha256'], tuple(self.span(sid, node))

    def material_span(self, program, sid, node):
        if sid != program['source']:
            return None
        start, end = self.span(sid, node)
        offset = 0
        for begin, stop in program['ranges']:
            if begin <= start < end <= stop:
                return [offset + start - begin, offset + end - begin]
            offset += stop - begin + 1
        return None

    def constructor_rows(self, program, sid, call):
        span = self.material_span(program, sid, call)
        occurrences = [o for o in self.analysis[program['id']]['occurrences'] if list(o['range']) == span]
        return [row for occurrence in occurrences
                for row in self.original[program['id']].get(occurrence['api'], ())
                if span in [list(r) for r in row['receipt']['operation_ranges']]]

    def collect_constructors(self):
        if not self.protocols:
            return
        for program in self.programs:
            if program['kind'] == 'validation_input' or not program['path'].endswith('.py'):
                continue
            sid = program['source']
            if self.index.load_source(sid) is None:
                continue
            imported = self.index.source_calls(sid)
            nodes = self.selected(program)
            protocols = {(p['key'][3], p['key'][4]) for p in self.protocols.values()}
            for assignment in nodes:
                if (not isinstance(assignment, ast.Assign) or len(assignment.targets) != 1
                        or not isinstance(assignment.value, ast.Call) or assignment.value not in imported):
                    continue
                receiver = _dotted(assignment.targets[0])
                methods = [n.func.attr for n in sorted((n for n in nodes if isinstance(n, ast.Call)
                           and isinstance(n.func, ast.Attribute) and _dotted(n.func.value) == receiver),
                           key=lambda n: self.span(sid, n))]
                if not any(pair in protocols for pair in zip(methods, methods[1:])):
                    continue
                resolved = self.resolve(imported[assignment.value])
                if resolved is None or not isinstance(resolved[1], ast.ClassDef):
                    continue
                class_sid, cls = resolved
                if not _dotted(assignment.targets[0]):
                    self.unknown.append({'program': program['id'], 'reason': 'constructor_receiver_pattern_unsupported',
                                         'constructor': self.receipt(sid, assignment)})
                    continue
                self.constructors[program['id']].append({'node': assignment, 'class_source': class_sid,
                    'class_node': cls, 'key': self.class_key(class_sid, cls),
                    'rows': self.constructor_rows(program, sid, assignment.value)})

    def cli_entry(self, argv):
        if '-m' in argv:
            position = argv.index('-m')
            if position + 1 == len(argv):
                self.unknown.append({'reason': 'python_module_argument_missing', 'argv': argv})
                return None
            path = self.index.module_path((*argv[position + 1].split('.'), '__main__'))
            if path is None:
                self.unknown.append({'reason': 'python_module_entry_source_missing', 'argv': argv})
                return None
            sid = self.index.paths[path]
            path_basis = 'submitted_module_entry_static_intent'
        else:
            executable = PurePosixPath(argv[0])
            candidates = [(sid, s) for sid, s in self.sources.items()
                          if (s['path'] == str(executable) if executable.is_absolute()
                              else PurePosixPath(s['path']).name == executable.name)]
            versions = {(s['path'], s['sha256']) for _, s in candidates}
            if len(versions) != 1:
                self.unknown.append({'reason': 'console_entry_source_missing' if not versions
                                     else 'console_entry_source_ambiguous', 'argv': argv,
                                     'captured_versions': sorted(versions)})
                return None
            sid, source = min(candidates, key=lambda item: item[0])
            if not source['text'].startswith('#!') or 'python' not in source['text'].splitlines()[0]:
                self.unknown.append({'reason': 'console_entry_language_unsupported', 'argv': argv, 'source': sid})
                return None
            path_basis = 'unique_archived_console_entry_static_intent_PATH_unknown'
        if self.index.load_source(sid) is None:
            return None
        entries = []
        for call, parts in self.index.source_calls(sid).items():
            if self.owner(sid, call, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) is not None:
                continue
            resolved = self.resolve(parts)
            if resolved is not None and isinstance(resolved[1], ast.FunctionDef):
                entries.append((resolved, self.receipt(sid, call)))
        if len(entries) != 1:
            self.unknown.append({'reason': 'CLI_entry_callable_not_unique', 'argv': argv,
                                 'source': sid, 'resolved_callables': len(entries)})
            return None
        (target_sid, function), call = entries[0]
        return {'entry_source': sid, 'entry_call': call, 'callable_source': target_sid,
                'callable': function, 'argv': argv, 'entry_basis': path_basis}

    def cli_protocols(self, entry):
        sid, function = entry['callable_source'], entry['callable']
        issue = _body_issue(self.index, sid, function)
        if issue:
            self.unknown.append({'reason': issue, 'callable': self.receipt(sid, function)})
            return []
        imported = self.index.source_calls(sid)
        answer = []
        for assignment in ast.walk(function):
            if (not isinstance(assignment, ast.Assign) or len(assignment.targets) != 1
                    or not isinstance(assignment.value, ast.Call) or assignment.value not in imported
                    or self.owner(sid, assignment) is not function):
                continue
            resolved = self.resolve(imported[assignment.value])
            if resolved is None or not isinstance(resolved[1], ast.ClassDef):
                continue
            class_sid, cls = resolved
            receiver = _dotted(assignment.targets[0])
            if not receiver:
                continue
            reassignments = [n for n in ast.walk(function) if n is not assignment
                             and self.owner(sid, n) is function and _assigns(n, receiver)]
            if reassignments:
                self.unknown.append({'reason': 'CLI_receiver_reassigned', 'constructor': self.receipt(sid, assignment),
                                     'reassignments': [self.receipt(sid, n) for n in reassignments]})
                continue
            methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
            calls = sorted([n for n in ast.walk(function) if isinstance(n, ast.Call)
                            and isinstance(n.func, ast.Attribute) and _dotted(n.func.value) == receiver
                            and n.func.attr in methods and self.owner(sid, n) is function
                            and self.span(sid, assignment)[0] < self.span(sid, n)[0]], key=lambda n: self.span(sid, n))
            for first, second in zip(calls, calls[1:]):
                if not first.args or not isinstance(first.args[0], ast.Attribute) or second.args or second.keywords:
                    continue
                left, right = methods[first.func.attr], methods[second.func.attr]
                if not left.args.args or not right.args.args:
                    continue
                issues = [(method, _body_issue(self.index, class_sid, method)) for method in (left, right)]
                if any(reason for _, reason in issues):
                    self.unknown.extend({'reason': reason, 'callable': self.receipt(class_sid, method)}
                                        for method, reason in issues if reason)
                    continue
                writes = {n.attr for n in ast.walk(left) if isinstance(n, ast.Attribute)
                          and self.owner(class_sid, n) is left
                          and _dotted(n.value) == (left.args.args[0].arg,) and isinstance(n.ctx, ast.Store)}
                reads = {n.attr for n in ast.walk(right) if isinstance(n, ast.Attribute)
                         and self.owner(class_sid, n) is right
                         and _dotted(n.value) == (right.args.args[0].arg,) and isinstance(n.ctx, ast.Load)}
                fields = sorted(writes & reads)
                if not fields:
                    continue
                key = _digest([self.class_key(class_sid, cls), first.func.attr, second.func.attr, fields])
                protocol = {'key': [self.sources[class_sid]['path'], self.sources[class_sid]['sha256'], cls.name,
                                    first.func.attr, second.func.attr, fields],
                    'class': self.receipt(class_sid, cls), 'constructor': self.receipt(sid, assignment),
                    'calls': [self.receipt(sid, first), self.receipt(sid, second)],
                    'method_definitions': [self.receipt(class_sid, left), self.receipt(class_sid, right)],
                    'state_fields': fields, 'receiver': receiver, 'entry_source': entry['entry_source'],
                    'entry_call': entry['entry_call'], 'callable': self.receipt(sid, function),
                    'entry_basis': entry['entry_basis'], 'dynamic_execution_claim': False}
                answer.append((key, protocol))
        return answer

    def consumer(self, argv):
        key = tuple(argv)
        if key not in self.cli_cache:
            entry = self.cli_entry(argv)
            routes = []
            for identity, protocol in ([] if entry is None else self.cli_protocols(entry)):
                self.protocols.setdefault(identity, protocol)
                route = {field: protocol[field] for field in ['entry_source', 'entry_call', 'callable',
                         'constructor', 'calls', 'receiver', 'entry_basis']}
                routes.append((identity, route))
            if entry is not None and not routes:
                self.unknown.append({'reason': 'CLI_consumer_state_protocol_not_bound', 'argv': argv,
                                     'entry_source': entry['entry_source']})
            self.cli_cache[key] = routes
        return self.cli_cache[key]

    def bind_endpoints(self):
        for program in self.programs:
            if program['kind'] != 'validation_input':
                continue
            for reference in program['execution_refs']:
                execution = self.executions[reference]
                bindings = [binding for binding in execution['input_bindings']
                            if binding['source'] == program['source'] and binding['sha256'] == program['sha256']]
                if execution['build_execution'] or not bindings:
                    continue
                for key, route in self.consumer(execution['argv']):
                    self.endpoints[program['id']].append({'kind': 'observed_input', 'identity': key,
                        'entry_route': route, 'execution': reference, 'argv': execution['argv'],
                        'cwd': execution['cwd'], 'interpreter_version': execution['executable_version'],
                        'input_bindings': bindings, 'historical_dynamic_implementation_version': 'unknown',
                        'dynamic_execution_claim': False})
        for program in self.programs:
            for request in _python_launches(program, self.index, self.pool, self.unknown, self.flows):
                for key, route in self.consumer(request['argv']):
                    self.endpoints[program['id']].append({**request, 'kind': 'bound_CLI_launch',
                        'identity': key, 'entry_route': route, 'dynamic_execution_claim': False})
        self.collect_constructors()
        for program in self.programs:
            sid = program['source']
            constructors = self.constructors[program['id']]
            if not constructors:
                continue
            nodes = self.selected(program)
            for constructor in constructors:
                assignment = constructor['node']
                receiver = _dotted(assignment.targets[0])
                cls = self.owner(sid, assignment, ast.ClassDef)
                function = self.owner(sid, assignment)
                reassignments = [node for node in nodes if node is not assignment and _assigns(node, receiver)
                                 and (self.owner(sid, node, ast.ClassDef) is cls if len(receiver) > 1
                                      else self.owner(sid, node) is function)]
                if reassignments:
                    self.unknown.append({'program': program['id'], 'reason': 'consumer_receiver_reassigned',
                        'constructor': self.receipt(sid, assignment),
                        'reassignments': [self.receipt(sid, n) for n in reassignments]})
                    continue
                calls = sorted([n for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                and _dotted(n.func.value) == receiver and (
                                    len(receiver) > 1 and cls is not None and self.owner(sid, n, ast.ClassDef) is cls
                                    or len(receiver) == 1 and self.owner(sid, n) is function)], key=lambda n: self.span(sid, n))
                for key, protocol in self.protocols.items():
                    cls_receipt = protocol['class']
                    protocol_class = self.node(cls_receipt, ast.ClassDef)
                    if constructor['key'] != self.class_key(cls_receipt['source'], protocol_class):
                        continue
                    first_name, second_name = protocol['key'][3:5]
                    matches = [(left, right) for left, right in zip(calls, calls[1:])
                               if left.func.attr == first_name and right.func.attr == second_name
                               and self.owner(sid, left) is self.owner(sid, right)]
                    for left, right in matches:
                        if self.owner(sid, left) is function and self.span(sid, assignment)[0] >= self.span(sid, left)[0]:
                            continue
                        self.endpoints[program['id']].append({'kind': 'bound_receiver_protocol', 'identity': key,
                            'constructor': self.receipt(sid, assignment),
                            'calls': [self.receipt(sid, left), self.receipt(sid, right)], 'receiver': receiver,
                            'class_identity_basis': 'exact_import_binding_to_submitted_declaration',
                            'dynamic_execution_claim': False})

    def setup(self, program, port):
        assignment = self.node(port['constructor'], ast.Assign)
        rows = self.constructor_rows(program, port['constructor']['source'], assignment.value)
        if len(rows) != 1:
            self.unknown.append({'program': program['id'], 'reason': 'constructor_setup_projection_not_unique',
                                 'constructor': port['constructor'], 'projection_rows': len(rows)})
            return ()
        return rows[0]['ports']

    def build(self):
        self.bind_endpoints()
        for key, protocol in self.protocols.items():
            slot = self.callable_slot(key, protocol)
            if slot is not None:
                self.slots[key] = slot
        for pid, ports in self.endpoints.items():
            program = self.by_id[pid]
            for port in ports:
                slot = self.slots.get(port['identity'])
                if slot is None:
                    continue
                if port['kind'] == 'observed_input':
                    payload = {'text': program['text'], 'path_for_parser': program['path'],
                               'source': program['source'], 'sha256': program['sha256'], 'ranges': program['ranges']}
                    self.append_row(program, slot, payload, [], {'kind': 'observed_file_version_read',
                        'input_bindings': port['input_bindings'], 'execution': port['execution'],
                        'entry_route': port['entry_route'], 'interpreter_version': port['interpreter_version']})
                elif port['kind'] == 'bound_receiver_protocol':
                    payloads = self.writer_inputs(program, port)
                    observers = self.observations(program, port, slot)
                    if not payloads or not observers:
                        self.unknown.append({'program': pid, 'kind': port['kind'],
                            'reason': 'driver_input_writer_or_result_observation_not_bound',
                            'writer_payloads': len(payloads), 'observations': len(observers),
                            'constructor': port['constructor'], 'calls': port['calls']})
                        continue
                    setup = self.setup(program, port)
                    for payload in payloads:
                        self.append_row(program, slot, payload, observers,
                                        {'kind': 'bound_temp_file_writer_and_receiver_protocol', **port}, setup)
                elif port['kind'] == 'bound_CLI_launch':
                    stdio = self.cli_input_observations(program, port, slot)
                    if stdio is None:
                        self.unknown.append({'program': pid, 'kind': port['kind'],
                            'reason': 'CLI_stdin_or_decoded_stdout_return_flow_not_bound',
                            'argv': port['argv'], 'entry_route': port['entry_route'],
                            'helper': port['helper'], 'subprocess_constructor': port['subprocess_constructor']})
                        continue
                    self.append_row(program, slot, None, stdio['observations'],
                        {'kind': 'bound_CLI_stdin_and_stdout_observation', 'entry_route': port['entry_route'],
                         'argv': port['argv'], **stdio['input']},
                        [('transport', (('context', ('input_transport', 'stdin')),))])
        return self

    def span(self, sid, node):
        return self.index.source_span(sid, node)

    def receipt(self, sid, node):
        if sid not in self.pool.sources:
            source = self.sources[sid]
            self.pool.sources[sid] = {**source, 'raw': source['text'].encode()}
        return self.pool.receipt(sid, self.span(sid, node))

    def owner(self, sid, node, kind=(ast.FunctionDef, ast.AsyncFunctionDef)):
        return _owner(self.index, sid, node, kind)

    def flow(self, sid, node):
        return _scope_flow(self.index, sid, node, self.flows)

    def state_origin(self, sid, expression, receiver, fields, seen=frozenset()):
        if isinstance(expression, ast.Attribute) and _dotted(expression.value) == (receiver,):
            return expression.attr in fields
        if isinstance(expression, ast.Name):
            definitions = self.flow(sid, expression).definitions(expression)
            if None in definitions:
                return False
            origins = []
            for definition in definitions:
                if definition in seen:
                    return False
                if isinstance(definition, ast.Assign):
                    provider = definition.value
                elif isinstance(definition, (ast.For, ast.comprehension)):
                    provider = definition.iter
                else:
                    return False
                origins.append(self.state_origin(sid, provider, receiver, fields, seen | {definition}))
            return bool(origins) and all(origins)
        if isinstance(expression, ast.Call):
            return any(self.state_origin(sid, argument, receiver, fields, seen) for argument in expression.args)
        if isinstance(expression, (ast.Tuple, ast.List)):
            return any(self.state_origin(sid, child, receiver, fields, seen) for child in expression.elts)
        return False

    def same_binding(self, sid, left, right):
        if ast.dump(left, include_attributes=False) != ast.dump(right, include_attributes=False):
            return False
        if isinstance(left, ast.Name):
            definition = self.flow(sid, left).definition(left)
            return definition is not None and definition is self.flow(sid, right).definition(right)
        return not any(isinstance(node, ast.Name) for node in ast.walk(left))

    def callable_slot(self, key, protocol):
        """Find an actual open(file,'r') -> same-class stream formal -> read()."""
        cls = self.node(protocol['class'], ast.ClassDef)
        sid = protocol['class']['source']
        if not isinstance(cls, ast.ClassDef):
            raise AssertionError('Frozen class receipt must identify its exact declaration')
        methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        consume = methods[protocol['key'][4]]
        receiver = consume.args.args[0].arg
        found = []
        for statement in ast.walk(consume):
            if not isinstance(statement, ast.With) or self.owner(sid, statement) is not consume:
                continue
            for item in statement.items:
                call = item.context_expr
                if (not isinstance(call, ast.Call) or _dotted(call.func) != ('open',)
                        or not call.args or not isinstance(item.optional_vars, ast.Name)):
                    continue
                mode = _open_mode(call)
                if mode not in {'r', 'rb', 'rt'}:
                    self.unknown.append({'protocol': key, 'reason': 'file_open_not_known_read_only',
                                         'file_open': self.receipt(sid, call), 'mode': mode})
                    continue
                stream = item.optional_vars.id
                for use in ast.walk(statement):
                    if (not isinstance(use, ast.Call) or self.owner(sid, use) is not consume or not isinstance(use.func, ast.Attribute)
                            or _dotted(use.func.value) != (receiver,) or use.func.attr not in methods):
                        continue
                    target = methods[use.func.attr]
                    issue = _body_issue(self.index, sid, target)
                    if issue:
                        self.unknown.append({'reason': issue, 'callable': self.receipt(sid, target)})
                        continue
                    for position, actual in enumerate(use.args):
                        if not isinstance(actual, ast.Name) or actual.id != stream:
                            continue
                        if self.flow(sid, actual).definition(actual) is not statement:
                            self.unknown.append({'protocol': key, 'reason': 'opened_stream_definition_changed',
                                'file_open': self.receipt(sid, call), 'stream_call': self.receipt(sid, use)})
                            continue
                        if position + 1 >= len(target.args.args):
                            continue
                        formal = target.args.args[position + 1]
                        readers = [n for n in ast.walk(target) if isinstance(n, ast.Call)
                                   and self.owner(sid, n) is target
                                   and _dotted(n.func) == (formal.arg, 'read') and not n.args and not n.keywords
                                   and self.flow(sid, n.func.value).definition(n.func.value) is formal]
                        if not readers:
                            self.unknown.append({'protocol': key, 'reason': 'stream_formal_not_read_at_current_definition',
                                'formal': self.receipt(sid, formal), 'callable': self.receipt(sid, target)})
                            continue
                        # The caller's path originates in the protocol's read
                        # state. This is a static name/assignment/loop slice.
                        if not self.state_origin(sid, call.args[0], receiver, set(protocol['state_fields'])):
                            continue
                        constructor = self.node(protocol['constructor'], ast.Assign)
                        constructor_sid = protocol['constructor']['source']
                        imported = self.index.source_calls(constructor_sid)
                        class_api = '.'.join(imported[constructor.value])
                        api = 'python-file-consumer:' + _digest([self.class_key(sid, cls), target.name, formal.arg])
                        found.append({'api': api, 'class_api': class_api, 'slot': 'arg' + str(position) + ':stream_bytes',
                            'formal': self.receipt(sid, formal), 'stream_reader': [self.receipt(sid, n) for n in readers],
                            'file_open': self.receipt(sid, call), 'stream_call': self.receipt(sid, use),
                            'stream_callable': self.receipt(sid, target),
                            'state_write_read': {'fields': protocol['state_fields'], 'calls': protocol['calls'],
                                                 'method_definitions': protocol['method_definitions'],
                                                 'basis': 'reaching_definitions_and_static_call_argument_dependency'},
                            'canonical_class': protocol['class'], 'protocol': key,
                            'historical_dynamic_implementation_version': 'unknown_static_intended_final_API_only'})
        if len(found) != 1:
            self.unknown.append({'protocol': key, 'reason': 'canonical_file_stream_formal_not_unique', 'candidates': len(found)})
            return None
        slot, = found
        # Exact existing class roots only. No use of a task-wide Patch target list.
        owners, roots = [], set()
        declaration = self.class_key(sid, cls)
        for pid, constructors in self.constructors.items():
            for constructor in constructors:
                if constructor['key'] != declaration:
                    continue
                for row in constructor['rows']:
                    for root in row['targets']:
                        if not isinstance(root, str):
                            continue
                        resolved = self.resolve(root.split('.'))
                        if resolved is not None and isinstance(resolved[1], ast.ClassDef) and self.class_key(*resolved) == declaration:
                            roots.add(root)
                            owners.append({'program': pid, 'row_api': row['api'], 'target': root,
                                           'operation_ranges': row['receipt']['operation_ranges']})
        slot['target'] = next(iter(roots)) if len(roots) == 1 else None
        slot['target_owners'] = owners
        if len(roots) != 1:
            self.unknown.append({'protocol': key, 'reason': 'exact_consumer_class_target_root_not_unique',
                                 'class': protocol['class'], 'candidate_roots': sorted(roots)})
        # Reachable same-receiver methods may write result state. Import or
        # source-edge identity itself never becomes an observation fact.
        pending, seen = deque([consume]), set()
        writes = defaultdict(list)
        while pending:
            method = pending.popleft()
            if method.name in seen:
                continue
            seen.add(method.name)
            this = method.args.args[0].arg
            for node in ast.walk(method):
                if self.owner(sid, node) is not method:
                    continue
                if isinstance(node, ast.Attribute) and _dotted(node.value) == (this,) and isinstance(node.ctx, ast.Store):
                    writes[node.attr].append(self.receipt(sid, node))
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if _dotted(node.func.value) == (this,) and node.func.attr in methods:
                    pending.append(methods[node.func.attr])
                if isinstance(node.func.value, ast.Attribute) and _dotted(node.func.value.value) == (this,):
                    field = node.func.value.attr
                    initializer = methods.get('__init__')
                    initializers = [] if initializer is None else [n for n in ast.walk(initializer)
                                    if isinstance(n, ast.Assign) and self.owner(sid, n) is initializer
                                    and any(_dotted(t) == (this, field) for t in n.targets)
                                    and isinstance(n.value, (ast.List, ast.Dict, ast.Set))]
                    if initializers and node.func.attr in {'append', 'extend', 'update', 'add', 'clear', 'pop', 'remove'}:
                        writes[field].append(self.receipt(sid, node))
        slot['result_state_writes'] = dict(writes)
        return slot

    def node(self, receipt, kind):
        sid = receipt['source']
        parsed = self.index.load_source(sid)
        if parsed is None:
            return None
        nodes = [n for n in ast.walk(parsed[0]) if isinstance(n, kind) and hasattr(n, 'lineno')
                 and list(self.span(sid, n)) == receipt['range']]
        assert len(nodes) == 1, (receipt, kind, len(nodes))
        return nodes[0]

    def included(self, program, node):
        sid = program['source']
        start, end = self.span(sid, node)
        return any(a <= start < end <= b for a, b in program['ranges'])

    def selected(self, program):
        return _selected(program, self.index)

    def literal(self, program, expression, use, seen=()):
        sid = program['source']
        if isinstance(expression, ast.Constant) and isinstance(expression.value, (str, bytes)):
            try:
                text = expression.value.decode() if isinstance(expression.value, bytes) else expression.value
            except UnicodeDecodeError as error:
                self.unknown.append({'program': program['id'], 'reason': 'literal_payload_not_utf8',
                                     'literal': self.receipt(sid, expression), 'detail': str(error)})
                return []
            return [{'text': text, 'literal': self.receipt(sid, expression), 'bindings': []}]
        if not isinstance(expression, ast.Name):
            return []
        function = self.owner(sid, expression)
        identity_key = (expression.id, None if function is None else function.lineno)
        if identity_key in seen:
            return []
        nodes = self.selected(program)
        definition = self.flow(sid, expression).definition(expression)
        if isinstance(definition, ast.Assign) and definition in nodes:
            values = self.literal(program, definition.value, definition, (*seen, identity_key))
            return [{**v, 'bindings': [self.receipt(sid, definition), *v['bindings']]} for v in values]
        if function is None:
            return []
        issue = _body_issue(self.index, sid, function)
        if issue:
            self.unknown.append({'program': program['id'], 'reason': issue, 'callable': self.receipt(sid, function)})
            return []
        formals = [a.arg for a in function.args.args]
        if expression.id not in formals or not formals:
            return []
        if definition is not function.args.args[formals.index(expression.id)]:
            self.unknown.append({'program': program['id'], 'reason': 'payload_definition_not_unique_at_writer',
                                 'payload': self.receipt(sid, expression)})
            return []
        position = formals.index(expression.id) - 1
        owner = self.owner(sid, function, ast.ClassDef)
        if self.index.source_parents(sid).get(function) is not owner:
            return []
        calls = [n for n in nodes if isinstance(n, ast.Call) and _dotted(n.func) == (formals[0], function.name)
                 and self.owner(sid, n, ast.ClassDef) is owner and 0 <= position < len(n.args)]
        result = []
        for call in calls:
            for value in self.literal(program, call.args[position], call, (*seen, identity_key)):
                result.append({**value, 'bindings': [{'helper_parameter': self.receipt(sid, function.args.args[position + 1]),
                    'helper_call': self.receipt(sid, call)}, *value['bindings']]})
        return result

    def writer_inputs(self, program, port):
        sid = program['source']
        first = self.node(port['calls'][0], ast.Call)
        consume = self.node(port['calls'][1], ast.Call)
        if not isinstance(first, ast.Call) or not first.args or not isinstance(first.args[0], (ast.List, ast.Tuple)):
            return []
        paths = first.args[0].elts
        if len(paths) != 1:
            return []
        path, = paths
        nodes = self.selected(program)
        imported = self.index.source_calls(sid)
        function = self.owner(sid, first)
        flow = self.flow(sid, consume)
        candidates = []
        for call, target in imported.items():
            if call not in nodes or target != ('os', 'write') or len(call.args) != 2 or self.owner(sid, call) is not function:
                continue
            if not flow.precedes(call, consume):
                self.unknown.append({'program': program['id'], 'reason': 'writer_not_before_consumer_phase',
                                     'writer': self.receipt(sid, call), 'consumer': self.receipt(sid, consume)})
                continue
            for assignment in nodes:
                if (not isinstance(assignment, ast.Assign) or self.owner(sid, assignment) is not function
                        or len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Tuple)
                        or len(assignment.targets[0].elts) != 2 or not isinstance(assignment.value, ast.Call)
                        or imported.get(assignment.value) != ('tempfile', 'mkstemp')):
                    continue
                fd, filename = assignment.targets[0].elts
                if not isinstance(fd, ast.Name) or not isinstance(filename, ast.Name):
                    continue
                if _dotted(fd) != _dotted(call.args[0]):
                    continue
                if _dotted(filename) != _dotted(path):
                    continue
                if (flow.definition(call.args[0]) is not assignment or flow.definition(path) is not assignment):
                    self.unknown.append({'program': program['id'], 'reason': 'temporary_file_definition_changed_at_use',
                        'file_binding': self.receipt(sid, assignment), 'writer': self.receipt(sid, call),
                        'consumer_input_call': self.receipt(sid, first)})
                    continue
                suffix = next((k.value.value for k in assignment.value.keywords
                               if k.arg == 'suffix' and isinstance(k.value, ast.Constant)), '')
                for value in self.literal(program, call.args[1], call):
                    candidates.append({**value, 'path_for_parser': '<observed-temp-file>' + suffix,
                        'writer': self.receipt(sid, call), 'file_binding': self.receipt(sid, assignment),
                        'consumer_input_call': self.receipt(sid, first)})
        # Named file writers are matched by the exact filename expression and
        # lexical with-handle, not by a .write leaf elsewhere in the material.
        for statement in nodes:
            if not isinstance(statement, ast.With) or self.owner(sid, statement) is not function:
                continue
            for item in statement.items:
                opening = item.context_expr
                if (not isinstance(opening, ast.Call) or _dotted(opening.func) != ('open',)
                        or not opening.args or _open_mode(opening) not in {'w', 'wb', 'wt'}
                        or not isinstance(item.optional_vars, ast.Name)
                        or not self.same_binding(sid, opening.args[0], path)):
                    continue
                for write in ast.walk(statement):
                    if not isinstance(write, ast.Call) or _dotted(write.func) != (item.optional_vars.id, 'write') or len(write.args) != 1:
                        continue
                    if flow.definition(write.func.value) is not statement or not flow.precedes(write, consume):
                        self.unknown.append({'program': program['id'], 'reason': 'file_writer_binding_or_phase_not_current',
                            'writer': self.receipt(sid, write), 'consumer': self.receipt(sid, consume)})
                        continue
                    filename_values = self.literal(program, opening.args[0], opening)
                    # os.path.join has a literal final component in this bounded
                    # path; only its suffix schedules the existing source parser.
                    path_name = filename_values[0]['text'] if len(filename_values) == 1 else ''
                    if not path_name and isinstance(path, ast.Name):
                        definition = flow.definition(path)
                        providers = [definition.value] if isinstance(definition, ast.Assign) else []
                        if len(providers) == 1 and isinstance(providers[0], ast.Call):
                            literals = [n.value for n in providers[0].args if isinstance(n, ast.Constant) and isinstance(n.value, str)]
                            path_name = literals[-1] if literals else ''
                    for value in self.literal(program, write.args[0], write):
                        candidates.append({**value, 'path_for_parser': path_name,
                            'writer': self.receipt(sid, write), 'file_binding': self.receipt(sid, opening),
                            'consumer_input_call': self.receipt(sid, first)})
        return candidates

    def observations(self, program, port, slot):
        """Bound result-state -> locals/helpers/comprehensions -> print/assert."""
        sid = program['source']
        nodes = self.selected(program)
        receiver = tuple(port['receiver'])
        fields = set(slot['result_state_writes'])
        functions = [n for n in nodes if isinstance(n, ast.FunctionDef)]
        observers, unknown = [], []
        producer = self.node(port['calls'][1], ast.Call)

        def invoked_helper(call):
            callee = _dotted(call.func)
            owner = self.owner(sid, call, ast.ClassDef)
            helpers = [f for f in functions if f.args.args and callee == (f.args.args[0].arg, f.name)
                       and self.index.source_parents(sid).get(f) is owner]
            return helpers[0] if len(helpers) == 1 else None

        def completes_consumer(call, seen=frozenset()):
            if call is producer:
                return True
            helper = invoked_helper(call)
            if helper is None or helper in seen or _body_issue(self.index, sid, helper):
                return False
            return any(completes_consumer(child, seen | {helper}) for child in self.flow(sid, helper).exit_calls)

        def after_consumer(node):
            return any(completes_consumer(call) for call in self.flow(sid, node).before_calls.get(node, ()))

        def flow(node, env, stack):
            if node is None:
                return set()
            parts = _dotted(node)
            if len(parts) == len(receiver) + 1 and parts[:-1] == receiver and parts[-1] in fields:
                if not after_consumer(node):
                    unknown.append({'program': program['id'], 'reason': 'result_state_before_consumer_phase',
                                    'state_read': self.receipt(sid, node), 'consumer': self.receipt(sid, producer)})
                    return set()
                return {(parts[-1], ())}
            if isinstance(node, ast.Name):
                definition = self.flow(sid, node).definition(node)
                if isinstance(definition, ast.Assign):
                    if definition in stack:
                        return set()
                    return flow(definition.value, env, (*stack, definition))
                if isinstance(definition, (ast.For, ast.comprehension)):
                    return flow(definition.iter, env, stack)
                if isinstance(definition, ast.arg):
                    return set(env.get(node.id, ()))
                return set()
            if isinstance(node, ast.Attribute):
                return {(field, (*path, node.attr)) for field, path in flow(node.value, env, stack)}
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
                local = dict(env)
                for generator in node.generators:
                    values = flow(generator.iter, local, stack)
                    for name in ast.walk(generator.target):
                        if isinstance(name, ast.Name):
                            local[name.id] = values
                return flow(node.elt, local, stack)
            if isinstance(node, ast.Call):
                arguments = [flow(a, env, stack) for a in node.args]
                values = set().union(*arguments) if arguments else set()
                callee = _dotted(node.func)
                owner = self.owner(sid, node, ast.ClassDef)
                helpers = [f for f in functions if f.args.args and callee == (f.args.args[0].arg, f.name)
                           and self.index.source_parents(sid).get(f) is owner]
                if len(helpers) == 1:
                    helper, = helpers
                    issue = _body_issue(self.index, sid, helper)
                    if issue:
                        unknown.append({'reason': issue, 'callable': self.receipt(sid, helper)})
                        return set()
                    if helper in stack:
                        unknown.append({'reason': 'recursive_observation_helper', 'call': self.receipt(sid, node)})
                        return set()
                    local = {formal.arg: value for formal, value in zip(helper.args.args[1:], arguments)}
                    return statements(helper.body, local, (*stack, helper))
                if values and (callee == ('print',) or len(callee) == 2 and callee[0] in {'self', 'cls'} and callee[1].startswith('assert')):
                    observers.append({'call': self.receipt(sid, node),
                        'kind': callee[-1], 'result_fields': sorted(values),
                        'basis': 'exact_result_state_static_helper_and_local_may_flow',
                        'canonical_state_writes': {field: slot['result_state_writes'][field] for field, _ in values}})
                if callee in {('len',), ('str',), ('repr',), ('sorted',), ('list',), ('tuple',), ('set',)}:
                    return values
                return set()
            values = [flow(n, env, stack) for n in ast.iter_child_nodes(node)]
            return set().union(*values) if values else set()

        def statements(body, env, stack):
            returned = set()
            for statement in body:
                if isinstance(statement, ast.Assign):
                    value = flow(statement.value, env, stack)
                    for target in statement.targets:
                        if isinstance(target, ast.Name):
                            env[target.id] = value
                elif isinstance(statement, ast.Return):
                    returned.update(flow(statement.value, env, stack))
                elif isinstance(statement, ast.Expr):
                    flow(statement.value, env, stack)
                elif isinstance(statement, ast.For):
                    value = flow(statement.iter, env, stack)
                    local = dict(env)
                    for target in ast.walk(statement.target):
                        if isinstance(target, ast.Name):
                            local[target.id] = value
                    returned.update(statements(statement.body, local, stack))
                elif isinstance(statement, (ast.With, ast.If, ast.While, ast.Try)):
                    returned.update(statements(statement.body, dict(env), stack))
                    if hasattr(statement, 'orelse'):
                        returned.update(statements(statement.orelse, dict(env), stack))
                elif isinstance(statement, ast.Assert):
                    values = flow(statement.test, env, stack)
                    if values:
                        observers.append({'call': self.receipt(sid, statement), 'kind': 'assert',
                                          'result_fields': sorted(values), 'basis': 'AST_assert_result_state_may_flow'})
            return returned

        begin, end = program['body_range']
        raw = self.sources[sid]['text'].encode()
        entry_nodes = [n for n in functions if self.span(sid, n)[1] == end
                       and begin <= self.span(sid, n)[0]
                       and not raw[begin:self.span(sid, n)[0]].strip()]
        if len(entry_nodes) == 1:
            issue = _body_issue(self.index, sid, entry_nodes[0])
            if issue:
                unknown.append({'program': program['id'], 'reason': issue,
                                'callable': self.receipt(sid, entry_nodes[0])})
            else:
                statements(entry_nodes[0].body, {}, (entry_nodes[0],))
        elif program['name'] == '<program>':
            statements([n for n in self.index.load_source(sid)[0].body if hasattr(n, 'lineno') and self.included(program, n)], {}, ())
        else:
            unknown.append({'reason': 'observation_entry_not_unique', 'program': program['id']})
        self.unknown.extend(unknown)
        return observers

    def cli_input_observations(self, program, port, slot):
        """Bind a literal helper launch's stdin and decoded PIPE stdout.

        This bounded protocol follows Python subprocess/open semantics. Tool,
        class and helper method names are always read from their source edges.
        """
        sid = program['source']
        launch = self.node(port['subprocess_constructor'], ast.Call)
        helper = self.node(port['helper'], ast.FunctionDef) if port['helper'] else None
        site = self.node(port['argv_call'], ast.Call)
        parents = self.index.source_parents(sid)
        assignment = parents.get(launch)
        if (helper is None or not isinstance(assignment, ast.Assign) or len(assignment.targets) != 1
                or not isinstance(assignment.targets[0], ast.Name)):
            return None
        process = assignment.targets[0].id
        keywords = {k.arg: k.value for k in launch.keywords}
        stdout = keywords.get('stdout')
        if not isinstance(stdout, ast.Attribute) or stdout.attr != 'PIPE':
            return None
        # Popen was precisely import-bound by the prior bridge. PIPE must use
        # that same visible module receiver rather than an unrelated attribute.
        if not isinstance(launch.func, ast.Attribute) or _dotted(stdout.value) != _dotted(launch.func.value):
            return None
        stdin = keywords.get('stdin')
        parameter = stdin.body if isinstance(stdin, ast.IfExp) and ast.dump(stdin.test) == ast.dump(stdin.body) else stdin
        if not isinstance(parameter, ast.Name):
            return None
        formals = [a.arg for a in helper.args.args]
        if parameter.id not in formals or formals.index(parameter.id) == 0:
            return None
        if self.flow(sid, parameter).definition(parameter) is not helper.args.args[formals.index(parameter.id)]:
            self.unknown.append({'program': program['id'], 'reason': 'Popen_stdin_parameter_reassigned',
                                 'parameter': self.receipt(sid, parameter)})
            return None
        position = formals.index(parameter.id) - 1
        if position >= len(site.args) or not isinstance(site.args[position], ast.Name):
            return None
        actual = site.args[position]
        resource = self.flow(sid, actual).definition(actual)
        candidates = [] if not isinstance(resource, ast.With) else [item.context_expr for item in resource.items
            if isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == actual.id
            and isinstance(item.context_expr, ast.Call) and _dotted(item.context_expr.func) == ('open',)]
        if len(candidates) != 1:
            return None
        opening, = candidates
        if _open_mode(opening) not in {'r', 'rb', 'rt'}:
            self.unknown.append({'program': program['id'], 'reason': 'CLI_stdin_resource_not_open_read_only',
                                 'resource_open': self.receipt(sid, opening)})
            return None
        # The intended consumer must route that exact CLI sentinel into the
        # same stream formal as normal file inputs, through sys.stdin.fileno.
        protocol = self.protocols[port['identity']]
        discovery = self.node(port['entry_route']['calls'][0], ast.Call)
        cli_sid = port['entry_route']['calls'][0]['source']
        cli_function = self.node(port['entry_route']['callable'], ast.FunctionDef)
        cli_imports = self.index.source_calls(cli_sid)
        if (len(port['argv']) != 2 or not discovery.args or not isinstance(discovery.args[0], ast.Attribute)
                or not isinstance(discovery.args[0].value, ast.Name)):
            return None
        args_name, destination = discovery.args[0].value.id, discovery.args[0].attr
        parses = [n for n in ast.walk(cli_function) if isinstance(n, ast.Assign) and len(n.targets) == 1
                  and self.owner(cli_sid, n) is cli_function
                  and isinstance(n.targets[0], ast.Name) and n.targets[0].id == args_name
                  and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute)
                  and n.value.func.attr == 'parse_args' and not n.value.args]
        if len(parses) != 1:
            return None
        parse, = parses
        parser_receiver = _dotted(parse.value.func.value)
        constructors = [n for n in ast.walk(cli_function) if isinstance(n, ast.Assign)
                        and self.owner(cli_sid, n) is cli_function
                        and len(n.targets) == 1 and _dotted(n.targets[0]) == parser_receiver
                        and isinstance(n.value, ast.Call) and cli_imports.get(n.value) == ('argparse', 'ArgumentParser')]
        positionals = [n for n in ast.walk(cli_function) if isinstance(n, ast.Call)
                       and self.owner(cli_sid, n) is cli_function
                       and isinstance(n.func, ast.Attribute) and n.func.attr == 'add_argument'
                       and _dotted(n.func.value) == parser_receiver and n.args
                       and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
                       and not n.args[0].value.startswith('-')]
        if len(constructors) != 1 or len(positionals) != 1 or positionals[0].args[0].value != destination:
            return None
        cli_binding = {'parser_constructor': self.receipt(cli_sid, constructors[0]),
                       'positional_argument': self.receipt(cli_sid, positionals[0]),
                       'parse': self.receipt(cli_sid, parse),
                       'consumer_input_call': self.receipt(cli_sid, discovery),
                       'argv_value': port['argv'][1]}
        consume = self.node(protocol['method_definitions'][1], ast.FunctionDef)
        consumer_sid = protocol['method_definitions'][1]['source']
        imported = self.index.source_calls(consumer_sid)
        regular = self.node(slot['stream_call'], ast.Call)
        filename = self.node(slot['file_open'], ast.Call).args[0]
        stream_position = int(slot['slot'].split(':', 1)[0][3:])
        stdin_routes = []
        for branch in ast.walk(consume):
            if (not isinstance(branch, ast.If) or self.owner(consumer_sid, branch) is not consume
                    or not isinstance(branch.test, ast.Compare)):
                continue
            test = branch.test
            if (len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq) or len(test.comparators) != 1
                    or ast.dump(test.left, include_attributes=False) != ast.dump(filename, include_attributes=False)
                    or not isinstance(test.comparators[0], ast.Constant)
                    or test.comparators[0].value not in port['argv'][1:]):
                continue
            branch_body = ast.Module(body=branch.body, type_ignores=[])
            for call in ast.walk(branch_body):
                if (not isinstance(call, ast.Call) or self.owner(consumer_sid, call) is not consume
                        or _dotted(call.func) != _dotted(regular.func)
                        or len(call.args) <= stream_position or not isinstance(call.args[stream_position], ast.Name)):
                    continue
                providers, reads = [], []

                def stdin_origin(expression, seen=frozenset()):
                    if isinstance(expression, ast.Name):
                        definition = self.flow(consumer_sid, expression).definition(expression)
                        if not isinstance(definition, ast.Assign) or definition in seen:
                            return False
                        providers.append(definition)
                        return stdin_origin(definition.value, seen | {definition})
                    if not isinstance(expression, ast.Call):
                        return False
                    target = imported.get(expression)
                    if target == ('sys', 'stdin', 'fileno'):
                        reads.append(expression)
                        return True
                    if target in {('os', 'fdopen'), ('io', 'BytesIO')} and expression.args:
                        return stdin_origin(expression.args[0], seen)
                    if (isinstance(expression.func, ast.Attribute) and expression.func.attr == 'read'
                            and not expression.args and not expression.keywords):
                        return stdin_origin(expression.func.value, seen)
                    return False

                if stdin_origin(call.args[stream_position]) and reads:
                    stdin_routes.append({'condition': self.receipt(consumer_sid, test),
                        'stream_call': self.receipt(consumer_sid, call),
                        'providers': [self.receipt(consumer_sid, p) for p in providers],
                        'stdin_reader': [self.receipt(consumer_sid, n) for n in reads]})
        if len(stdin_routes) != 1:
            return None
        communications = [n for n in ast.walk(helper) if isinstance(n, ast.Assign)
                          and self.owner(sid, n) is helper
                          and isinstance(n.value, ast.Call) and _dotted(n.value.func) == (process, 'communicate')
                          and len(n.targets) == 1 and isinstance(n.targets[0], ast.Tuple)
                          and len(n.targets[0].elts) == 2 and isinstance(n.targets[0].elts[0], ast.Name)]
        if len(communications) != 1:
            return None
        communication, = communications
        if self.flow(sid, communication.value.func.value).definition(communication.value.func.value) is not assignment:
            self.unknown.append({'program': program['id'], 'reason': 'Popen_receiver_reassigned',
                                 'constructor': self.receipt(sid, assignment),
                                 'communicate': self.receipt(sid, communication)})
            return None
        data = communication.targets[0].elts[0].id
        returns = [(n, i, value) for n in ast.walk(helper) if isinstance(n, ast.Return)
                   and self.owner(sid, n) is helper and isinstance(n.value, ast.Tuple)
                   for i, value in enumerate(n.value.elts) if isinstance(value, ast.Call)
                   and _dotted(value.func) == (data, 'decode')]
        caller_assignment = parents.get(site)
        if (len(returns) != 1 or not isinstance(caller_assignment, ast.Assign)
                or len(caller_assignment.targets) != 1 or not isinstance(caller_assignment.targets[0], ast.Tuple)):
            return None
        returned, return_position, decoder = returns[0]
        if self.flow(sid, decoder.func.value).definition(decoder.func.value) is not communication:
            self.unknown.append({'program': program['id'], 'reason': 'Popen_stdout_value_reassigned',
                                 'communicate': self.receipt(sid, communication), 'decoder': self.receipt(sid, decoder)})
            return None
        values = caller_assignment.targets[0].elts
        if return_position >= len(values) or not isinstance(values[return_position], ast.Name):
            return None
        output = values[return_position].id
        caller = self.owner(sid, site)
        observations = []
        for call in self.selected(program):
            if not isinstance(call, ast.Call) or self.owner(sid, call) is not caller:
                continue
            callee = _dotted(call.func)
            if not (callee == ('print',) or len(callee) == 2 and callee[1].startswith('assert')):
                continue
            if any(isinstance(n, ast.Name) and n.id == output
                   and self.flow(sid, n).definition(n) is caller_assignment for arg in call.args for n in ast.walk(arg)):
                observations.append({'call': self.receipt(sid, call), 'kind': callee[-1],
                    'stream': 'stdout', 'result_fields': [('stdout', ())],
                    'basis': 'same_Popen_receiver_PIPE_communicate_decode_helper_return_slot',
                    'process': self.receipt(sid, assignment),
                    'communicate': self.receipt(sid, communication),
                    'decoder': self.receipt(sid, decoder),
                    'helper_return': self.receipt(sid, returned),
                    'caller_assignment': self.receipt(sid, caller_assignment),
                    'consumer_internal_formatter_state': 'unknown_not_inferred_from_process_stdout'})
        if not observations:
            return None
        return {'input': {'resource_open': self.receipt(sid, opening),
                          'stdin_parameter': self.receipt(sid, helper.args.args[position + 1]),
                          'actual_helper_call': self.receipt(sid, site),
                          'Popen_stdin': self.receipt(sid, stdin),
                          'consumer_stdin_to_real_stream_formal': stdin_routes[0],
                          'CLI_positional_target_binding': cli_binding,
                          'resource_content': 'unknown_not_added_from_third_source'},
                'observations': observations}

    def append_row(self, program, slot, payload, observations, receipt, setup=()):
        facts, issues = {}, []
        structure_status = 'no_payload'
        if payload is not None:
            structure = input_structure({'path': payload['path_for_parser'], 'text': payload['text']})
            facts = dict(structure['facts'])
            issues = structure['issues']
            structure_status = structure['status']
            raw = payload['text'].encode()
            # Source line layout is a real input condition for file consumers.
            # Retain it generically; do not interpret any tool's comment DSL.
            # All facts still form one complete context, never token-weighted
            # relation counts.
            for fact, spans in structure['facts'].items():
                if fact[0] != 'ast_shape':
                    continue
                for location in spans:
                    start, end = location['program_text_range']
                    begin_column = start - (raw.rfind(b'\n', 0, start) + 1)
                    end_column = end - (raw.rfind(b'\n', 0, end) + 1)
                    layout = ('physical_layout', fact[1], raw[start:end].count(b'\n'), begin_column, end_column)
                    facts.setdefault(layout, []).append(location)
        ports = [(slot['slot'], tuple(('condition', fact) for fact in sorted(facts, key=repr)))]
        ports.extend(('setup:' + name, atoms) for name, atoms in setup if name not in {'invocation', 'result'})
        if observations:
            observed = {('observed_by', ('consumer', observation['kind'])) for observation in observations}
            observed.update(('observed_by', ('field', attribute)) for observation in observations
                            for _, attributes in observation['result_fields'] for attribute in attributes)
            observed.update(('observed_by', ('stream', observation['stream'])) for observation in observations if 'stream' in observation)
            ports.append(('result', tuple(sorted(observed, key=repr))))
        ports.append(('invocation', (('operation', slot['api']),)))
        ports = tuple(ports)
        target = slot['target']
        profile = _digest(ports)
        binding = {'root_port': slot['slot'], 'basis': 'exact_consumer_class_member_stream_formal',
                   'formal': slot['formal'], 'class': slot['canonical_class'],
                   'file_open': slot['file_open'], 'stream_call': slot['stream_call']}
        projected_targets = () if target is None or not observations else (target,)
        row = {'api': slot['api'], 'profile': profile, 'targets': projected_targets,
            'ports': ports, 'target_bindings': {} if not projected_targets else {target: [binding]},
            'signature': ('source_bound_consumer_port', profile),
            'receipt': {'program': program['id'], 'api': slot['api'], 'profile': profile,
                'operation_ranges': (), 'input_sources': [], 'embedded_sources': [],
                'input_fact_bindings': [], 'target_port_bindings': [binding],
                'actual_endpoint': program['id'], 'consumer_input': receipt,
                'canonical_stream_slot': slot, 'payload': payload, 'observation_sources': observations,
                'target_status': 'unknown_exact_class_root_missing' if target is None else
                                 'input_donor_only_no_standalone_observer' if not observations else 'exact_class_root_with_observer',
                'input_fact_sources': [{'fact': fact, 'coordinates': 'decoded_literal_utf8' if payload and 'literal' in payload
                                       else 'original_input_utf8', 'receipts': spans}
                                      for fact, spans in facts.items()], 'input_structure_status': structure_status,
                'input_structure_issues': issues,
                'source_edge_credit': False, 'dynamic_execution_claim': False,
                'historical_dynamic_implementation_version': 'unknown'}}
        self.rows[program['id']].append(row)


def _genuine_composition(left, right):
    if not left['targets'] and not right['targets']:
        return False
    lreceipt, rreceipt = left['receipt'], right['receipt']
    lports, rports = dict(left['ports']), dict(right['ports'])
    lslot = lreceipt['canonical_stream_slot']['slot']
    rslot = rreceipt['canonical_stream_slot']['slot']
    if lreceipt['payload'] is not None and rreceipt['payload'] is not None:
        if lports[lslot] != rports[rslot]:
            return True
        if lreceipt['observation_sources'] and rreceipt['observation_sources']:
            if lports.get('result') != rports.get('result'):
                return True
            return any(lports[name] != rports[name] for name in lports.keys() & rports.keys()
                       if name.startswith('setup:'))
        return False
    donor, driver = (lreceipt, rreceipt) if lreceipt['payload'] is not None else (rreceipt, lreceipt)
    return (donor['payload'] is not None and driver['payload'] is None
            and bool(driver['observation_sources'])
            and driver['consumer_input']['kind'] == 'bound_CLI_stdin_and_stdout_observation')


def python_consumer_ports(programs, analyses, projection, sources, submitted_sha, observed_executions):
    """Return new source-bound rows and directed pairs at unchanged indices.

    Inputs use the ordinary recovered-program, analysis and projection schema.
    The returned ``projection`` is an overlay accepted by
    ``merge_execution_input_projection``. No input dictionary is mutated, and
    source identity never becomes a coverage atom. Candidate pairs include both
    directions; the caller retains its existing Agent eligibility filter.

    Only already supplied source text is read. Missing module/console entries,
    unsupported writers, receivers, helper returns or target roots remain
    explicit unresolved records. Submitted declarations describe static API
    intent; historical consumer implementation versions remain unknown.
    """
    model = _ConsumerPorts(programs, analyses, projection, sources, submitted_sha, observed_executions).build()
    projected = []
    for program in programs:
        operations = defaultdict(list)
        for row in model.rows[program['id']]:
            operations[row['api']].append(row)
        projected.append(dict(operations))
    postings = defaultdict(dict)
    for index, operations in enumerate(projected):
        for api, rows in operations.items():
            postings[api][index] = rows
    common = defaultdict(set)
    for api, members in postings.items():
        for a, left in members.items():
            for b, right in members.items():
                if a != b and any(_genuine_composition(lrow, rrow) for lrow in left for rrow in right):
                    common[a, b].add(api)
    endpoints = {index for pair in common for index in pair}
    sizes = {index: _material_bytes(programs[index]) for index in endpoints}
    pairs = [{'a': a, 'b': b, 'common': tuple(sorted(apis)), 'bytes': sizes[a] + sizes[b]}
             for (a, b), apis in sorted(common.items())]
    unresolved = [*model.unknown, *model.index.unresolved]
    return {'projection': {'programs': projected, 'unresolved': unresolved, 'unresolved_ports': [],
                'port_signatures': len({row['signature'] for rows in model.rows.values() for row in rows}),
                'lexical_targets': False},
            'candidate_pairs': pairs, 'protocols': model.protocols, 'unresolved': unresolved}
