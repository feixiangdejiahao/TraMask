"""Rank source-backed callback observers for ordered JavaScript state changes."""

from collections import defaultdict
from pathlib import PurePosixPath
from posixpath import dirname, join, normpath

from eviweave.anchors import _parser, test_path
from eviweave.directed_index import _grammar
from eviweave.go_fixture_bindings import _children, _nodes
from eviweave.js_public_identity import ModuleIndex, _imports
from eviweave.material_behavior import original_coordinates
from eviweave.program_bindings import JavaScriptBindings

from .event_handoff import Program
from .event_uses import _field, _member, _statement


def _text(node):
    return node.text.decode()


def _args(node):
    return _children(_field(node, 'arguments'))


def _without_non_null(node):
    return _children(node)[0] if node is not None and node.type == 'non_null_expression' else node


class SourceIndex(ModuleIndex):
    def relative(self, path, module):
        candidate = normpath(join(dirname(path), module))
        if PurePosixPath(candidate).suffix:
            return super().relative(path, module)
        paths = [p for p in (candidate, candidate + '.ts', candidate + '.js',
                             join(candidate, 'index.ts'), join(candidate, 'index.js')) if p in self.sources]
        return paths[0] if len(paths) == 1 else None

    def exports(self, path):
        if path in self.parsed:
            return self.parsed[path]
        exports = super().exports(path)
        raw = self.sources[path]['text'].encode()
        root = _parser(_grammar(path)).parse(raw).root_node
        bindings = JavaScriptBindings(raw, root)
        definitions = defaultdict(list)
        writes = set()
        for statement in _children(root):
            if statement.type == 'function_declaration':
                definitions[_text(_field(statement, 'name'))].append(statement)
        for node in _nodes(root):
            if node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                writes.update(bindings.written_keys(_field(node, 'left') or _field(node, 'argument')))
        for statement in _children(root):
            declaration = _field(statement, 'declaration') if statement.type == 'export_statement' else None
            if declaration is None or declaration.type != 'lexical_declaration' or not _text(declaration).startswith('const '):
                continue
            for item in _children(declaration):
                name, value = _field(item, 'name'), _field(item, 'value')
                if (name is None or name.type != 'identifier' or value is None or value.type != 'identifier'
                        or len(definitions[_text(value)]) != 1):
                    continue
                if bindings.key(_text(value), value) in writes or bindings.key(_text(name), name) in writes:
                    continue
                provider, = definitions[_text(value)]
                exports[_text(name)] = ('declaration', provider.start_byte, provider.end_byte)
        return exports


class JavaScript(Program):
    def __init__(self, material, modules):
        super().__init__(material)
        self.modules = modules
        self.imports = _imports(self.raw, self.root)

    def imported(self, node):
        if node.type != 'identifier' or _text(node) not in self.imports:
            return None
        module, members = self.imports[_text(node)]
        return self.modules.declaration(self.modules.module(self.material['path'], module), members)

    def access(self, node):
        if node.type == 'identifier':
            return self.key(node), ()
        if node.type == 'member_expression':
            parent = self.access(_field(node, 'object'))
            if parent is not None:
                return parent[0], (*parent[1], _text(_field(node, 'property')))
        if node.type == 'call_expression':
            parent = self.access(_field(node, 'function'))
            if parent is not None:
                return parent[0], (*parent[1], None)
        return None

    def lookup(self, binding):
        key = self.key(binding)
        entries = self.declarations[key]
        if len(entries) != 1 or entries[0].end_byte >= binding.start_byte:
            return None
        writes = [n for n in self.writes[key] if entries[0].end_byte <= n.start_byte < binding.start_byte]
        if any(n.type != 'assignment_expression' or _field(n, 'left').type != 'identifier' for n in writes):
            return None
        calls = [_without_non_null(n) for n in [_field(entries[0], 'value'), *(_field(w, 'right') for w in writes)]]
        origins = []
        for call in calls:
            if call is None or call.type != 'call_expression':
                return None
            declaration = self.imported(_field(call, 'function'))
            arguments = _args(call)
            if (declaration is None or len(arguments) != 2 or arguments[0].type != 'member_expression'
                    or arguments[1].type != 'identifier'):
                return None
            origins.append((declaration, _text(_field(arguments[0], 'property')),
                            _text(arguments[0]), self.key(arguments[1])))
        if len(set(origins)) == 1:
            return origins[0][:2], calls[0]
        return None

    def site_ref(self, node):
        return {'source': self.material['source'], 'range': self.location(node)}


def _submitted_javascript(sources, submitted):
    versions = {p['path']: sid for sid, p in sources.items()
                if submitted.get(p['path']) == p['sha256'] and _grammar(p['path']) in {'.ts', '.tsx'}}
    index = SourceIndex(sources, submitted, [])
    for path, sid in sorted(versions.items()):
        source = sources[sid]
        if test_path(path) or ('for' not in source['text'] and 'add' not in source['text']):
            continue
        yield JavaScript({**source, 'source': sid, 'ranges': [(0, len(source['text'].encode()))]}, index)


def _owner(node, types):
    while node is not None and node.type not in types:
        node = node.parent
    return node


def registry_callbacks(sources, submitted):
    """Join typed callback registration and dispatch by the same declared index and field."""
    registrations, dispatches = defaultdict(list), defaultdict(list)
    for source in _submitted_javascript(sources, submitted):
        if source.root.has_error:
            continue
        for node in source.nodes:
            if node.type == 'method_definition':
                _registration_sites(source, node, registrations)
            elif node.type == 'for_in_statement':
                _dispatch_sites(source, node, dispatches)
    result = defaultdict(list)
    for key in sorted(registrations.keys() & dispatches.keys()):
        for factory, method, registration in registrations[key]:
            result[factory, method].append({'index': key, 'registration': registration,
                                            'dispatches': dispatches[key]})
    return dict(result)


def _registration_sites(source, method, registrations):
    parameters = _children(_field(method, 'parameters'))
    if len(parameters) != 2 or not any(n.type == 'function_type' for n in _nodes(parameters[1])):
        return
    factory = _owner(method.parent, {'function_declaration'})
    if factory is None:
        return
    declaration = source.modules.declaration(source.material['path'], [_text(_field(factory, 'name'))])
    callback = _field(parameters[1], 'pattern')
    if declaration is None or callback is None or callback.type != 'identifier':
        return
    for call in _nodes(_field(method, 'body')):
        if call.type != 'call_expression' or (member := _member(call)) is None:
            continue
        receiver, mutation = member
        arguments = _args(call)
        if (mutation != 'add' or receiver.type != 'member_expression' or len(arguments) != 1
                or arguments[0].type != 'identifier' or source.key(arguments[0]) != source.key(callback)):
            continue
        base = _field(receiver, 'object')
        lookup = source.lookup(base) if base.type == 'identifier' else None
        if lookup is not None:
            key, get = lookup
            cell = _text(_field(receiver, 'property'))
            registrations[(*key, cell)].append((declaration, _text(_field(method, 'name')), {
                'method': source.site_ref(method), 'lookup': source.site_ref(get), 'write': source.site_ref(call),
            }))


def _dispatch_sites(source, loop, dispatches):
    receiver, callback = _field(loop, 'right'), _field(loop, 'left')
    if receiver is None or receiver.type != 'member_expression' or callback.type != 'identifier':
        return
    base = _field(receiver, 'object')
    lookup = source.lookup(base) if base.type == 'identifier' else None
    if lookup is None:
        return
    key, get = lookup
    cell = _text(_field(receiver, 'property'))
    for call in _nodes(_field(loop, 'body')):
        if call.type != 'call_expression':
            continue
        function = _field(call, 'function')
        if function.type == 'identifier' and source.key(function) == source.key(callback):
            dispatches[(*key, cell)].append({'lookup': source.site_ref(get), 'loop': source.site_ref(loop),
                                          'call': source.site_ref(call), 'arity': len(_args(call))})


def _world_factory(test, name):
    initializer = test.initializer(name)
    if initializer is not None and initializer.type == 'call_expression':
        factory = test.imported(_field(initializer, 'function'))
        if factory is not None:
            return factory, test.site_ref(initializer)
    return None


def _selector(node):
    head = _field(node, 'function') if node.type == 'call_expression' else node
    return head if head.type == 'identifier' else None


def _statement_calls(test):
    blocks = defaultdict(list)
    for node in test.nodes:
        if node.type == 'call_expression' and (statement := _statement(node)) is not None:
            blocks[statement.parent.id].append(node)
    return blocks


def _matching_assertions(test):
    observations = {}
    for call, statement in test.assertions():
        root = call
        while root.type in {'call_expression', 'member_expression'}:
            member = _field(root, 'function') if root.type == 'call_expression' else root
            if member.type != 'member_expression':
                break
            root = _field(member, 'object')
        if root.type == 'call_expression' and len(_args(root)) == 1 and _args(root)[0].type == 'identifier':
            observations[root.id] = (root, statement)
    return observations.values()


def _buffered_changes(test, group):
    for call in group:
        member = _member(call)
        arguments = _args(call)
        if member is None or len(arguments) != 2 or arguments[0].type != 'identifier':
            continue
        owner, method = member
        if owner.type != 'member_expression' or _field(owner, 'object').type != 'identifier':
            continue
        registry_owner = _field(owner, 'object')
        selector = _selector(arguments[1])
        if selector is not None:
            yield (registry_owner, _text(_field(owner, 'property')), method, arguments[0], selector, arguments[1], call)


def _commit(test, group, owner, path, lower, upper):
    calls = [call for call in group if lower < call.start_byte < upper and not _args(call)
             and (member := _member(call)) is not None and test.access(member[0]) == (test.key(owner), (path,))]
    return calls[0] if len(calls) == 1 else None


def _local_origin(test, node):
    initializer = test.initializer(node)
    if initializer is not None and initializer.type == 'call_expression':
        origin = test.imported(_field(initializer, 'function'))
        if origin is not None:
            return origin, tuple(_text(part) for part in _args(initializer))
    return None


def _observe(test, registration, callback, observations):
    provider = test.initializer(callback)
    if provider is None or provider.type != 'call_expression' or _args(provider):
        return []
    member = _member(provider)
    if (member is None or member[0].type != 'identifier'
            or test.imports.get(_text(member[0])) != ('vitest', ['vi']) or member[1] != 'fn'):
        return []
    block = _statement(registration).parent
    return [probe for probe, statement in observations if statement.parent == block
            and registration.end_byte < probe.start_byte and test.key(_args(probe)[0]) == test.key(callback)]


def _fixtures(test, group):
    for owner, path, method, entity, selector, value, call in _buffered_changes(test, group):
        factory = _world_factory(test, owner)
        selector_origin = _local_origin(test, selector)
        initial = test.initializer(entity)
        if (factory is None or selector_origin is None or initial is None or initial.type != 'call_expression'
                or (member := _member(initial)) is None or test.access(member[0]) != test.access(owner)):
            continue
        matching = [item for item in _args(initial) if (head := _selector(item)) is not None
                    and test.key(head) == test.key(selector)]
        if value.type != 'call_expression' or len(_args(value)) != 1 or _args(value)[0].type != 'string':
            continue
        targets = {test.key(_args(item)[0]) for item in matching if item.type == 'call_expression'
                   and len(_args(item)) == 1 and _args(item)[0].type == 'identifier'
                   and (target := test.initializer(_args(item)[0])) is not None and target.type == 'call_expression'
                   and (target_member := _member(target)) is not None
                   and test.access(target_member[0]) == test.access(owner)}
        if len(targets) < 2:
            continue
        commit = _commit(test, group, owner, path, call.end_byte, float('inf'))
        if commit is not None:
            yield {'role': 'multi_member_mutation', 'factory': factory[0], 'selector': selector_origin,
                   'shape': (path, method, _text(_args(value)[0])), 'operation': test.site_ref(call),
                   'commit': test.site_ref(commit), 'entity': test.site_ref(initial), 'count': len(targets)}


def _observed_changes(test, blocks, registry):
    observations = _matching_assertions(test)
    for group in blocks.values():
        changes = list(_buffered_changes(test, group))
        for registration in group:
            member, arguments = _member(registration), _args(registration)
            if (member is None or member[0].type != 'identifier' or len(arguments) != 2
                    or any(node.type != 'identifier' for node in arguments)):
                continue
            owner, method = member
            selector, callback = arguments
            factory, origin = _world_factory(test, owner), _local_origin(test, selector)
            if factory is None or origin is None or (factory[0], method) not in registry:
                continue
            for observer in _observe(test, registration, callback, observations):
                for world, path, mutation, entity, resource, value, call in changes:
                    if (not registration.end_byte < call.start_byte < observer.start_byte
                            or test.key(world) != test.key(owner) or test.key(resource) != test.key(selector)):
                        continue
                    commit = _commit(test, group, owner, path, call.end_byte, observer.start_byte)
                    if commit is None:
                        continue
                    initial = test.initializer(entity)
                    if (initial is None or initial.type != 'call_expression' or (ctor := _member(initial)) is None
                            or test.access(ctor[0]) != test.access(owner)):
                        continue
                    receipt = {'factory': factory[0], 'selector': origin, 'fixture': factory[1],
                               'registry': registry[factory[0], method], 'register': test.site_ref(registration),
                               'observe': test.site_ref(observer), 'commit': test.site_ref(commit),
                               'operation': test.site_ref(call), 'entity': test.site_ref(initial)}
                    value_args = _args(value) if value.type == 'call_expression' else ()
                    if (len(value_args) == 1 and value_args[0].type == 'string'
                            and any(d['arity'] == 2 for row in receipt['registry'] for d in row['dispatches'])):
                        yield {**receipt, 'role': 'multi_member_observer',
                               'shape': (path, mutation, _text(value_args[0]))}
                    matching_initial = any((head := _selector(item)) is not None and test.key(head) == test.key(selector)
                                           for item in _args(initial))
                    if not matching_initial or value.type != 'call_expression':
                        continue
                    for other_owner, other_path, other, other_entity, other_resource, other_value, first in changes:
                        if (registration.end_byte < first.start_byte < call.start_byte
                                and other != mutation and other_path == path and other_value.type == 'identifier'
                                and (test.key(other_owner), test.key(other_entity), test.key(other_resource))
                                == (test.key(owner), test.key(entity), test.key(selector))):
                            yield {**receipt, 'role': 'ordered_observer', 'first': test.site_ref(first),
                                   'shape': (path, mutation), 'registration_method': method}


def _callback_changes(test, blocks):
    for host in test.nodes:
        if host.type != 'call_expression' or (member := _member(host)) is None:
            continue
        receiver = test.access(member[0])
        if receiver is None or None not in receiver[1]:
            continue
        for callback in _args(host):
            if callback.type != 'arrow_function' or _field(callback, 'body').type != 'statement_block':
                continue
            parameters = _field(callback, 'parameters') or _field(callback, 'parameter')
            keys = {test.key(n) for n in _nodes(parameters) if n.type == 'identifier'}
            for owner, path, method, entity, selector, _, call in _buffered_changes(test, blocks.get(_field(callback, 'body').id, ())):
                factory, origin = _world_factory(test, owner), _local_origin(test, selector)
                if (factory is not None and origin is not None and test.key(owner) == receiver[0]
                        and test.key(entity) in keys):
                    yield {'role': 'scoped_mutation', 'factory': factory[0], 'selector': origin,
                           'fixture': factory[1], 'shape': (path, method), 'scope': test.site_ref(host),
                           'operation': test.site_ref(call)}


def callback_links(programs, pairs, sources, submitted):
    registry = registry_callbacks(sources, submitted)
    if not registry:
        return {}
    modules = SourceIndex(sources, submitted, [])
    profiles = {}
    for index in sorted({i for pair in pairs for i in (pair['a'], pair['b'])}):
        program = programs[index]
        if program['kind'] not in {'formal_test', 'repository_test'} or _grammar(program['path']) not in {'.ts', '.tsx'}:
            continue
        if not any(method in program['text'] for _, method in registry) and '=>' not in program['text']:
            continue
        test = JavaScript(program, modules)
        if test.root.has_error:
            continue
        blocks = _statement_calls(test)
        profiles[index] = [*_observed_changes(test, blocks, registry), *_callback_changes(test, blocks),
                           *(row for group in blocks.values() for row in _fixtures(test, group))]
    links = defaultdict(list)
    compatible = {('ordered_observer', 'scoped_mutation'), ('multi_member_mutation', 'multi_member_observer')}
    for index, pair in enumerate(pairs):
        for left, right in ((pair['a'], pair['b']), (pair['b'], pair['a'])):
            for host in profiles.get(left, ()):
                for donor in profiles.get(right, ()):
                    roles = host['role'], donor['role']
                    if roles not in compatible or any(host[k] != donor[k] for k in ('factory', 'selector', 'shape')):
                        continue
                    if roles[0] == 'ordered_observer' and host['fixture'] != donor['fixture']:
                        continue
                    links[index].append({'host_index': left, 'donor_index': right, 'host': host, 'donor': donor})
    return dict(links)


def ranking_relations(programs, projection, links):
    def roots(index, operation):
        program = programs[index]
        result = {}
        if operation['source'] != program['source'] or operation['range'] is None:
            return result
        for rows in projection['programs'][index].values():
            for row in rows:
                if 'invocation' not in {port for port, _ in row['ports']}:
                    continue
                for span in row['receipt']['operation_ranges']:
                    mapped = original_coordinates(program['ranges'], span)
                    if (mapped['status'] == 'one_original_interval'
                            and tuple(mapped['source_ranges'][0]) == operation['range']):
                        result.update((target, row['receipt']) for target in row['targets'])
        return result

    relations, unresolved = defaultdict(dict), []
    for index, candidates in links.items():
        for link in candidates:
            host, donor = link['host'], link['donor']
            a, b = roots(link['host_index'], host['operation']), roots(link['donor_index'], donor['operation'])
            if not a.keys() & b.keys():
                unresolved.append({'pair_index': index, 'reason': 'no_shared_exact_native_operation_root', **link})
            observer = host if host['role'].endswith('observer') else donor
            for target in a.keys() & b.keys():
                atom = ('registry_callback_observation', host['role'],
                        tuple(sorted({d['arity'] for r in observer['registry'] for d in r['dispatches']})))
                relations[index][target, atom] = {'target': target, 'port': 'invocation', 'atom': atom,
                                                 'receipt': {**link, 'host_root': a[target], 'donor_root': b[target]}}
    return {i: list(rows.values()) for i, rows in relations.items()}, unresolved
