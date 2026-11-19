"""Source-backed transfer from global-state observations to registered callbacks.

This is a static material relation, not an execution or oracle claim. A supplies
an actual global write and an observation of an injected callable. B supplies a
registered callback whose control path reads that global and calls the observed
callable with the same literal. Every endpoint uses its original byte offsets.
Only the caller's exact submitted source versions can become production donors.
"""
from collections import defaultdict
from functools import cache
import hashlib
from pathlib import PurePosixPath

from .anchors import _parser
from .program_bindings import JavaScriptBindings
from .test_units import discover
from .validation_programs import _merge_ranges


JS_SUFFIXES = {'.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}
FUNCTIONS = JavaScriptBindings.FUNCTIONS
GLOBAL_OBJECTS = {'global', 'globalThis', 'window', 'self'}


def _walk(node, *, descend_functions=True):
    yield node
    for child in node.named_children:
        if descend_functions or child.type not in FUNCTIONS:
            yield from _walk(child, descend_functions=descend_functions)


def _span(node):
    return [node.start_byte, node.end_byte]


def _inside(node, ranges):
    return any(a <= node.start_byte < node.end_byte <= b for a, b in ranges)


def _assignment_targets(node):
    if node.type in {'identifier', 'shorthand_property_identifier_pattern',
                     'member_expression', 'subscript_expression'}:
        yield node
    elif node.type == 'pair_pattern':
        yield from _assignment_targets(node.child_by_field_name('value'))
    elif node.type in {'assignment_pattern', 'object_assignment_pattern'}:
        yield from _assignment_targets(node.child_by_field_name('left'))
    else:
        for child in node.named_children:
            yield from _assignment_targets(child)


class _Source:
    def __init__(self, sid, source):
        self.sid, self.path, self.sha = sid, source['path'], source['sha256']
        self.raw = source['text'].encode()
        self.root = _parser(PurePosixPath(self.path).suffix).parse(self.raw).root_node
        self.nodes = list(_walk(self.root))
        if self.root.has_error:
            return
        self.bindings = JavaScriptBindings(self.raw, self.root)
        self.providers, self.writes = defaultdict(list), defaultdict(list)
        self.imported = set()
        for node in self.nodes:
            if node.type in {'function_declaration', 'generator_function_declaration'}:
                name = node.child_by_field_name('name')
                self.providers[self.key(name)].append((node, node))
            elif node.type == 'variable_declarator':
                name, value = node.child_by_field_name('name'), node.child_by_field_name('value')
                if name.type == 'identifier':
                    self.providers[self.bindings.key(self.text(name), node, declaration=True)].append((value or name, node.parent))
            elif node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                left = node.child_by_field_name('left') or node.child_by_field_name('argument')
                for target in _assignment_targets(left):
                    if target.type in {'identifier', 'shorthand_property_identifier_pattern'}:
                        self.writes[self.key(target)].append(node)
            elif node.type == 'import_statement':
                for part in _walk(node):
                    if part.type == 'import_specifier':
                        name = part.child_by_field_name('alias') or part.child_by_field_name('name')
                        self.imported.add(self.text(name))
                        self.providers[self.key(name)].append((node, node))
                    elif part.type in {'import_clause', 'namespace_import'}:
                        for name in part.named_children:
                            if name.type == 'identifier':
                                self.imported.add(self.text(name))
                                self.providers[self.key(name)].append((node, node))

    def text(self, node):
        return self.raw[node.start_byte:node.end_byte].decode()

    def key(self, node):
        return self.bindings.key(self.text(node), node)

    def bound(self, node):
        return self.bindings.bound(self.text(node), node) or self.text(node) in self.imported

    def provider(self, node):
        if node.type != 'identifier':
            return None
        key = self.key(node)
        providers = self.providers[key]
        # A reassigned local is not a transparent callback/value alias.
        if len(providers) != 1 or self.writes[key]:
            return None
        return providers[0]

    def resolve(self, node, seen=frozenset()):
        if node.id in seen:
            return node
        if node.type in {'parenthesized_expression', 'as_expression', 'non_null_expression'}:
            return self.resolve(node.named_children[0], seen | {node.id})
        provider = self.provider(node)
        return self.resolve(provider[0], seen | {node.id}) if provider else node

    def reference_key(self, node):
        """Follow transparent variable aliases without erasing the spy binding."""
        seen = set()
        while node.id not in seen:
            seen.add(node.id)
            provider = self.provider(node)
            if provider is None or provider[0].type != 'identifier':
                break
            node = provider[0]
        return self.key(node)

    def literal(self, node):
        """Exact JS literal contents; differently escaped values are not unified."""
        if node.type == 'string':
            return self.text(node)[1:-1]
        return None

    def path_of(self, node, seen=frozenset()):
        """A global property path; local variables are never global by spelling."""
        if node.id in seen:
            return None
        if node.type == 'identifier':
            if not self.bound(node):
                name = self.text(node)
                return () if name in GLOBAL_OBJECTS else (name,)
            provider = self.provider(node)
            if provider:
                return self.path_of(provider[0], seen | {node.id})
        elif node.type in {'member_expression', 'subscript_expression'}:
            base = self.path_of(node.child_by_field_name('object'), seen | {node.id})
            prop = node.child_by_field_name('property') or node.child_by_field_name('index')
            name = self.text(prop) if prop.type == 'property_identifier' else self.literal(prop)
            if base is not None and name is not None:
                return (*base, name)
        elif node.type == 'parenthesized_expression':
            return self.path_of(node.named_children[0], seen | {node.id})
        return None

    def receipt(self, node, **fields):
        return {'source': self.sid, 'path': self.path, 'sha256': self.sha,
                'range': _span(node), **fields}

    def functions_called(self, node):
        if node.type not in {'call_expression', 'new_expression'}:
            return None
        callee = node.child_by_field_name('function') or node.child_by_field_name('constructor')
        resolved = self.resolve(callee)
        return resolved if resolved.type in FUNCTIONS else None

    def body_nodes(self, function):
        return _walk(function.child_by_field_name('body'), descend_functions=False)

    def dependencies(self, declaration):
        """Concrete same-file lexical declarations, with lexical shadowing."""
        ranges, pending, expanded = [_span(declaration)], [declaration], set()
        while pending:
            current = pending.pop()
            if current.id in expanded:
                continue
            expanded.add(current.id)
            for node in _walk(current):
                if node.type not in {'identifier', 'shorthand_property_identifier', 'type_identifier'}:
                    continue
                for _, owner in self.providers[self.key(node)]:
                    if not _inside(owner, ranges):
                        ranges.append(_span(owner))
                        pending.append(owner)
        return _merge_ranges(ranges)


def _object_values(source, node, prefix=()):
    resolved = source.resolve(node)
    if resolved.type != 'object':
        yield prefix, node
        return
    if not resolved.named_children and prefix:
        yield prefix, node
        return
    for pair in resolved.named_children:
        if pair.type == 'pair':
            key, value = pair.child_by_field_name('key'), pair.child_by_field_name('value')
            name = source.text(key) if key.type in {'property_identifier', 'identifier'} else source.literal(key)
            if name is not None:
                yield from _object_values(source, value, (*prefix, name))
        elif pair.type == 'shorthand_property_identifier':
            yield (*prefix, source.text(pair)), pair


def _copy_parameter(source, function):
    """Recognize an explicit for-in copy from one parameter to a native global.

    Both subscripts and the loop iterable must use the same lexical bindings.
    An arbitrary helper receiving an object literal is not a global write.
    """
    parameters = function.child_by_field_name('parameters')
    if parameters is None:
        return []
    arguments = [p.child_by_field_name('pattern') or p for p in parameters.named_children]
    slots = {source.key(p): i for i, p in enumerate(arguments) if p.type == 'identifier'}
    copies = []
    for loop in source.body_nodes(function):
        if loop.type != 'for_in_statement' or not any(c.type == 'in' for c in loop.children):
            continue
        key, values = loop.child_by_field_name('left'), loop.child_by_field_name('right')
        if (key.type != 'identifier' or values.type != 'identifier' or source.key(values) not in slots
                or source.writes[source.key(values)]):
            continue
        for assignment in _walk(loop.child_by_field_name('body'), descend_functions=False):
            if assignment.type != 'assignment_expression':
                continue
            left, right = assignment.child_by_field_name('left'), assignment.child_by_field_name('right')
            if left.type != 'subscript_expression' or right.type != 'subscript_expression':
                continue
            target, origin = left.child_by_field_name('object'), right.child_by_field_name('object')
            li, ri = left.child_by_field_name('index'), right.child_by_field_name('index')
            if (source.path_of(target) == () and origin.type == li.type == ri.type == 'identifier'
                    and source.key(origin) == source.key(values)
                    and source.key(li) == source.key(ri) == source.key(key)):
                copies.append((slots[source.key(values)], assignment))
    return copies


def _agent_profile(source, program):
    selected = [n for n in source.nodes if _inside(n, program['ranges'])]
    pending = [n for n in selected if n.parent is None or not _inside(n.parent, program['ranges'])]
    nodes, visited = [], set()
    while pending:
        entry = pending.pop()
        if entry.id in visited:
            continue
        visited.add(entry.id)
        if entry.type in FUNCTIONS:
            # A selected helper declaration alone is not an executed setup.
            if _span(entry) != program['body_range']:
                continue
            entry = entry.child_by_field_name('body')
        for node in _walk(entry, descend_functions=False):
            if node.type in FUNCTIONS:
                continue
            nodes.append(node)
            if node.type == 'call_expression':
                function = source.functions_called(node)
                callbacks = [source.resolve(a) for a in node.child_by_field_name('arguments').named_children]
                for called in [function, *callbacks]:
                    if called is not None and called.type in FUNCTIONS and _inside(called, program['ranges']):
                        pending.append(called.child_by_field_name('body'))
    writes, injected, observations = [], defaultdict(list), []
    direct = defaultdict(list)
    global_writes = set()
    relevant = {n.id for n in nodes}
    for node in nodes:
        values = []
        if node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
            left = node.child_by_field_name('left') or node.child_by_field_name('argument')
            for target in _assignment_targets(left):
                path = source.path_of(target)
                if path:
                    global_writes.add((path, tuple(_span(node))))
                    if target == left and node.type == 'assignment_expression':
                        right = node.child_by_field_name('right')
                        values.extend((key, value, [source.receipt(node)])
                                      for key, value in _object_values(source, right, path))
        elif node.type == 'call_expression':
            function = source.functions_called(node)
            arguments = node.child_by_field_name('arguments').named_children
            if function is not None and _inside(function, program['ranges']):
                for slot, assignment in _copy_parameter(source, function):
                    if slot < len(arguments):
                        for key, value in _object_values(source, arguments[slot]):
                            if not key:
                                continue
                            global_writes.add((key[:1], tuple(_span(node))))
                            values.append((key, value, [source.receipt(node), source.receipt(assignment)]))
        for path, value, receipts in values:
            if len(path) >= 2:
                writes.append({'state': path, 'value': source.text(value), 'receipts': receipts})
            if value.type in FUNCTIONS or value.type in {
                    'call_expression', 'identifier', 'shorthand_property_identifier', 'member_expression'}:
                direct[path].append((path, receipts))
            if value.type in {'identifier', 'shorthand_property_identifier'}:
                key = source.reference_key(value)
                mutations = [n for n in source.writes[key] if n.id in relevant]
                # A spy injected before reassignment is not the later observed spy.
                # Multiple definitions are intentionally left unresolved here.
                initializers = [n for n, owner in source.providers[key]
                                if n.type != 'identifier' and _inside(owner, program['ranges'])]
                if (len(mutations) + len(initializers) <= 1
                        and all(n.end_byte <= receipts[0]['range'][0] for n in mutations)):
                    injected[key].append((path, receipts))

    for call in nodes:
        if call.type != 'call_expression':
            continue
        function = call.child_by_field_name('function')
        if function.type != 'member_expression':
            continue
        # The matcher syntax is generic test vocabulary, never a producer API.
        matcher = source.text(function.child_by_field_name('property'))
        if matcher not in {'calledWith', 'calledWithExactly', 'toHaveBeenCalledWith', 'toHaveBeenLastCalledWith'}:
            continue
        subjects = []
        receiver = function.child_by_field_name('object')
        while receiver.type == 'member_expression':
            receiver = receiver.child_by_field_name('object')
        if receiver.type == 'call_expression':
            subjects.extend(receiver.child_by_field_name('arguments').named_children)
        arguments = list(call.child_by_field_name('arguments').named_children)
        # Also accept assert.calledWith(injectedFunction, 'event').
        if arguments and arguments[0].type in {'identifier', 'member_expression'}:
            subjects.append(arguments.pop(0))
        if not arguments or source.literal(arguments[0]) is None:
            continue
        for subject in subjects:
            endpoints = list(direct.get(source.path_of(subject), ()))
            if subject.type == 'identifier':
                for binding in injected.get(source.reference_key(subject), ()):
                    if binding not in endpoints:
                        endpoints.append(binding)
            for emitter, receipts in endpoints:
                competing = {site for target, site in global_writes
                             if target == emitter[:len(target)] or emitter == target[:len(emitter)]}
                if len(competing) != 1:
                    continue
                observations.append({'emitter': emitter, 'event': source.literal(arguments[0]),
                                     'receipts': [*receipts, source.receipt(call)]})
    return {'writes': writes, 'observations': observations}


def _guard_states(source, expression, seen=frozenset()):
    """Only condition values and a resolved helper's returned values are reads."""
    found = []
    for node in _walk(expression, descend_functions=False):
        if node.type in {'member_expression', 'subscript_expression'}:
            path = source.path_of(node)
            if path and len(path) >= 2:
                found.append((path, [source.receipt(node)]))
        elif node.type == 'call_expression':
            function = source.functions_called(node)
            if function is not None and function.id not in seen:
                for statement in source.body_nodes(function):
                    if statement.type == 'return_statement':
                        for path, receipts in _guard_states(source, statement, seen | {function.id}):
                            found.append((path, [source.receipt(node), *receipts]))
    return found


def _controls(guard, operation):
    """Branch containment or an earlier direct early-return guard in its block."""
    for field in ('consequence', 'alternative'):
        branch = guard.child_by_field_name(field)
        if branch is not None and _inside(operation, [_span(branch)]):
            return True
    branch = guard.child_by_field_name('consequence')
    statements = branch.named_children if branch.type == 'statement_block' else [branch]
    exits = bool(statements) and statements[-1].type in {'return_statement', 'throw_statement'}
    return (exits and guard.child_by_field_name('alternative') is None
            and guard.parent.type == 'statement_block' and guard.end_byte <= operation.start_byte
            and _inside(operation, [_span(guard.parent)]))


def _callback_events(source, function, inherited=(), chain=(), seen=frozenset()):
    if function.id in seen:
        return []
    seen = seen | {function.id}
    nodes = list(source.body_nodes(function))
    guards = [(n, _guard_states(source, n.child_by_field_name('condition')))
              for n in nodes if n.type == 'if_statement']
    events = []
    for call in nodes:
        if call.type != 'call_expression':
            continue
        controls = [*inherited, *((path, [source.receipt(guard), *receipts])
                    for guard, reads in guards if _controls(guard, call) for path, receipts in reads)]
        callee = call.child_by_field_name('function')
        arguments = call.child_by_field_name('arguments').named_children
        emitter = source.path_of(callee)
        if emitter and arguments and source.literal(arguments[0]) is not None:
            for state, receipts in controls:
                events.append({'state': state, 'emitter': emitter, 'event': source.literal(arguments[0]),
                               'guard': receipts, 'production': [*chain, source.receipt(call)]})
        helper = source.functions_called(call)
        if helper is not None:
            events.extend(_callback_events(source, helper, controls, (*chain, source.receipt(call)), seen))
    return events


def _callbacks(source, declaration):
    """Callbacks passed directly, by alias, or as members of a registered owner."""
    found, pending, visited, calls = [], [declaration], set(), []
    while pending:
        owner = pending.pop()
        if owner.id in visited:
            continue
        visited.add(owner.id)
        for call in source.body_nodes(owner):
            if call.type != 'call_expression':
                continue
            helper = source.functions_called(call)
            if helper is not None:
                pending.append(helper)
            else:
                calls.append(call)
    for call in calls:
        callee = call.child_by_field_name('function')
        for slot, argument in enumerate(call.child_by_field_name('arguments').named_children):
            value = source.resolve(argument)
            if value.type in FUNCTIONS:
                found.append((value, [source.receipt(call, argument_slot=slot,
                                                   interface=source.text(callee))]))
            elif value.type == 'new_expression':
                owner = source.functions_called(value)
                if owner is None:
                    continue
                assignments = list(source.body_nodes(owner))
                writes = defaultdict(set)
                for mutation in [*assignments, *source.nodes]:
                    if mutation.type not in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                        continue
                    left = mutation.child_by_field_name('left') or mutation.child_by_field_name('argument')
                    for target in _assignment_targets(left):
                        if target.type not in {'member_expression', 'subscript_expression'}:
                            continue
                        obj = target.child_by_field_name('object')
                        prop = target.child_by_field_name('property') or target.child_by_field_name('index')
                        member = source.text(prop) if prop.type == 'property_identifier' else source.literal(prop)
                        this_owner = obj.type == 'this' and mutation in assignments
                        instance = (argument.type == obj.type == 'identifier'
                                    and source.reference_key(argument) == source.reference_key(obj))
                        if this_owner or instance:
                            writes[member].add(mutation.id)
                for assignment in assignments:
                    if assignment.type != 'assignment_expression':
                        continue
                    left, right = assignment.child_by_field_name('left'), assignment.child_by_field_name('right')
                    callback = source.resolve(right)
                    if (left.type == 'member_expression' and left.child_by_field_name('object').type == 'this'
                            and callback.type in FUNCTIONS
                            and len(writes[source.text(left.child_by_field_name('property'))]) == 1):
                        found.append((callback, [source.receipt(call, argument_slot=slot,
                                                               interface=source.text(callee)),
                                                 source.receipt(value, role='registered_owner'),
                                                 source.receipt(assignment, role='owner_callback',
                                                                member=source.text(left))]))
    return found


def _setup_revisions(connections, profiles, sources, outcome):
    """Retire a callback edge only in favor of an observed run of the same test and relation."""
    agents = {a['id']: a for a, _ in profiles}

    @cache
    def expression(sid, lo, hi, role):
        source = sources[sid]
        if role == 'A_write':
            node = source.root.descendant_for_byte_range(lo, hi - 1)
            return tuple(source.raw[a:b] for a, b in source.dependencies(node))
        return (source.raw[lo:hi],)

    rivals = defaultdict(list)
    for edge in connections:
        agent = agents[edge['A']]
        if agent['kind'] == 'formal_test':
            source = sources[agent['source']]
            body = source.raw[slice(*agent['body_range'])]
            sites = {(r['range'][0], r['range'][1], role) for m in edge['source_receipts']
                     for role in ('A_write', 'A_observation') for r in m[role]}
            evidence = tuple((role, expression(source.sid, lo, hi, role)) for lo, hi, role in sorted(sites))
            rivals[source.path, agent['name'], body, edge['B'], edge['relation_key'], evidence].append(edge)

    @cache
    def units(sid):
        source = sources[sid]
        return discover(source.path, source.raw)

    @cache
    def run(a):
        agent = agents[a]
        source = sources[agent['source']]
        parsed = units(source.sid)
        matches = [u for u in parsed['units'] if u['name'] == agent['name']]
        if (len(matches) != 1 or matches[0].get('registration_status') == 'unknown'
                or parsed['ranges'][matches[0]['id']] != agent['body_range']):
            return None
        *suite, test = agent['name'].split(' > ')
        hooks = [[n.start_point.row + 1, n.end_point.row + 1] for n in source.nodes
                 if n.type == 'call_expression' and n.child_by_field_name('function').type == 'identifier'
                 and source.text(n.child_by_field_name('function')) in {'before', 'beforeEach', 'beforeAll', 'setup'}
                 and _inside(n, agent['ranges'])]
        if hooks:
            return outcome(agent, tuple(suite), test, hooks)

    excluded = {}
    for versions in rivals.values():
        if len({agents[e['A']]['sha256'] for e in versions}) < 2:
            continue
        observed = [e['A'] for e in versions if run(e['A']) == 'observed']
        if observed:
            for e in versions:
                if run(e['A']) == 'setup_failed':
                    excluded[e['A'], e['B']] = {**e, 'reason': 'all_runs_failed_in_named_setup',
                                                 'observed_alternatives': observed,
                                                 'execution_refs': agents[e['A']]['execution_refs']}
    return [e for e in connections if (e['A'], e['B']) not in excluded], list(excluded.values())


def recover_callback_donors(agent_programs, sources, submitted_sha, *, setup_outcome=None):
    """Return ``programs``, ``connections`` and explicit parse ``unresolved``.

    Sources have ``path/text/sha256`` fields. ``submitted_sha`` is the caller's
    path-to-SHA256 map for the actual submitted state, not an optional hint.
    Agent programs retain the validation_programs schema and original ranges.
    Each relation identifies a concrete donor declaration and registration,
    shared global state, and observed global event producer. No labels or task
    taxonomy participate. Unsupported dynamic flows simply establish no edge.
    """
    cache, unresolved, profiles = {}, [], []

    def parsed(sid):
        if sid not in cache:
            source = _Source(sid, sources[sid])
            cache[sid] = source
            if source.root.has_error:
                unresolved.append({'source': sid, 'path': source.path, 'sha256': source.sha,
                                   'reason': 'source_parse_error',
                                   'ranges': [_span(n) for n in source.nodes if n.type == 'ERROR' or n.is_missing]})
        return cache[sid]

    for program in agent_programs:
        if PurePosixPath(program['path']).suffix not in JS_SUFFIXES:
            continue
        source = parsed(program['source'])
        if not source.root.has_error:
            profiles.append((program, _agent_profile(source, program)))

    programs, connections = {}, []
    if not any(p['writes'] and p['observations'] for _, p in profiles):
        return {'programs': [], 'connections': [], 'unresolved': unresolved}
    donor_versions = set()
    for sid, entry in sources.items():
        if (PurePosixPath(entry['path']).suffix not in JS_SUFFIXES
                or submitted_sha.get(entry['path']) != entry['sha256']):
            continue
        version = (entry['path'], entry['sha256'])
        if version in donor_versions:
            continue
        donor_versions.add(version)
        source = parsed(sid)
        if source.root.has_error:
            continue
        for declaration in source.root.named_children:
            if declaration.type != 'function_declaration':
                continue
            callbacks = [(callback, registration, _callback_events(source, callback))
                         for callback, registration in _callbacks(source, declaration)]
            for agent, profile in profiles:
                matches = []
                for callback, registration, events in callbacks:
                    for event in events:
                        for write in profile['writes']:
                            if write['state'] != event['state']:
                                continue
                            for observed in profile['observations']:
                                if (observed['emitter'], observed['event']) != (event['emitter'], event['event']):
                                    continue
                                matches.append({'state': list(event['state']), 'emitter': list(event['emitter']),
                                                'event': event['event'], 'callback': source.receipt(callback),
                                                'registration': registration, 'A_write': write['receipts'],
                                                'A_observation': observed['receipts'], 'B_guard': event['guard'],
                                                'B_production': event['production']})
                if not matches:
                    continue
                start, end = _span(declaration)
                identity = hashlib.sha256((sid + '\0' + str(start) + ':' + str(end)).encode()).hexdigest()
                if identity not in programs:
                    ranges = source.dependencies(declaration)
                    programs[identity] = {'id': identity, 'source': sid, 'path': source.path,
                        'sha256': source.sha, 'name': source.text(declaration.child_by_field_name('name')),
                        'kind': 'production_callback', 'agent_eligible': False, 'ranges': ranges,
                        'body_range': [start, end], 'text': '\n'.join(source.raw[a:b].decode() for a, b in ranges),
                        'carrier_ids': [], 'execution_actions': [], 'support_sources': [sid], 'parts': [],
                        'basis': 'submitted_callback_declaration_and_lexical_dependencies'}
                # One relation per concrete component, with all its event/control receipts.
                key = ('global_state_callback', source.path, (start, end),
                       tuple(sorted({tuple(m['state']) for m in matches})),
                       tuple(sorted({(tuple(m['emitter']), m['event']) for m in matches})))
                connections.append({'A': agent['id'], 'B': identity,
                                    'kind': 'shared_global_guard_callback', 'relation_key': key,
                                    'source_receipts': matches})
    if setup_outcome is not None:
        connections, excluded = _setup_revisions(connections, profiles, cache, setup_outcome)
        unresolved.extend(excluded)
    return {'programs': list(programs.values()), 'connections': connections, 'unresolved': unresolved}
