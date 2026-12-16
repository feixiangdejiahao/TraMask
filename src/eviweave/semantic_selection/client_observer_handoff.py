"""Link a keyed persisted update to an observation made through a JSX provider."""

import json
from collections import defaultdict
from pathlib import PurePosixPath
from posixpath import dirname, join

from eviweave.anchors import _parser
from eviweave.directed_index import _grammar
from eviweave.go_fixture_bindings import _children, _nodes
from eviweave.js_public_identity import _imports
from eviweave.material_behavior import original_coordinates

from .context_order import CapturedModules, _ordinary_nodes
from .event_handoff import Program, _field, _member


def _text(node):
    return node.text.decode()


def _args(node):
    return _children(_field(node, 'arguments'))


def _fields(node):
    fields = {}
    for pair in _children(node) if node is not None and node.type == 'object' else ():
        if pair.type == 'shorthand_property_identifier':
            fields[_text(pair)] = pair
        elif pair.type == 'pair' and _field(pair, 'key').type == 'property_identifier':
            fields[_text(_field(pair, 'key'))] = _field(pair, 'value')
    return fields


def _parameters(function):
    params = _field(function, 'parameters')
    return [(_field(p, 'pattern') or p) for p in _children(params)] if params is not None else []


class Modules(CapturedModules):
    def __init__(self, sources, submitted):
        super().__init__(sources, submitted, ())
        self.source_nodes = {}
        self.programs = {}
        for path, source in self.sources.items():
            if PurePosixPath(path).name != 'package.json':
                continue
            package = json.loads(source['text'])
            name, exports = package.get('name'), package.get('exports')
            if name is None or not isinstance(exports, dict):
                continue
            cfg = join(dirname(path), 'vite.config.ts')
            default = exports.get('.')
            if isinstance(default, dict) and cfg in self.sources:
                conditions = {_text(child)[1:-1] for node in self.nodes(cfg) if node.type == 'pair'
                              and _text(_field(node, 'key')) == 'conditions'
                              for child in _children(_field(node, 'value')) if child.type == 'string'}
                values = {value for kind, value in default.items() if kind in conditions and isinstance(value, str)}
                if len(values) == 1:
                    exports = {**exports, '.': next(iter(values))}
            self.packages[name].append((source, exports))

    def nodes(self, path):
        if path not in self.source_nodes:
            raw = self.sources[path]['text'].encode()
            self.source_nodes[path] = tuple(_nodes(_parser(_grammar(path)).parse(raw).root_node))
        return self.source_nodes[path]

    def declaration(self, path, members, seen=frozenset()):
        key = path, tuple(members)
        if path is None or not members or key in seen:
            return None
        direct = super().declaration(path, members, seen)
        if direct is not None or members[0] in self.exports(path):
            return direct
        possible = {self.declaration(self.module(path, _text(_field(n, 'source'))[1:-1]), members, seen | {key})
                    for n in self.nodes(path) if n.type == 'export_statement' and n.parent.type == 'program'
                    and any(c.type == '*' for c in n.children) and _field(n, 'source') is not None}
        possible.discard(None)
        return next(iter(possible)) if len(possible) == 1 else None

    def program(self, path):
        if path not in self.programs:
            source = self.sources[path]
            self.programs[path] = Fixture({'path': path, 'source': path, 'text': source['text'],
                                          'ranges': [(0, len(source['text'].encode()))],
                                          'sha256': source['sha256']}, self)
        return self.programs[path]


class Fixture(Program):
    def __init__(self, material, modules):
        super().__init__(material)
        self.modules = modules
        self.imports = _imports(self.raw, self.root)

    def imported(self, node):
        if node.type not in {'identifier', 'type_identifier'} or _text(node) not in self.imports:
            return None
        if self.key(node)[:-1] != self.bindings.file:
            return None
        module, members = self.imports[_text(node)]
        return self.modules.declaration(self.modules.module(self.material['path'], module), members)

    def function(self, node):
        rows = self.functions[self.key(node)]
        return rows[0] if len(rows) == 1 and not self.writes[self.key(node)] else None

    def receipt(self, node):
        return {'source': self.material['source'], 'original': self.location(node),
                'closed': (node.start_byte, node.end_byte), 'sha256': self.material['sha256']}

    def assignments(self, body):
        return [n for n in _ordinary_nodes(body) if n.type == 'variable_declarator']

    def fingerprint(self, node):
        if node.type in {'identifier', 'shorthand_property_identifier'}:
            return 'binding', self.key(node)
        if node.type in {'string', 'number', 'true', 'false', 'null'}:
            return node.type, _text(node)
        if node.type in {'unary_expression', 'binary_expression'}:
            return node.type, tuple(self.fingerprint(n) for n in _children(node)), _text(node)
        return None

    def stored_inputs(self, body):
        for await_node in (n for n in _ordinary_nodes(body) if n.type == 'await_expression'):
            children = _children(await_node)
            if len(children) != 1 or children[0].type != 'call_expression':
                continue
            call, = children
            writer, args = _member(call), _args(call)
            if writer is None or len(args) != 2 or args[1].type != 'call_expression':
                continue
            serialization = _member(args[1])
            values = _args(args[1])
            if (serialization is not None and _text(serialization[0]) == 'JSON'
                    and not self.bindings.bound('JSON', serialization[0]) and serialization[1] == 'stringify'
                    and len(values) == 1 and (record := _fields(values[0]))):
                yield await_node, writer[0], args[0], record

    def object_checks(self, body):
        for node, statement in self.assertions():
            member, args = _member(node), _args(node)
            if (not body.start_byte <= statement.start_byte < body.end_byte or member is None
                    or member[0].type != 'call_expression' or len(args) != 1 or not (fields := _fields(args[0]))):
                continue
            read = _args(member[0])
            if len(read) == 1:
                yield node, read[0], fields


def _globally_imported(fixture, node):
    return fixture.imports.get(_text(node)) if fixture.key(node)[:-1] == fixture.bindings.file else None


def _body(fixture):
    start, stop = fixture.material['body_range']
    return next((node for node in fixture.nodes if node.type in {'arrow_function', 'function_expression'}
                 and node.parent.type == 'arguments' and node.parent.parent.type == 'call_expression'
                 and fixture.location(node.parent.parent) == (start, stop)), None)


def _has_binding(fixture, node, key):
    return any(n.type in {'identifier', 'shorthand_property_identifier'} and fixture.key(n) == key
               for n in _ordinary_nodes(node))


def _storage_hash(fixture, address, record, key, binding_values):
    address = binding_values.get(fixture.key(address), address) if address.type == 'identifier' else address
    template = fixture.initializer(address) if address.type in {'identifier', 'shorthand_property_identifier'} else address
    if template is None or template.type != 'template_string':
        return None
    bindings = {fixture.key(binding_values.get(fixture.key(value), value)) for value in record.values()
                if value.type in {'identifier', 'shorthand_property_identifier'}}
    matches = []
    for piece in _ordinary_nodes(template):
        if piece.type != 'template_substitution' or len(args := _children(piece)) != 1:
            continue
        hashed, = args
        if hashed.type != 'identifier' or fixture.key(hashed) not in bindings:
            continue
        transform = fixture.initializer(hashed)
        if transform is None or transform.type != 'call_expression':
            continue
        inputs = _args(transform)
        if len(inputs) != 1 or inputs[0].type != 'identifier' or fixture.key(inputs[0]) != fixture.key(key):
            continue
        owner = fixture.imported(_field(transform, 'function'))
        if owner is not None:
            matches.append((owner, fixture.receipt(transform)))
    return matches[0] if len(matches) == 1 else None


def _merge_sites(fixture, body):
    for declaration in fixture.assignments(body):
        pattern, setup = _field(declaration, 'name'), _field(declaration, 'value')
        if pattern.type != 'object_pattern' or setup is None or setup.type != 'call_expression':
            continue
        head = _field(setup, 'function')
        helper = fixture.function(head) if head.type == 'identifier' else None
        if helper is None:
            continue
        host = _field(helper, 'body')
        returns = [n for n in _children(host) if n.type == 'return_statement']
        if len(returns) != 1:
            continue
        output = _fields(_children(returns[0])[0])
        bound = {fixture.key(n): output[_text(n)] for n in _children(pattern)
                 if n.type == 'shorthand_property_identifier_pattern' and _text(n) in output}
        params = _parameters(helper)
        supplied = {fixture.key(p): a for p, a in zip(params, _args(setup)) if p.type == 'identifier'}
        for call in _ordinary_nodes(body):
            if call.type != 'call_expression' or call.parent.type != 'await_expression':
                continue
            member, args = _member(call), _args(call)
            if member is None or len(args) != 1 or any(n.type != 'identifier' for n in (member[0], args[0])):
                continue
            receiver, client = fixture.key(member[0]), fixture.key(args[0])
            if receiver not in bound or client not in bound:
                continue
            create, factory = (fixture.initializer(bound[k]) for k in (client, receiver))
            if create is None or create.type != 'new_expression' or factory is None or factory.type != 'call_expression':
                continue
            owner = fixture.imported(_field(create, 'constructor'))
            factory_owner = fixture.imported(_field(factory, 'function'))
            config = [_fields(supplied[fixture.key(a)]) for a in _args(factory) if fixture.key(a) in supplied]
            if owner is None or factory_owner is None or not config:
                continue
            for wait, storage, address, record in fixture.stored_inputs(body):
                if not declaration.end_byte < wait.start_byte < call.start_byte or not any(
                    fixture.fingerprint(v) == fixture.fingerprint(storage) for option in config for v in option.values()
                ):
                    continue
                keyed = [(field, v) for field, v in record.items() if v.type in {'identifier', 'shorthand_property_identifier'}
                         and fixture.key(v) in bound and fixture.key(bound[fixture.key(v)]) in supplied]
                for field, key in keyed:
                    fixture_key = fixture.key(key)
                    hashed = _storage_hash(fixture, address, record, bound[fixture_key], bound)
                    if hashed is None:
                        continue
                    hasher, hash_call = hashed
                    for write in _ordinary_nodes(body):
                        if write.type != 'call_expression' or not declaration.end_byte < write.start_byte < wait.start_byte:
                            continue
                        method, inputs = _member(write), _args(write)
                        if (method is None or method[0].type != 'identifier' or fixture.key(method[0]) != client
                                or len(inputs) < 2 or inputs[0].type != 'identifier' or fixture.key(inputs[0]) != fixture_key):
                            continue
                        live = {value for n in (inputs[1], *(v for a in inputs[2:] for v in _fields(a).values()))
                                if (value := fixture.fingerprint(n)) is not None}
                        for observer, read, expected in fixture.object_checks(body):
                            if (observer.start_byte <= call.end_byte or not _has_binding(fixture, read, client)
                                    or not _has_binding(fixture, read, fixture_key)):
                                continue
                            for obj in (v for v in record.values() if v.type == 'object'):
                                state = _fields(obj)
                                shared = {k for k in expected.keys() & state.keys()
                                          if (f := fixture.fingerprint(expected[k])) is not None and f == fixture.fingerprint(state[k])}
                                winners = {k for k in expected.keys() & state.keys()
                                           if fixture.fingerprint(expected[k]) in live and fixture.fingerprint(state[k]) not in live}
                                if shared and winners:
                                    yield {'constructor': owner, 'factory': factory_owner, 'key_field': field,
                                           'hasher': hasher, 'hash_call': hash_call,
                                           'factory_call': fixture.receipt(factory), 'update': fixture.receipt(call),
                                           'setup': fixture.receipt(setup), 'storage': fixture.receipt(wait),
                                           'live_write': fixture.receipt(write), 'assertion': fixture.receipt(observer),
                                           'retained_fields': sorted(shared), 'live_fields': sorted(winners)}


def _declared(modules, identity):
    src = modules.program(identity[0])
    declared = next(n for n in src.nodes if (n.start_byte, n.end_byte) == identity[2]
                    and n.type in {'function_declaration', 'variable_declarator', 'class_declaration', 'generator_function_declaration'})
    return src, _field(declared, 'value') if declared.type == 'variable_declarator' else declared


def _jsx_arguments(node):
    for child in _children(node):
        if child.type != 'jsx_attribute':
            continue
        parts = _children(child)
        if len(parts) != 2:
            continue
        key, value = parts
        if value.type == 'jsx_expression' and len(values := _children(value)) == 1:
            yield _text(key), values[0]


def _provider(modules, declaration):
    wrapper, function = _declared(modules, declaration)
    params = _parameters(function)
    if len(params) != 2 or any(p.type != 'identifier' for p in params):
        return None
    positions = {wrapper.key(param): index for index, param in enumerate(params)}
    routes = {}
    for tag in _ordinary_nodes(_field(function, 'body')):
        if tag.type != 'jsx_opening_element':
            continue
        components = {positions[key] for piece in _children(tag.parent) if piece.type == 'jsx_expression'
                      for n in _children(piece) if n.type == 'identifier' and (key := wrapper.key(n)) in positions}
        if len(components) != 1:
            continue
        component_slot, = components
        target = wrapper.imported(_field(tag, 'name'))
        if target is None:
            continue
        provider, implementation = _declared(modules, target)
        parameters = _parameters(implementation)
        if len(parameters) != 1 or parameters[0].type != 'object_pattern':
            continue
        for prop, argument in _jsx_arguments(tag):
            client_slot = positions.get(wrapper.key(argument)) if argument.type == 'identifier' else None
            if client_slot is None or client_slot == component_slot:
                continue
            entry = next((p for p in _children(parameters[0]) if p.type == 'shorthand_property_identifier_pattern'
                          and _text(p) == prop), None)
            if entry is None:
                continue
            for value in _ordinary_nodes(_field(implementation, 'body')):
                if value.type != 'jsx_opening_element':
                    continue
                name = _field(value, 'name')
                if name.type != 'member_expression' or _text(_field(name, 'property')) != 'Provider':
                    continue
                receiver = _field(name, 'object')
                if receiver.type != 'identifier' or provider.key(receiver)[:-1] != provider.bindings.file:
                    continue
                if any(field == 'value' and item.type == 'identifier' and provider.key(item) == provider.key(entry)
                       for field, item in _jsx_arguments(value)):
                    context = (target[0], provider.key(receiver))
                    key = client_slot, component_slot, context
                    routes[key] = [wrapper.receipt(tag), provider.receipt(value)]
    if len(routes) != 1:
        return None
    ((client, component, context), receipts), = routes.items()
    return client, component, context, receipts


def _mount_parts(arguments, provider):
    client, component, _, _ = provider
    if len(arguments) == 2 and arguments[client].type == 'identifier' and arguments[component].type == 'jsx_self_closing_element':
        return arguments[client], _field(arguments[component], 'name')
    return None


def _reads_context(modules, declaration, context, seen=frozenset()):
    if declaration in seen:
        return None
    program, function = _declared(modules, declaration)
    body = _field(function, 'body')
    if body is None:
        return None
    for call in _ordinary_nodes(body):
        if call.type != 'call_expression':
            continue
        member, args = _member(call), _args(call)
        if (member is not None and member[1] == 'useContext' and len(args) == 1 and args[0].type == 'identifier'
                and (declaration[0], program.key(args[0])) == context):
            namespace = _globally_imported(program, member[0])
            if namespace is not None and namespace[0] == 'react':
                return [program.receipt(call)]
        target = program.imported(_field(call, 'function'))
        if target is not None and (path := _reads_context(modules, target, context, seen | {declaration})):
            return [program.receipt(call), *path]
    return None


def _observed_results(fixture, whole, component, hook_binding, mount):
    arrays = []
    for call in _ordinary_nodes(component):
        if call.type != 'call_expression':
            continue
        member, args = _member(call), _args(call)
        if (member is not None and member[1] == 'push' and member[0].type == 'identifier'
                and len(args) == 1 and args[0].type == 'identifier' and fixture.key(args[0]) == hook_binding):
            initializer = fixture.initializer(member[0])
            if initializer is not None and initializer.type == 'array':
                arrays.append((fixture.key(member[0]), call))
    for check, source, expected in fixture.object_checks(whole):
        if check.start_byte <= mount.end_byte or source.type != 'subscript_expression':
            continue
        receiver = _field(source, 'object')
        for key, use in arrays:
            if receiver.type == 'identifier' and fixture.key(receiver) == key:
                yield check, expected, use


def _uncalled_callback(fixture, body, config, mount):
    options = {fixture.key(value) for value in config.values() if value.type == 'identifier'}
    for check, statement in fixture.assertions():
        if not mount.end_byte < statement.start_byte < body.end_byte:
            continue
        member = _member(check)
        if member is None or member[1] != 'toHaveBeenCalled':
            continue
        negative = member[0]
        if negative.type != 'member_expression' or _text(_field(negative, 'property')) != 'not':
            continue
        call = _field(negative, 'object')
        if call.type != 'call_expression':
            continue
        args = _args(call)
        if len(args) == 1 and args[0].type == 'identifier' and fixture.key(args[0]) in options:
            return fixture.receipt(check)
    return None


def _observer_sites(fixture, body):
    modules = fixture.modules
    for mount in _ordinary_nodes(body):
        if mount.type != 'call_expression':
            continue
        args = _args(mount)
        if len(args) != 2 or not any(arg.type == 'jsx_self_closing_element' for arg in args):
            continue
        mount_owner = fixture.imported(_field(mount, 'function'))
        if mount_owner is None or (provider := _provider(modules, mount_owner)) is None:
            continue
        parts = _mount_parts(args, provider)
        if parts is None:
            continue
        client, component_name = parts
        create = fixture.initializer(client)
        component = fixture.function(component_name)
        if create is None or create.type != 'new_expression' or component is None:
            continue
        owner = fixture.imported(_field(create, 'constructor'))
        component_body = _field(component, 'body')
        for var in fixture.assignments(component_body):
            result, hook = _field(var, 'name'), _field(var, 'value')
            if result.type != 'identifier' or hook is None or hook.type != 'call_expression':
                continue
            operation = fixture.imported(_field(hook, 'function'))
            hook_args = _args(hook)
            if owner is None or operation is None or len(hook_args) != 1 or not (config := _fields(hook_args[0])):
                continue
            no_call = _uncalled_callback(fixture, body, config, mount)
            if no_call is None or any(v.type == 'false' for v in config.values()):
                continue
            client_slot, component_slot, context, provider_receipts = provider
            route = _reads_context(modules, operation, context)
            if route is None:
                continue
            for wait, storage, address, serialized in fixture.stored_inputs(body):
                if wait.end_byte >= mount.start_byte or storage.type != 'identifier':
                    continue
                match = {key: value for key, value in config.items() if value.type == 'identifier'
                         and key in serialized and fixture.fingerprint(value) == fixture.fingerprint(serialized[key])}
                if not match:
                    continue
                factories = [node for value in config.values() for node in _ordinary_nodes(value)
                             if node.type == 'call_expression' and any(
                                 fixture.fingerprint(v) == fixture.fingerprint(storage)
                                 for n in _args(node) for v in _fields(n).values())]
                for factory in factories:
                    factory_owner = fixture.imported(_field(factory, 'function'))
                    if factory_owner is None:
                        continue
                    for observation, values, capture in _observed_results(fixture, body, component_body, fixture.key(result), mount):
                        for field, key in match.items():
                            hashed = _storage_hash(fixture, address, serialized, key, {})
                            if hashed is None:
                                continue
                            hasher, hash_call = hashed
                            yield {'constructor': owner, 'factory': factory_owner, 'key_field': field,
                                   'hasher': hasher, 'hash_call': hash_call,
                                   'factory_call': fixture.receipt(factory), 'storage': fixture.receipt(wait),
                                   'mount': fixture.receipt(mount), 'client': fixture.receipt(create),
                                   'key': fixture.receipt(key), 'observer': fixture.receipt(hook),
                                   'capture': fixture.receipt(capture), 'assertion': fixture.receipt(observation),
                                   'provider': provider_receipts, 'context_reads': route, 'no_call': no_call,
                                   'provider_slots': {'client': client_slot, 'component': component_slot},
                                   'fields': sorted(values)}


def link(programs, pairs, sources, submitted):
    modules = Modules(sources, submitted)
    profiles = {}
    for i in sorted({p[side] for p in pairs for side in ('a', 'b')}):
        material = programs[i]
        if PurePosixPath(material['path']).suffix not in {'.ts', '.tsx'} or 'JSON.stringify' not in material['text']:
            continue
        fixture = Fixture(material, modules)
        function = _body(fixture)
        if function is not None and not fixture.root.has_error:
            body = _field(function, 'body')
            profiles[i] = list(_merge_sites(fixture, body)), list(_observer_sites(fixture, body))
    result = defaultdict(list)
    for i, pair in enumerate(pairs):
        for a, b in ((pair['a'], pair['b']), (pair['b'], pair['a'])):
            for bulk in profiles.get(a, ((), ()))[0]:
                for observer in profiles.get(b, ((), ()))[1]:
                    fields = set(observer['fields'])
                    if (all(bulk[k] == observer[k] for k in ('constructor', 'factory', 'key_field', 'hasher'))
                            and fields.intersection(bulk['live_fields']) and fields.intersection(bulk['retained_fields'])):
                        result[i].append({'bulk_index': a, 'observer_index': b, 'bulk': bulk, 'observer': observer})
    return dict(result)


def ranking_relations(programs, projection, links):
    def roots(index, evidence):
        expected = evidence['factory_call']['original']
        result = {}
        for rows in projection['programs'][index].values():
            for row in rows:
                for span in row['receipt']['operation_ranges']:
                    loc = original_coordinates(programs[index]['ranges'], span)
                    if loc['status'] == 'one_original_interval' and tuple(loc['source_ranges'][0]) == expected:
                        roots_at_call = {target: row['receipt'] for target in row['targets']}
                        result.update(roots_at_call)
        return result

    result = defaultdict(list)
    for index, rows in links.items():
        emitted = set()
        for row in rows:
            bulk, observed = row['bulk'], row['observer']
            left, right = roots(row['bulk_index'], bulk), roots(row['observer_index'], observed)
            if not left or not right:
                continue
            atom = ('keyed_state_observer_handoff', bulk['constructor'], bulk['factory'], bulk['key_field'],
                    bulk['hasher'],
                    tuple(bulk['live_fields']), tuple(sorted(set(bulk['retained_fields']) & set(observed['fields']))))
            for target in sorted(left, key=repr):
                if (target, atom) not in emitted:
                    emitted.add((target, atom))
                    result[index].append({'target': target, 'port': 'observed_output', 'atom': atom,
                                          'receipt': {**row, 'bulk_roots': list(left.values()),
                                                      'observer_roots': list(right.values())}})
    return dict(result)
