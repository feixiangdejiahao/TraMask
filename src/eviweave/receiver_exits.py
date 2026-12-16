"""Join a normal post-observation to an exceptional use of the same method.

The receipts describe source code in the material and bind the operation to a
submitted declaration. They do not assert that a guard fired during replay.
"""
import ast
from collections import defaultdict

from .anchors import changed_lines
from .python_source_links import PythonSourceIndex, _bound_names


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _literal_settings(call):
    """Compare only explicit literal assignments at matching constructor inputs."""
    result = {}

    def collect(path, value):
        if isinstance(value, ast.Constant):
            result[path] = repr(value.value)
        elif isinstance(value, ast.Dict):
            # A spread or a computed key can overwrite another assignment.
            if all(isinstance(k, ast.Constant) for k in value.keys):
                entries = {key.value: v for key, v in zip(value.keys, value.values, strict=True)}
                for key, child in entries.items():
                    collect((*path, repr(key)), child)

    for i, arg in enumerate(call.args):
        if isinstance(arg, ast.Starred):
            break
        collect((f'arg{i}',), arg)
    for kw in call.keywords:
        if kw.arg is not None:
            collect((kw.arg,), kw.value)
    return tuple(sorted(result.items()))


def _expressions(node):
    """Visit the immediate expression, excluding deferred and shadowing scopes."""
    yield node
    if isinstance(node, (ast.IfExp, ast.BoolOp)):
        yield from _expressions(node.test if isinstance(node, ast.IfExp) else node.values[0])
        return
    if isinstance(node, ast.Compare):
        yield from _expressions(node.left)
        yield from _expressions(node.comparators[0])
        return
    if isinstance(node, (ast.Lambda, ast.GeneratorExp, ast.ListComp, ast.DictComp,
                         ast.SetComp, *FUNCTIONS, ast.ClassDef)):
        # The outer iterable is evaluated in the enclosing scope.
        if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.DictComp, ast.SetComp)):
            yield from _expressions(node.generators[0].iter)
        return
    for child in ast.iter_child_nodes(node):
        yield from _expressions(child)


# These builtins advance their first argument when given an iterator. A bare
# iter(), a generator expression, or an arbitrary helper is not a resume edge.
ITERATOR_CONSUMERS = frozenset({'list', 'tuple', 'set', 'frozenset', 'dict', 'sorted', 'next',
                                'sum', 'any', 'all', 'min', 'max'})
BUILTIN_NAMES = ITERATOR_CONSUMERS | {'anext'}


def _method_mode(fn):
    if fn.decorator_list:
        return 'decorated_callable'
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return 'async_generator' if isinstance(fn, ast.AsyncFunctionDef) else 'generator'
        if not isinstance(node, (*FUNCTIONS, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))
    return 'coroutine' if isinstance(fn, ast.AsyncFunctionDef) else 'call'


def _consumers(nodes, imports):
    for node in nodes:
        if isinstance(node, ast.Await):
            value = node.value
            if (isinstance(value, ast.Call) and imports.get(value) == ('builtins', 'anext')
                    and len(value.args) in (1, 2) and not value.keywords):
                yield value.args[0], 'async_generator', 'await_anext', node
            else:
                yield value, 'coroutine', 'await', node
        elif isinstance(node, ast.Call):
            binding = imports.get(node, ())
            if len(binding) != 2 or binding[0] != 'builtins' or binding[1] not in ITERATOR_CONSUMERS:
                continue
            name = binding[1]
            # Additional positional arguments to min/max compare operands.
            if not node.keywords and (len(node.args) == 1 or (name in ('next', 'sum') and len(node.args) == 2)):
                yield node.args[0], 'generator', name, node


def _rows(body, imports, constructors, span, ranges, unresolved):
    """Separate method creation from activation and keep receipts for both."""
    owners, last, prefix, handles = {}, {}, {}, {}
    events, deferred, activated = [], {}, set()

    def owned(interval):
        return any(a <= interval[0] and interval[1] <= b for a, b in ranges)

    for stmt in body:
        expr, ctx = stmt, None
        if isinstance(stmt, ast.With) and len(stmt.items) == 1:
            item = stmt.items[0]
            if (isinstance(item.context_expr, ast.Call) and imports.get(item.context_expr) == ('pytest', 'raises')
                    and item.context_expr.args and len(stmt.body) == 1 and item.optional_vars is None):
                expr, ctx = stmt.body[0], item.context_expr
        supplied = owned(span(stmt))
        if not supplied:
            unresolved.append({'reason': 'validation_statement_outside_primary_ranges', 'range': span(stmt)})
        if not supplied or not isinstance(expr, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Assert)):
            # Branches, contexts and gaps in the recovered material break this linear trace.
            owners.clear()
            prefix.clear()
            last.clear()
            handles.clear()
            continue
        value = expr.test if isinstance(expr, ast.Assert) else expr.value
        if value is None:
            continue
        nodes = list(_expressions(value))
        calls, created, uses = defaultdict(list), {}, defaultdict(list)
        for node in nodes:
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                receiver = node.func.value
                if isinstance(receiver, ast.Name) and receiver.id in owners:
                    calls[receiver.id].append(node)
        for name, method_calls in calls.items():
            last.pop(name, None)
            ctor, settings, ctor_span, methods = owners[name]
            if len(method_calls) == 1:
                call, = method_calls
                method = methods.get(call.func.attr)
                if method:
                    target, mode = method
                    origin = {'target': target, 'declaration_mode': mode, 'receiver': name,
                              'setup': ctor_span, 'constructor_slots': ctor, 'settings': settings,
                              'operation': span(call), 'prior': tuple(prefix[name])}
                    created[call] = origin
                    if mode == 'call':
                        uses[name].append((call, origin, 'call', call))
                    else:
                        deferred[call] = origin
            # Another call can change the phase of a previously saved iterator.
            handles = {k: v for k, v in handles.items() if v[1]['receiver'] != name}
            prefix[name].extend(call.func.attr for call in method_calls)

        for operand, mode, activation, site in _consumers(nodes, imports):
            saved = handles.get(operand.id) if isinstance(operand, ast.Name) else None
            if operand in created:
                saved = (operand, created[operand])
            if saved is not None:
                call, origin = saved
                if origin['declaration_mode'] == mode:
                    uses[origin['receiver']].append((call, origin, activation, site))

        if isinstance(expr, ast.Assert) and ctx is None:
            for node in nodes:
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    name = node.value.id
                    if name in last and name not in calls and name not in uses:
                        event = last[name]
                        interval = event['statement_end'], span(stmt)[0]
                        if owned(interval):
                            event['observations'].append((node.attr, *span(node)))
                            event['continuations'].append(interval)
        for name, sites in uses.items():
            last.pop(name, None)
            if len(sites) != 1 or (ctx is not None and len(uses) != 1):
                continue
            call, origin, activation, site = sites[0]
            activated.add(call)
            event = {**origin, 'activation': activation, 'activation_range': span(site),
                     'expression': span(expr), 'guard': None if ctx is None else ast.unparse(ctx.args[0]),
                     'guard_range': None if ctx is None else span(ctx), 'statement_end': span(stmt)[1],
                     'observations': [], 'continuations': []}
            events.append(event)
            last[name] = event

        target = (expr.targets[0] if isinstance(expr, ast.Assign) and len(expr.targets) == 1
                  else expr.target if isinstance(expr, ast.AnnAssign) else None)
        saved = handles.get(value.id) if isinstance(value, ast.Name) else None
        if value in deferred:
            saved = (value, deferred[value])
        rebound = _bound_names(expr)
        for name in rebound:
            owners.pop(name, None)
            prefix.pop(name, None)
            last.pop(name, None)
            handles.pop(name, None)
        if rebound:
            handles = {k: v for k, v in handles.items() if v[1]['receiver'] not in rebound}
        if isinstance(target, ast.Name) and ctx is None:
            if saved is not None and saved[1]['receiver'] not in rebound:
                handles[target.id] = saved
            if isinstance(value, ast.Call):
                methods = constructors.get(imports.get(value))
                if methods:
                    slots = len(value.args), tuple(k.arg or '**' for k in value.keywords)
                    owners[target.id] = slots, _literal_settings(value), span(value), methods
                    prefix[target.id] = []
    for call, origin in deferred.items():
        if call not in activated:
            unresolved.append({'reason': 'method_activation_unresolved', 'target': origin['target'],
                               'declaration_mode': origin['declaration_mode'], 'range': span(call)})
    return events


def receiver_exit_rows(programs, sources, submitted, patch, *, index=None):
    """Extract only methods present in changed classes and owned validation bodies."""
    if index is None:
        index = PythonSourceIndex(sources, submitted)
    methods = {}
    for rel, lines in changed_lines(patch).items():
        path = '/app/' + rel
        if path not in index.paths:
            continue
        parsed = index.load(path)
        if parsed is None:
            continue
        for cls in parsed[0].body:
            if not isinstance(cls, ast.ClassDef):
                continue
            touched = {fn.name: ((path, cls.name, fn.name), _method_mode(fn)) for fn in cls.body
                       if isinstance(fn, FUNCTIONS) and any(fn.lineno <= n <= fn.end_lineno for n in lines)}
            if touched:
                methods[path, cls.name] = touched
    if not methods:
        return {}, index.unresolved
    by_source = defaultdict(list)
    for p in programs:
        if p['kind'] in {'formal_test', 'direct_script', 'repository_test'} and p['path'].endswith('.py'):
            by_source[p['source']].append(p)
    constructors, rows = {}, {}
    for sid, materials in by_source.items():
        parsed = index.load_source(sid)
        if parsed is None:
            continue
        tree, *_, offsets = parsed
        imports = index.source_calls(sid, builtin_names=BUILTIN_NAMES)
        assignments = {node.value for node in ast.walk(tree)
                       if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value in imports}
        for parts in {imports[call] for call in assignments} - constructors.keys():
            bindings = index.resolve(parts)
            binding = bindings[0] if len(bindings) == 1 else None
            constructors[parts] = (methods.get((binding[0], binding[1]))
                                   if binding and isinstance(binding[2], ast.ClassDef) else None)
        if not any(constructors[imports[call]] for call in assignments):
            continue
        def span(n):
            return (offsets[n.lineno - 1] + n.col_offset, offsets[n.end_lineno - 1] + n.end_col_offset)
        functions = defaultdict(list)
        for fn in ast.walk(tree):
            if isinstance(fn, FUNCTIONS):
                functions[fn.name].append(fn)
        for p in materials:
            lo, hi = p['body_range']
            if p['kind'] == 'direct_script':
                body = [stmt for stmt in tree.body if lo <= span(stmt)[0] and span(stmt)[1] <= hi]
            else:
                candidates = [fn for fn in functions[p['name'].split('::')[-1]]
                              if lo <= span(fn)[0] and span(fn)[1] <= hi]
                if len(candidates) != 1:
                    continue
                body = candidates[0].body
            unknown = []
            found = _rows(body, imports, constructors, span, p['ranges'], unknown)
            index.unresolved.extend({'kind': 'receiver_exit', 'program': p['id'], 'source': sid, **item}
                                    for item in unknown)
            if found:
                rows[p['id']] = found
    return rows, index.unresolved


def join_receiver_exits(rows, agent_ids):
    """Index exit sites by the resolved method and preceding same-receiver calls."""
    normal, guarded = defaultdict(list), defaultdict(list)
    for pid, events in rows.items():
        for event in events:
            key = event['target'], event['prior']
            if event['guard'] is not None:
                guarded[key].append((pid, event))
            elif event['observations']:
                normal[key].append((pid, event))
    plans = []
    for key in sorted(normal.keys() & guarded.keys()):
        for positive, a in normal[key]:
            anchors = {field for field, *_ in a['observations']}
            for exceptional, b in guarded[key]:
                if positive == exceptional or not (positive in agent_ids or exceptional in agent_ids):
                    continue
                missing = tuple(sorted(anchors - {field for field, *_ in b['observations']}))
                if missing:
                    kept = tuple(sorted(set(a['settings']) & set(b['settings'])))
                    plans.append({'normal': positive, 'exceptional': exceptional, 'normal_use': a,
                                  'exceptional_use': b, 'missing_post_reads': missing,
                                  'preserved_settings': kept})
    return plans


def rank_receiver_exits(plans, programs, agents, *, keep_settings=True):
    """Prefer pairs that preserve more proven constructor settings."""
    groups = defaultdict(dict)
    def package(plan):
        p, q = plan['normal'], plan['exceptional']
        return (p, q) if p in agents else (q, p)
    for p in plans:
        a, b = p['normal_use'], p['exceptional_use']
        key = (a['target'], a['prior'], b['guard'], p['missing_post_reads'],
               a['constructor_slots'], b['constructor_slots'])
        groups[key].setdefault((package(p), p['preserved_settings']), p)
    def size(pair):
        return sum(len(programs[pid]['text'].encode()) + sum(end-start for part in programs[pid]['parts']
                   for start, end in part['ranges']) for pid in pair)
    def representatives(keep_settings):
        options = []
        for key, members in groups.items():
            buckets = defaultdict(list)
            for (pair, kept), plan in members.items():
                facts = frozenset(kept) if keep_settings else frozenset()
                buckets[facts].append((pair, plan))
            count = len({pair for pair, kept in members})
            for facts, candidates in buckets.items():
                if any(facts < other for other in buckets):
                    continue
                pair, plan = min(candidates, key=lambda entry: (size(entry[0]), entry[0]))
                options.append((count, key, tuple(sorted(facts)), pair, plan))
        choices, selected = [], set()
        for _, _, _, pair, plan in sorted(options, key=lambda item: item[:-1]):
            if pair not in selected:
                selected.add(pair)
                choices.append({'A': pair[0], 'B': pair[1], 'plan': plan})
            if len(selected) == 10:
                break
        return choices

    choices = representatives(keep_settings)
    return choices, groups
