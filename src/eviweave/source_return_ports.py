"""Typed source candidates for observing a bound call's returned object.

Two receiver-method layers are a retrieval boundary, not an execution or
purity claim. Value graphs use declared receiver contexts and preserve result
slots, incoming edges and explicit argument-insensitive may semantics. SDK
registrations are optional caller-supplied source identities, never B bodies.
"""

from collections import defaultdict
import hashlib
import json

from .source_declaration_links import _Index
from .source_parameter_relations import _go_type_base as base, _nodes, _span
from .regions import _decode_literal
from .validation_programs import _merge_ranges
from .go_call_sites import describe_call

SCALARS = frozenset(
    'bool string byte rune int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr float32 float64 complex64 complex128 error any'.split()
)


class _ReturnIndex(_Index):
    def __init__(self, sources, submitted):
        self.call_sites = {}
        self.sdk, self.returned_cache, self.return_graphs = {}, {}, {}
        self.derived_sources, self.registry_cache, self.sdk_package_names = {}, {}, {}
        self.sdk_context = None
        super().__init__(dict(sources), submitted)
        self.production_by_package = defaultdict(list)
        for source in self.production:
            self.production_by_package[source.package].append(source)

    def call(self, source, node, seen=frozenset()):
        target = super().call(source, node, seen)
        if target is not None and target[0]['node'].child_by_field_name('type_parameters') is not None:
            declaration = self.receipt(target[0])
            paths = [path for path, packages in self.module_packages.items()
                     if any(package == target[0]['file'].package for package, module in packages)]
            nominal = (paths[0] if len(paths) == 1 else target[0]['file'].package[1]) + '.' + declaration['name']
            site = describe_call(source, node, declaration, nominal)
            if site is not None:
                self.call_sites[source.sid, node.start_byte, node.end_byte] = site
        return target

    def type_name(self, source, node):
        node = base(node)
        if node.type == 'qualified_type':
            package = node.child_by_field_name('package')
            name = node.child_by_field_name('name')
            alias, name = source.text(package), source.text(name)
            if not source.unbound_function_name(package):
                return None
            imported = self.imported(source, alias)
            if imported is not None:
                return imported[0], name, [imported[1]]
            paths = source.imports.get(alias, []) + [
                p
                for p in source.unnamed_imports
                if self.sdk_package_names.get((self.sdk_context, source.sid, p)) == alias
            ]
            for path in paths:
                if (self.sdk_context, source.sid, path, name) in self.sdk:
                    return self.sdk[self.sdk_context, source.sid, path, name]
            return None
        return super().type_name(source, node)

    def shape(self, source, node, seen=frozenset()):
        node = base(node)
        if node.type in {'slice_type', 'array_type'}:
            return {'kind': 'container', 'child': self.shape(source, node.child_by_field_name('element'), seen)}
        if (
            source.text(node) in SCALARS
            and source.key(node)[:-1] == source.bindings.file
            and self.declaration(source.package, '', source.text(node)) is None
        ):
            return {'kind': 'scalar', 'type': source.text(node), 'receipt': source.receipt(node)}
        named = self.type_name(source, node)
        if named is None:
            return {
                'kind': 'unknown',
                'type': source.text(node),
                'receipt': source.receipt(node),
                'reason': 'type_declaration_not_exactly_resolved',
            }
        d = self.declaration(named[0], '', named[1])
        if d is None:
            return {
                'kind': 'unknown',
                'type': source.text(node),
                'receipt': source.receipt(node),
                'reason': 'bound_package_type_source_absent',
            }
        if d['id'] in seen:
            return {'kind': 'cycle', 'declaration': d}
        t = d['spec'].child_by_field_name('type')
        if t.type in {'struct_type', 'interface_type', 'function_type'}:
            return {'kind': t.type, 'declaration': d, 'trace': named[2]}
        child = self.shape(d['file'], t, seen | {d['id']})
        return {'kind': 'named', 'declaration': d, 'child': child, 'trace': named[2]}


def _return_state(declaration, output):
    context = {
        'abstraction': 'declared_source_types_argument_insensitive_may',
        'package': declaration['file'].package,
        'receiver_owner': declaration['owner'],
    }
    key = (declaration['id'], output, json.dumps(context, sort_keys=True))
    identity = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return key, {
        'id': identity,
        'declaration': _Index.receipt(declaration),
        'output_slot': output,
        'value_context': context,
    }


def _returned_values(index, declaration, output=0, seen=frozenset(), graph=None):
    """Concrete allocations reached from this exact result, not a type scan.

    Follow return expressions, their lexical assignments and element writes,
    direct returned calls, and append values of the same returned container.
    This is may-return source evidence; predicates and runtime aliases remain
    unproved. Calls are followed once per declaration to terminate cycles.
    """
    cache_key, state = _return_state(declaration, output)
    top_level = not seen
    if top_level and cache_key in index.returned_cache:
        return index.returned_cache[cache_key]
    if top_level:
        graph = {
            'id': state['id'],
            'root': state['id'],
            'nodes': {},
            'edges': {},
            'abstraction': 'declared_source_types_argument_insensitive_may',
            'argument_values_substituted': False,
        }
    if state['id'] in graph['nodes']:
        return [], []
    graph['nodes'][state['id']] = state
    seen = seen | {cache_key}
    source = declaration['file']
    found, unknown = [], []

    def value(node, trail, visited=frozenset(), slot=0):
        if node.type == 'nil':
            unknown.append({'reason': 'returned_nil_value', 'at': source.receipt(node)})
            return
        if node.type in {'int_literal', 'interpreted_string_literal', 'raw_string_literal', 'true', 'false'}:
            return
        if node.type in {'unary_expression', 'parenthesized_expression'}:
            value(node.named_children[-1], trail, visited, slot)
        elif node.type == 'composite_literal':
            shape = index.shape(source, node.child_by_field_name('type'))
            found.append((shape, trail + [{'allocation': source.receipt(node)}], declaration))
        elif node.type in {'call_expression', 'type_conversion_expression'}:
            target = index.call(source, node)
            if target is not None:
                child_key, child = _return_state(target[0], slot)
                edge = {
                    'from': state['id'],
                    'to': child['id'],
                    'call': source.receipt(node),
                    'callee': index.receipt(target[0]),
                    'output_slot': slot,
                    'revisit': child['id'] in graph['nodes'],
                    'cycle': child_key in seen,
                    'argument_binding': 'not_substituted_argument_insensitive_may',
                }
                edge_key = (state['id'], source.sid, *_span(node), child['id'])
                graph['edges'][edge_key] = edge
                rows, problems = _returned_values(index, target[0], slot, seen, graph)
                found.extend(
                    (
                        shape,
                        trail + [{'returned_call': source.receipt(node), 'callee': index.receipt(target[0])}] + route,
                        origin,
                    )
                    for shape, route, origin in rows
                )
                unknown.extend(problems)
            elif (
                node.type == 'call_expression'
                and node.child_by_field_name('function').type == 'identifier'
                and source.unbound_function_name(node.child_by_field_name('function'))
                and source.text(node.child_by_field_name('function')) in {'make', 'append'}
            ):
                args = node.child_by_field_name('arguments').named_children
                if source.text(node.child_by_field_name('function')) == 'append':
                    for arg in args[1:]:
                        value(arg, trail, visited)
            else:
                unknown.append({'reason': 'returned_call_target_unknown', 'at': source.receipt(node)})
        elif node.type == 'identifier':
            key = source.key(node)
            if key in visited:
                return
            writes = [(v, out) for end, v, out in source.definitions[key] if end <= node.start_byte and v is not None]
            for v, out in writes:
                value(
                    v,
                    trail
                    + [{'returned_binding': source.receipt(node), 'definition': source.receipt(v), 'output': out}],
                    visited | {key},
                    out,
                )
            # Slice element writes are tied to the actual returned binding.
            for statement in _nodes(declaration['node']):
                if statement.type != 'assignment_statement' or statement.start_byte > node.start_byte:
                    continue
                lhs, rhs = statement.child_by_field_name('left'), statement.child_by_field_name('right')
                for l, r in zip(lhs.named_children, rhs.named_children):
                    if l.type == 'index_expression':
                        operand = l.child_by_field_name('operand')
                        if operand.type == 'identifier' and source.key(operand) == key:
                            value(r, trail + [{'returned_container_write': source.receipt(statement)}], visited | {key})
            if not writes:
                unknown.append({'reason': 'returned_binding_definition_unknown', 'at': source.receipt(node)})
        elif node.type == 'selector_expression':
            owner = index.receiver(source, node.child_by_field_name('operand'))
            if owner is None:
                unknown.append({'reason': 'returned_field_owner_unknown', 'at': source.receipt(node)})
            else:
                unknown.append(
                    {
                        'reason': 'returned_field_concrete_value_outside_model',
                        'at': source.receipt(node),
                        'bound_owner_package': owner[0],
                        'bound_owner_type': owner[1],
                    }
                )
        else:
            unknown.append(
                {'reason': 'return_value_form_outside_model', 'node_type': node.type, 'at': source.receipt(node)}
            )

    for n in _nodes(declaration['node']):
        if n.type != 'return_statement':
            continue
        ancestor = n.parent
        while ancestor is not None and ancestor.type not in {
            'func_literal',
            'function_declaration',
            'method_declaration',
        }:
            ancestor = ancestor.parent
        if ancestor != declaration['node']:
            continue
        expressions = (
            n.named_children[0].named_children
            if n.named_children and n.named_children[0].type == 'expression_list'
            else n.named_children
        )
        if len(expressions) == 1 and expressions[0].type in {'call_expression', 'type_conversion_expression'}:
            value(expressions[0], [{'return': source.receipt(n), 'result_index': output}], slot=output)
        elif output < len(expressions):
            value(expressions[output], [{'return': source.receipt(n), 'result_index': output}])
    if top_level:
        index.return_graphs[graph['id']] = {
            **graph,
            'nodes': list(graph['nodes'].values()),
            'edges': list(graph['edges'].values()),
        }
        unknown = [{**r, 'return_graph': graph['id']} for r in unknown]
        index.returned_cache[cache_key] = (found, unknown)
    return found, unknown


def _syntactic_observer(declaration):
    source, node = declaration['file'], declaration['node']
    receiver = node.child_by_field_name('receiver')
    if receiver is None or not declaration['name'][0].isupper() or not source.result_nodes(node):
        return False, 'not_exported_returning_receiver_method'
    names = receiver.named_children[0].children_by_field_name('name')
    if not names:
        return True, 'unnamed_receiver'
    key = source.key(names[0], declaration=True)
    for n in _nodes(node):
        if n.type not in {'assignment_statement', 'inc_statement', 'dec_statement'}:
            continue
        targets = n.child_by_field_name('left')
        targets = targets.named_children if targets is not None else n.named_children
        for target in targets:
            for identifier in _nodes(target):
                if identifier.type == 'identifier' and source.key(identifier) == key:
                    return False, 'direct_receiver_write'
    return True, 'exported_returning_method_without_direct_receiver_write_syntax'


def _unknown_references(rows):
    """Intern source positions; unknown records never copy source bodies."""
    references, identities, unresolved = [], {}, []
    for row in rows:
        refs, agents = [], set()

        def collect(value):
            if isinstance(value, dict):
                if 'A' in value:
                    agents.add(value['A'])
                if 'sha256' in value and ('source' in value or 'path' in value):
                    receipt = {key: value[key] for key in ('source', 'path', 'sha256', 'range') if key in value}
                    key = json.dumps(receipt, sort_keys=True)
                    if key not in identities:
                        identities[key] = len(references)
                        references.append(receipt)
                    refs.append(identities[key])
                for child in value.values():
                    collect(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    collect(child)

        collect(row)
        unresolved.append(
            {
                'layer': row['layer'],
                'reason': row['reason'],
                'A': sorted(agents),
                'references': list(dict.fromkeys(refs)),
                **{key: row[key] for key in ('return_graph', 'node_type') if key in row},
            }
        )
    return references, unresolved


def _registry_bindings(index, registry, registry_sources):
    """Supported literal registration schema, conditional on installation.

    The final slash separates namespace from declared package name in this
    schema. This is not inferred from a directory or an arbitrary SDK's map
    conventions; the consumer's namespace decoder and installation remain
    unproved metadata. Cache only the exact source-bound registry package.
    """
    if registry['id'] in index.registry_cache:
        return index.registry_cache[registry['id']]
    rows = []
    for f in index.production_by_package[registry['file'].package] if registry_sources is None else registry_sources:
        if f.package != registry['file'].package:
            continue
        for statement in _nodes(f.root):
            if statement.type != 'assignment_statement':
                continue
            left, right = statement.child_by_field_name('left'), statement.child_by_field_name('right')
            if len(left.named_children) != 1 or len(right.named_children) != 1:
                continue
            lhs, rhs = left.named_children[0], right.named_children[0]
            if lhs.type != 'index_expression' or rhs.type != 'composite_literal':
                continue
            root = lhs.child_by_field_name('operand')
            key = lhs.child_by_field_name('index')
            if (
                root.type != 'identifier'
                or f.text(root) != registry['name']
                or f.key(root)[:-1] != f.bindings.file
                or key.type != 'interpreted_string_literal'
            ):
                continue
            if '\\' in f.text(key):
                index.unresolved.append({'reason': 'escaped_registry_key_outside_model', **f.receipt(key)})
                continue
            import_key = f.text(key)[1:-1]
            if '/' not in import_key:
                continue
            import_path, package_name = import_key.rsplit('/', 1)
            for entry in rhs.child_by_field_name('body').named_children:
                if entry.type != 'keyed_element':
                    continue
                key = entry.child_by_field_name('key').named_children[0]
                value = entry.child_by_field_name('value').named_children[0]
                if key.type != 'interpreted_string_literal' or value.type != 'call_expression':
                    continue
                function = value.child_by_field_name('function')
                if function.type != 'selector_expression' or f.text(function.child_by_field_name('field')) != 'ValueOf':
                    continue
                alias = f.text(function.child_by_field_name('operand'))
                paths = f.imports.get(alias, []) + [p for p in f.unnamed_imports if p.rsplit('/', 1)[-1] == alias]
                if paths != ['reflect']:
                    continue
                args = value.child_by_field_name('arguments').named_children
                if len(args) != 1 or args[0].type != 'call_expression':
                    continue
                cast = args[0]
                cast_args = cast.child_by_field_name('arguments').named_children
                target = cast.child_by_field_name('function')
                if len(cast_args) != 1 or cast_args[0].type != 'nil' or target.type != 'parenthesized_expression':
                    continue
                pointer = target.named_children[0]
                if pointer.type != 'unary_expression' or not f.text(pointer).startswith('*'):
                    continue
                named = index.type_name(f, pointer.named_children[0])
                if named is None:
                    continue
                target_decl = index.declaration(named[0], '', named[1])
                if target_decl is None or target_decl['kind'] != 'type':
                    continue
                if '\\' in f.text(key):
                    index.unresolved.append({'reason': 'escaped_registry_key_outside_model', **f.receipt(key)})
                    continue
                binding = {
                    'basis': 'source_registry_literal_pointer_type_registration',
                    'registry_declaration': index.receipt(registry),
                    'registration': f.receipt(value),
                    'registry_assignment': f.receipt(statement),
                    'import_path': import_path,
                    'package_name': package_name,
                    'supported_schema': 'namespace/package -> name -> reflect.ValueOf((*SourceType)(nil))',
                    'namespace_decoder_proven': False,
                    'registry_installation_proven': False,
                    'name': f.text(key)[1:-1],
                    'actual_type': index.receipt(target_decl),
                    'material_body': False,
                    'dynamic_execution_claim': False,
                }
                rows.append((named, binding))
    index.registry_cache[registry['id']] = rows
    return rows


def _embedded_contexts(index, program, source, registry_sources):
    """Parse raw Go payloads and attach exact registry type identity receipts.

    This is an explicit source candidate boundary. A raw payload's inclusion
    and registry reference do not prove that EvalPath loaded that payload.
    Only literal package imports and pointer-type registrations are supported.
    """
    payloads = []
    for node in _nodes(source.root):
        if node.type != 'raw_string_literal' or not any(
            a <= node.start_byte < node.end_byte <= b for a, b in program['ranges']
        ):
            continue
        decoded, mapping, content_range, error = _decode_literal(source.raw, node, '.go')
        if error is not None:
            raise ValueError('A parsed Go raw literal must have an exact literal decoder')
        text = decoded.decode()
        if not text.lstrip().startswith('package '):
            continue
        sid = source.sid + '#raw_go:' + str(node.start_byte) + ':' + str(node.end_byte)
        entry = {
            'path': source.path + '#raw_go_' + str(node.start_byte) + '.go',
            'text': text,
            'sha256': hashlib.sha256(text.encode()).hexdigest(),
        }
        index.sources[sid] = index.derived_sources[sid] = entry
        payload = index.file(sid)
        payloads.append(
            {
                'source': sid,
                'ranges': [[0, len(payload.raw)]],
                'certainty': 'raw_payload_static_candidate_not_proven_loaded',
                'origin': {**source.receipt(node), 'content_range': content_range},
                'candidate_grammar': 'go',
                'parse_status': 'unparsed' if payload.root.has_error else 'parsed',
                'literal_decoding': {'status': 'exact', 'literal_kind': node.type,
                                     'language': 'go', 'mapping': mapping},
                'activation': {'consumer_grammar': 'not_established',
                               'payload_load': 'not_established', 'execution': 'not_established'},
            }
        )
    if not payloads:
        return [], []
    refs = []
    for n in _nodes(source.root):
        if n.type != 'selector_expression' or not any(
            a <= n.start_byte < n.end_byte <= b for a, b in program['ranges']
        ):
            continue
        operand = n.child_by_field_name('operand')
        if operand.type != 'identifier' or not source.unbound_function_name(operand):
            continue
        imported = index.imported(source, source.text(operand))
        if imported is None:
            continue
        d = index.declaration(imported[0], '', source.text(n.child_by_field_name('field')))
        if d is not None and d['kind'] == 'value':
            refs.append((d, n))
    bindings = []
    ambiguous = set()
    for registry, reference in refs:
        for named, registration in _registry_bindings(index, registry, registry_sources):
            binding = {**registration, 'registry_reference': source.receipt(reference)}
            import_path = binding['import_path']
            for payload in payloads:
                if import_path not in index.file(payload['source']).unnamed_imports and import_path not in sum(
                    index.file(payload['source']).imports.values(), []
                ):
                    continue
                sdk_key = program['id'], payload['source'], import_path, binding['name']
                if sdk_key in ambiguous:
                    continue
                if sdk_key in index.sdk and index.sdk[sdk_key][:2] != named[:2]:
                    ambiguous.add(sdk_key)
                    del index.sdk[sdk_key]
                    index.unresolved.append(
                        {
                            'reason': 'ambiguous_sdk_type_registration',
                            'source': payload['source'],
                            'import_path': import_path,
                            'name': binding['name'],
                        }
                    )
                    continue
                index.sdk[sdk_key] = (named[0], named[1], [binding])
                index.sdk_package_names[program['id'], payload['source'], import_path] = binding['package_name']
                bindings.append({'A': program['id'], 'payload_source': payload['source'], **binding})
    return payloads, bindings


def recover_return_ports(programs, sources, submitted_sha, *, sdk_registry_sources=None):
    """Recover source B and typed may edges for already eligible Agent A.

    ``sdk_registry_sources=None`` queries only exact declaration packages of
    qualified values referenced by A. An explicit iterable limits the source
    IDs; an empty iterable disables SDK metadata. Only submitted versions bind.
    The input source table is unchanged. Embedded payloads keep their A ID.
    Returned B use the ordinary donor program schema, with canonical identity
    determined by the consumer entry and complete selected source ranges.
    This function adds no relation atoms, rankings or execution claims.
    """
    submitted = submitted_sha
    index = _ReturnIndex(sources, submitted)
    methods = defaultdict(list)
    for ds in list(index.declarations.values()):
        for d in ds:
            if d['kind'] == 'callable' and d['owner']:
                methods[d['file'].package, d['owner']].append(d)
    seeds, unknown, methods_excluded, donors, connections = [], [], [], {}, []
    sdk_metadata, payload_contexts = [], []
    closure_cache = {}
    material_ids = {}
    observer_verdicts = {}
    registry_sources = None if sdk_registry_sources is None else []
    for sid in () if sdk_registry_sources is None else sdk_registry_sources:
        entry = sources[sid]
        if (
            not entry['path'].endswith('.go')
            or entry['path'].endswith('_test.go')
            or submitted.get(entry['path']) != entry['sha256']
        ):
            index.unresolved.append(
                {
                    'reason': 'sdk_registry_source_not_submitted_production',
                    'source': sid,
                    'path': entry['path'],
                    'sha256': entry['sha256'],
                }
            )
            continue
        registry_sources.append(index.file(sid))

    def fields(shape, declarations, frontier, route, seen=frozenset()):
        kind = shape['kind']
        if kind in {'unknown', 'cycle'}:
            if kind == 'unknown':
                unknown.append({'layer': 'field_type', **shape, 'route': route})
            else:
                unknown.append(
                    {
                        'layer': 'field_type',
                        'reason': 'field_type_cycle',
                        'at': index.receipt(shape['declaration']),
                        'route': route,
                    }
                )
            return
        if kind == 'scalar':
            return
        if kind == 'container':
            fields(shape['child'], declarations, frontier, route, seen)
            return
        d = shape['declaration']
        declarations[d['id']] = d
        incoming = {'origin': route[-1], 'method_results': [r for r in route if 'observer' in r and 'output_slot' in r]}
        if kind == 'struct_type' and d['id'] in frontier:
            proofs = frontier[d['id']][2]
            if incoming not in proofs:
                proofs.append(incoming)
            if d['id'] in seen:
                unknown.append(
                    {'layer': 'field_type', 'reason': 'field_type_cycle', 'at': index.receipt(d), 'route': route}
                )
            return
        if d['id'] in seen:
            return
        seen = seen | {d['id']}
        if kind == 'named':
            fields(shape['child'], declarations, frontier, route, seen)
            return
        if kind != 'struct_type':
            unknown.append(
                {
                    'layer': 'field_type',
                    'reason': 'non_struct_object_contract',
                    'at': index.receipt(d),
                    'node_type': kind,
                    'route': route,
                }
            )
            return
        frontier[d['id']] = (d, route, [incoming])
        for field in d['spec'].child_by_field_name('type').named_children[0].named_children:
            if field.type != 'field_declaration':
                continue
            names = field.children_by_field_name('name')
            if not any(d['file'].text(n)[0].isupper() for n in names):
                continue
            fields(
                index.shape(d['file'], field.child_by_field_name('type')),
                declarations,
                frontier,
                route + [{'field': d['file'].receipt(field), 'owner_type': index.receipt(d)}],
                seen,
            )

    def observer(method):
        identity = method['id']
        if identity not in observer_verdicts:
            observer_verdicts[identity] = _syntactic_observer(method)
        return observer_verdicts[identity]

    def enum_arguments(method, declarations):
        parameters = method['node'].child_by_field_name('parameters')
        for p in parameters.named_children:
            if p.type not in {'parameter_declaration', 'variadic_parameter_declaration'}:
                continue
            t = p.child_by_field_name('type')
            named = index.type_name(method['file'], t)
            if named is None:
                continue
            d = index.declaration(named[0], '', named[1])
            if d is None:
                continue
            declarations[d['id']] = d
            underlying = d['spec'].child_by_field_name('type')
            if d['file'].text(underlying) not in SCALARS:
                continue
            for s in index.production_by_package.get(named[0], ()):
                for candidate in s.declarations:
                    if candidate['node'].type != 'const_declaration':
                        continue
                    specs = [n for n in _nodes(candidate['node']) if n.type == 'const_spec']
                    if any(
                        n.child_by_field_name('type') is not None
                        and index.type_name(s, n.child_by_field_name('type')) is not None
                        and index.type_name(s, n.child_by_field_name('type'))[:2] == named[:2]
                        for n in specs
                    ):
                        declarations[candidate['id']] = candidate

    def material(root, extras):
        # The closure merge depends on the ordered declarations, while each
        # call still contributes its own connection to the resulting donor.
        material_key = root['id'], tuple(extras)
        if material_key in material_ids:
            return donors[material_ids[material_key]]
        selected, spans, depths = {}, defaultdict(list), []
        for d in [root, *extras.values()]:
            if d['id'] not in closure_cache:
                closure_cache[d['id']] = index.donor(d)
            donor = closure_cache[d['id']]
            depths.append(donor['closure']['max_depth'])
            for part in [{'source': donor['source'], 'ranges': donor['ranges']}, *donor['parts']]:
                spans[part['source']].extend(tuple(r) for r in part['ranges'])
            for receipt in donor['closure']['declaration_receipts']:
                rkey = receipt['source'], *receipt['range'], receipt['name']
                selected[rkey] = receipt
        ranges = {sid: _merge_ranges(rows) for sid, rows in sorted(spans.items())}
        parts = [
            {'source': sid, 'path': sources[sid]['path'], 'sha256': sources[sid]['sha256'], 'ranges': rows}
            for sid, rows in ranges.items()
        ]
        identity = hashlib.sha256(
            json.dumps({'entry': index.receipt(root), 'parts': parts}, sort_keys=True).encode()
        ).hexdigest()
        if identity not in donors:
            primary = closure_cache[root['id']]
            donors[identity] = {
                **primary,
                'id': identity,
                'kind': 'production_return_observer',
                'entry': index.receipt(root),
                'ranges': ranges[primary['source']],
                'text': '\n'.join(
                    index.file(primary['source']).raw[a:b].decode() for a, b in ranges[primary['source']]
                ),
                'parts': [{'source': sid, 'ranges': rows} for sid, rows in ranges.items() if sid != primary['source']],
                'support_sources': [primary['source'], *sorted(sid for sid in ranges if sid != primary['source'])],
                'basis': 'bound_return_object_consumer_and_source_declaration_closure',
                'closure': {
                    'max_depth': max(depths),
                    'source_files': len(ranges),
                    'selected_bytes': sum(b - a for rows in ranges.values() for a, b in rows),
                    'declaration_receipts': [],
                    'declarations': 0,
                    'method_layers': 2,
                },
            }
        result = donors[identity]
        result['closure']['max_depth'] = max(result['closure']['max_depth'], max(depths))
        known = {(r['source'], *r['range'], r['name']) for r in result['closure']['declaration_receipts']}
        result['closure']['declaration_receipts'].extend(r for key, r in selected.items() if key not in known)
        result['closure']['declarations'] = len(result['closure']['declaration_receipts'])
        material_ids[material_key] = identity
        return result

    for p in programs:
        index.sdk_context = p['id']
        if not p['path'].endswith('.go'):
            unknown.append({'layer': 'A_source', 'A': p['id'], 'reason': 'language_outside_go_model'})
            continue
        contexts = []
        for section in [{'source': p['source'], 'ranges': p['ranges']}, *p['parts']]:
            if not index.sources[section['source']]['path'].endswith('.go'):
                unknown.append(
                    {
                        'layer': 'A_source',
                        'A': p['id'],
                        'reason': 'attachment_language_outside_go',
                        'source': section['source'],
                        'sha256': index.sources[section['source']]['sha256'],
                    }
                )
                continue
            f = index.file(section['source'])
            if f.root.has_error:
                unknown.append(
                    {
                        'layer': 'A_source',
                        'A': p['id'],
                        'reason': 'exact_source_parse_error',
                        'source': f.sid,
                        'path': f.path,
                        'sha256': f.sha,
                    }
                )
                continue
            payloads, bindings = _embedded_contexts(index, {**p, 'ranges': section['ranges']}, f, registry_sources)
            sdk_metadata.extend(bindings)
            unknown.extend(
                {
                    'layer': 'sdk_identity',
                    'A': p['id'],
                    'reason': 'registry_namespace_decoder_and_installation_unproven',
                    'registration': binding['registration'],
                    'registry_reference': binding['registry_reference'],
                }
                for binding in bindings
            )
            payload_contexts.extend({'A': p['id'], **row} for row in payloads)
            contexts.extend([{'source': section['source'], 'ranges': section['ranges']}, *payloads])
        for context in contexts:
            f = index.file(context['source'])
            if f.root.has_error:
                unknown.append(
                    {
                        'layer': 'embedded_source',
                        'A': p['id'],
                        'reason': 'exact_embedded_source_parse_error',
                        'source': f.sid,
                        'sha256': f.sha,
                    }
                )
                continue
            for call in _nodes(f.root):
                if call.type not in {'call_expression', 'type_conversion_expression'} or not any(
                    a <= call.start_byte < call.end_byte <= b for a, b in context['ranges']
                ):
                    continue
                target = index.call(f, call)
                if target is None:
                    unknown.append(
                        {
                            'layer': 'A_call_binding',
                            'A': p['id'],
                            'reason': 'call_target_not_exactly_bound',
                            'at': f.receipt(call),
                        }
                    )
                    continue
                callee, trace = target
                for output, t in enumerate(callee['file'].result_nodes(callee['node'])):
                    shape = index.shape(callee['file'], t)
                    seed = {
                        'A': p['id'],
                        'A_call': f.receipt(call),
                        'callee': index.receipt(callee),
                        'output': output,
                        'type': callee['file'].text(t),
                        'import_binding': trace,
                        'return_graph': (None if shape['kind'] == 'scalar' else
                                         _return_state(callee, output)[1]['id']),
                        'value_context': 'declared_source_types_argument_insensitive_may',
                        'source_context_certainty': context.get('certainty', 'exact_A_source_bound_call'),
                    }
                    seeds.append(seed)
                    if shape['kind'] == 'scalar':
                        continue
                    extras, frontier = {}, {}
                    fields(shape, extras, frontier, [seed])
                    values, problems = _returned_values(index, callee, output)
                    unknown.extend({'layer': 'return_value', 'A': p['id'], **r} for r in problems)
                    for concrete, route, origin in values:
                        fields(concrete, extras, frontier, [seed, *route])
                    # B is a named observer method. One method layer on all public
                    # returned fields, then one method layer on each method result.
                    for owner, route, owner_origins in list(frontier.values()):
                        for m in methods[owner['file'].package, owner['name']]:
                            accepted, why = observer(m)
                            if not accepted:
                                methods_excluded.append(
                                    {
                                        'A': p['id'],
                                        'owner': index.receipt(owner),
                                        'method': index.receipt(m),
                                        'reason': why,
                                    }
                                )
                                continue
                            unknown.append(
                                {
                                    'layer': 'observer_effect',
                                    'A': p['id'],
                                    'reason': 'transitive_calls_and_global_effects_not_proven',
                                    'observer': index.receipt(m),
                                    'direct_receiver_write': False,
                                }
                            )
                            additions, next_frontier, result_graphs = dict(extras), {}, []
                            enum_arguments(m, additions)
                            for result_slot, mt in enumerate(m['file'].result_nodes(m['node'])):
                                fields(
                                    index.shape(m['file'], mt),
                                    additions,
                                    next_frontier,
                                    route + [{'observer': index.receipt(m), 'output_slot': result_slot}],
                                )
                                concrete_results, issues = _returned_values(index, m, result_slot)
                                result_graphs.append(_return_state(m, result_slot)[1]['id'])
                                unknown.extend(
                                    {'layer': 'observer_result', 'A': p['id'], 'observer': index.receipt(m), **r}
                                    for r in issues
                                )
                                for concrete, value_route, origin in concrete_results:
                                    fields(
                                        concrete,
                                        additions,
                                        next_frontier,
                                        route
                                        + [{'observer': index.receipt(m), 'output_slot': result_slot}, *value_route],
                                    )
                            second_methods = []
                            for second_owner, second_route, second_origins in next_frontier.values():
                                for child in methods[second_owner['file'].package, second_owner['name']]:
                                    child_accepted, child_filter = observer(child)
                                    if child_accepted:
                                        additions[child['id']] = child
                                    second_methods.append(
                                        {
                                            **index.receipt(child),
                                            'method_layer': 2,
                                            'observer_candidate': child_accepted,
                                            'observer_filter': child_filter,
                                            'receiver_type': index.receipt(second_owner),
                                            'receiver_origins': second_origins,
                                            'effect_status': 'transitive_and_global_effects_unknown',
                                        }
                                    )
                            b = material(m, additions)
                            connections.append(
                                {
                                    'A': p['id'],
                                    'B': b['id'],
                                    'seed': seed,
                                    'observer': index.receipt(m),
                                    'object_route': route,
                                    'kind': 'returned_object_consumer_declaration',
                                    'producer': {
                                        'call': seed['A_call'],
                                        'declaration': seed['callee'],
                                        'output_slot': output,
                                        'state_graph': seed['return_graph'],
                                        'value_context': seed['value_context'],
                                    },
                                    'consumer': {
                                        'declaration': index.receipt(m),
                                        'receiver_type': index.receipt(owner),
                                        'receiver_origins': owner_origins,
                                        'method_layer': 1,
                                    },
                                    'dynamic_identity_proven': False,
                                    'returned_type_origins': [
                                        {'type': index.receipt(t), 'incoming': incoming}
                                        for t, _, incoming in frontier.values()
                                    ],
                                    'consumer_result_graphs': result_graphs,
                                    'second_layer_methods': second_methods,
                                    'certainty': 'source_bound_return_object_candidate_not_execution_or_composability',
                                    'stop': 'no_third_method_layer; public_field_type_cycles_stopped',
                                    'observer_filter': why,
                                    'effect_status': 'unknown_transitive_calls_and_global_effects; direct_receiver_write_syntax_absent',
                                }
                            )
                    # A returned map literal is a concrete callable-valued material
                    # even when its SDK alias declaration is unavailable. Retain
                    # the exact producer, never invent a template invocation.
                    for concrete, route, origin in values:
                        if concrete['kind'] == 'unknown' and concrete['receipt']['source'] == origin['file'].sid:
                            node = next(
                                (
                                    n
                                    for n in _nodes(origin['node'])
                                    if n.type == 'composite_literal'
                                    and _span(n.child_by_field_name('type')) == tuple(concrete['receipt']['range'])
                                ),
                                None,
                            )
                            if node is not None and any(n.type == 'func_literal' for n in _nodes(node)):
                                b = material(origin, extras)
                                connections.append(
                                    {
                                        'A': p['id'],
                                        'B': b['id'],
                                        'seed': seed,
                                        'returned_map_allocation': origin['file'].receipt(node),
                                        'return_route': route,
                                        'kind': 'returned_callable_value_declaration',
                                        'producer': {
                                            'call': seed['A_call'],
                                            'declaration': seed['callee'],
                                            'output_slot': output,
                                            'state_graph': seed['return_graph'],
                                            'value_context': seed['value_context'],
                                        },
                                        'consumer': {'declaration': index.receipt(origin), 'method_layer': 0},
                                        'dynamic_identity_proven': False,
                                        'certainty': 'concrete_returned_callable_map_source_not_sdk_consumer_invocation',
                                        'stop': 'map_value_body_and_named_dependencies',
                                    }
                                )
    references, unresolved = _unknown_references(
        [*unknown, *({'layer': 'source_index', **r} for r in index.unresolved)]
    )
    for donor in donors.values():
        donor['closure']['declaration_receipts'].sort(key=lambda r: (r['source'], r['range'], r['name']))
    return {
        'programs': list(donors.values()),
        'connections': connections,
        'state_graphs': list(index.return_graphs.values()),
        'seeds': seeds,
        'call_sites': list(index.call_sites.values()),
        'sdk_bindings': sdk_metadata,
        'embedded_sources': payload_contexts,
        'derived_sources': index.derived_sources,
        'references': references,
        'unresolved': unresolved,
        'excluded_methods': methods_excluded,
    }
