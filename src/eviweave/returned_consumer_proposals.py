"""Source-backed receiver observation proposals over shared material facts.

Returned declaration links admit concrete A+B materials. Only a method's
indexed receiver/input/return structure changes an existing host frame.
Source identity and candidate counts are receipts, never behavior atoms.
"""
from collections import defaultdict

from .material_behavior import MaterialBehaviorBridge, original_coordinates
from .pre_slice import covered
from .source_parameter_relations import _go_type_base, _nodes
from .source_return_shapes import SourceReturnShapes
from .returned_value_projection import ReturnedValueProjection


def _identity(declaration):
    return (declaration['source'], declaration['sha256'], tuple(declaration['range']),
            tuple(declaration['package']), declaration['owner'], declaration['name'])


def _material_ref(program):
    return {key: program[key] for key in
            ('id', 'source', 'path', 'sha256', 'name', 'kind', 'ranges', 'body_range', 'parts')}


def consumer_recovery_inputs(material_refs, connections, seeds):
    """Source receipts consumed by the observed alternative and historical-condition searches."""
    kept, supplements = [], set()
    for row in connections:
        if row['kind'] != 'returned_object_consumer_declaration' or row['consumer']['method_layer'] != 1:
            continue
        kept.append({key: row[key] for key in ('A', 'B', 'kind', 'observer', 'object_route')} | {
            'consumer': {key: row['consumer'][key] for key in ('method_layer', 'receiver_type')},
            'seed': {key: row['seed'][key] for key in
                     ('A_call', 'callee', 'output', 'type', 'source_context_certainty')}})
        supplements.add(row['B'])
    return {'material_refs': [ref for ref in material_refs if ref['id'] in supplements],
            'recovery': {'connections': kept,
                         'seeds': [{key: seed[key] for key in ('A', 'A_call', 'output', 'callee')}
                                   for seed in seeds if seed['output'] == 0]}}


class ReturnedConsumerProposals:
    def __init__(self, programs, analyses, recovery, sources):
        self.programs, self.analyses, self.recovery = programs, analyses, recovery
        self.bridge = MaterialBehaviorBridge(sources, derived_inputs=recovery)
        self.templates, self.proposals, self.unresolved = [], [], []
        self._methods, self._views = {}, {}
        self.source_shapes = SourceReturnShapes(self.bridge)
        self._consumer_views, self._consumer_owned = {}, {}
        self._carrier_paths, self._embedded_bindings = {}, {}
        self._indices = {p['id']: index for index, p in enumerate(programs)}
        self._seeds = defaultdict(list)
        self._returned_calls = defaultdict(list)
        for index, seed in enumerate(recovery['seeds']):
            self._seeds[seed['A'], seed['A_call']['source'], tuple(seed['A_call']['range'])].append((index, seed))
            self._returned_calls[seed['A'], _identity(seed['callee']), seed['output']].append(seed)
        self.value_projection = ReturnedValueProjection(self.source_shapes, recovery, self._owned_source)
        self._provider_uses = {}
        for connection_ref, connection in enumerate(recovery['connections']):
            if connection['kind'] != 'returned_object_consumer_declaration':
                continue
            entry = connection['consumer']['declaration']
            b = programs[self._indices[connection['B']]]
            if not self._owned_method(b, entry):
                self.unresolved.append({'connection_ref': connection_ref,
                                        'reason': 'receiver_method_not_supplied_by_B'})
                continue
            paths = [((), (), slot) for slot in self._slots(entry)
                     if self._method(entry, slot) is not None and self._owned_template(b, self._method(entry, slot))]
            for second in connection['second_layer_methods']:
                if not second['observer_candidate']:
                    continue
                if not self._owned_method(b, second):
                    self.unresolved.append({'connection_ref': connection_ref,
                                            'second_method': second,
                                            'reason': 'receiver_method_not_supplied_by_B'})
                    continue
                slots = {step['output_slot'] for origin in second['receiver_origins']
                         for step in origin['method_results'] if _identity(step['observer']) == _identity(entry)}
                for slot in sorted(slots):
                    if self._method(entry, slot) is None or not self._owned_template(b, self._method(entry, slot)):
                        continue
                    paths.extend(((slot,), (second,), final) for final in self._slots(second)
                                 if self._method(second, final) is not None and
                                 self._owned_template(b, self._method(second, final)))
            access = []
            for step in connection['object_route']:
                if 'returned_container_write' in step:
                    access.append(('container_element_may',))
                if 'field' in step:
                    receipt = step['field']
                    graph = self.bridge.source_graph(receipt['source'])
                    a, b = receipt['range']
                    field = graph.root.descendant_for_byte_range(a, b - 1)
                    names = [graph.text(n) for n in field.children_by_field_name('name')
                             if graph.text(n)[0].isupper()]
                    if len(names) != 1:
                        access = None
                        break
                    access.append(('field', names[0]))
            if access is None:
                self.unresolved.append({'connection_ref': connection_ref,
                                        'reason': 'returned_receiver_field_access_not_unique'})
                continue
            if not paths:
                self.unresolved.append({'connection_ref': connection_ref,
                                        'reason': 'receiver_return_dependency_not_proven_by_indexed_port_reads'})
            for slots, subsequent, terminal in paths:
                templates = [self._method(method, slot) for method, slot in
                             zip([entry, *subsequent], [*slots, terminal], strict=True)]
                self.proposals.append({'A': connection['A'], 'B': connection['B'],
                    'connection_ref': connection_ref, 'template_refs': templates,
                    'access_path': tuple(access),
                    'interpretation': 'source_receiver_observation_proposal_not_execution_or_value_difference'})

    @staticmethod
    def _supplied(program, declaration):
        return any(piece['source'] == declaration['source'] and covered(*declaration['range'], piece['ranges'])
                   for piece in [{'source': program['source'], 'ranges': program['ranges']}, *program['parts']])

    def _owned_source(self, program, source):
        key = program['id'], source
        if key not in self._consumer_owned:
            if program['id'] not in self._consumer_views:
                self._consumer_views[program['id']] = {'program': program['id'], 'pieces': [],
                    'interpretation': 'queried_source_pieces_only_not_complete_program_projection'}
            index = self._indices[program['id']] if program['id'] in self._indices else None
            selected = ([p for p in self._views[index]['pieces'] if p['source'] == source]
                        if index in self._views else self.bridge.project_source_pieces(program, source))
            self._consumer_views[program['id']]['pieces'].extend(selected)
            pieces = [piece['owned'] for piece in selected]
            self._consumer_owned[key] = {
                kind: {ref for piece in pieces for ref in piece[kind]}
                for kind in ('scope_refs', 'statement_refs', 'operation_refs', 'definition_refs')}
            self._consumer_owned[key]['port_refs'] = {
                (ref['operation'], ref['role']) for piece in pieces for ref in piece['port_refs']}
        return self._consumer_owned[key]

    def _owned_method(self, program, declaration):
        if not self._supplied(program, declaration):
            return False
        _, scope = self._scope(declaration)
        return scope['id'] in self._owned_source(program, declaration['source'])['scope_refs']

    def _owned_template(self, program, template_ref):
        template = self.templates[template_ref]
        owned = self._owned_source(program, template['declaration']['source'])
        return (template['receiver_parameter'] in owned['definition_refs'] and
                set(template['dependency_statement_refs']) <= owned['statement_refs'] and
                set(template['dependency_definition_refs']) <= owned['definition_refs'] and
                all(set(path['statement_refs']) <= owned['statement_refs'] and all(
                    read['operation'] in owned['operation_refs'] and
                    (read['operation'], read['port_role']) in owned['port_refs']
                    for read in path['receiver_reads']) for path in template['return_paths']))

    def _facts(self, source):
        return self.source_shapes._facts(source)

    def _scope(self, declaration):
        return self.source_shapes._scope(declaration)

    def _slots(self, declaration):
        return self.source_shapes._slots(declaration)

    def _method(self, declaration, slot):
        key = _identity(declaration), slot
        if key not in self._methods:
            template = self.source_shapes.receiver(declaration, slot)
            self._methods[key] = None
            if template is not None:
                self._methods[key] = len(self.templates)
                self.templates.append(template)
        return self._methods[key]

    def _provider_use(self, a, b, proposal, producer):
        """Enrich this same source-return frame through existing A F ports."""
        key = a, b, tuple(proposal['template_refs']), tuple(producer['call']['range'])
        if key in self._provider_uses:
            return self._provider_uses[key]
        self._provider_uses[key] = None
        # A finite first receiver-method layer; other existing observations
        # keep their original shape rather than inventing a host-flow path.
        if (len(proposal['template_refs']) != 1 or proposal['access_path']
                or producer['output_slot'] != 0 or producer['call']['source'] != self.programs[a]['source']):
            return None
        template = self.templates[proposal['template_refs'][0]]
        A, B = self.programs[a], self.programs[b]
        source = A['source']
        shared, _, _, at = self._facts(source)
        root = at[tuple(producer['call']['range'])]
        self._view(a)
        owned = self._owned_source(A, source)
        operations = {o['id']: o for o in shared['behavior']['operations']}
        bindings = []
        for seed in self._returned_calls[A['id'], _identity(template['declaration']), template['output_slot']]:
            if seed['A_call']['source'] != source:
                continue
            operation = at.get(tuple(seed['A_call']['range']))
            if operation is None or operation['id'] not in owned['operation_refs'] or operation['receiver'] is None:
                continue
            receiver = operation['receiver']
            same_definition = (len(root['result']['definitions']) == 1
                               and receiver['definition_versions'] == root['result']['definitions'])
            same_direct_result = receiver['binding'] is None and root['id'] in receiver['producer_operations']
            if not (same_definition or same_direct_result):
                continue
            inputs = self.value_projection.consumer_inputs(A, seed['A_call'], template['output_slot'], owned)
            if inputs['consumers']:
                bindings.append({'source_call': seed['A_call'], 'root_operation': root['id'],
                                 'receiver_operation': operation['id'], 'input_bindings': inputs})
        if not bindings:
            return None
        provider = self.value_projection.project(B, template['declaration'], template['output_slot'])
        if provider is None:
            return None
        value = self.value_projection.projections[provider]
        if all(set(refs) <= self._owned_source(A, sid)[kind]
               for sid, kinds in value['references'].items() for kind, refs in kinds.items()):
            return None
        consumers = tuple(sorted({(operations[port['operation']]['kind'], operations[port['operation']]['name'],
                                   port['input_slot'])
                                  for binding in bindings for port in binding['input_bindings']['consumers']}))
        result = {'shape': ('owned_returned_provider_input', value['shape'], consumers),
                  'projection_ref': provider, 'bindings': bindings,
                  'certainty': 'source_owned_provider_to_existing_A_input_not_execution'}
        self._provider_uses[key] = result
        return result

    def _view(self, a):
        if a not in self._views:
            from .program_search import program_profile
            program = self.programs[a]
            parts = {}
            relevant = {item['origin']['source'] for item in self.recovery['embedded_sources']
                        if item['A'] == program['id']}
            for index, part in enumerate(program['parts']):
                if part['source'] in relevant:
                    source = self.bridge.sources[part['source']]
                    raw = source['text'].encode()
                    parts[index] = program_profile({**program, 'source': part['source'],
                        'path': source['path'], 'sha256': source['sha256'], 'ranges': part['ranges'],
                        'text': b'\n'.join(raw[x:y] for x, y in part['ranges']).decode()},
                        call_sites=self.recovery['call_sites'])['occurrences']
            self._views[a] = self.bridge.project(program, occurrences=self.analyses[a]['occurrences'],
                                                part_occurrences=parts)
        return self._views[a]

    def _embedded_identity(self, a, frame, producer):
        """A lexical target must have one complete source-bound nominal family."""
        source = frame['source']
        key = a, source, _identity(producer['declaration'])
        if key in self._embedded_bindings:
            return self._embedded_bindings[key]
        graph = self.bridge.source_graph(source)
        shared, _, _, _ = self._facts(source)
        calls = []
        operations = {tuple(operation['expression_range']): operation
                      for operation in shared['behavior']['operations'] if operation['kind'] == 'call'}
        # The parser also represents one-argument generic calls as conversions.
        # Check that complete syntax family against the existing source seeds;
        # missing F events must not make an unbound call disappear from it.
        for ast in _nodes(graph.root):
            if ast.type == 'call_expression':
                function = ast.child_by_field_name('function')
                if function.type == 'index_expression':
                    function = function.child_by_field_name('operand')
                function = _go_type_base(function)
            elif ast.type == 'type_conversion_expression' and ast.child_by_field_name('type').type == 'generic_type':
                function = _go_type_base(ast.child_by_field_name('type'))
            else:
                continue
            name = (function.child_by_field_name('field') if function.type == 'selector_expression' else
                    function.child_by_field_name('name') if function.type == 'qualified_type' else
                    function if function.type in {'identifier', 'type_identifier'} else None)
            if name is None or graph.text(name) != producer['declaration']['name']:
                continue
            span = ast.start_byte, ast.end_byte
            seeds = self._seeds[self.programs[a]['id'], source, span]
            if (span not in operations or not seeds or
                    {_identity(seed['callee']) for _, seed in seeds} != {_identity(producer['declaration'])}):
                self._embedded_bindings[key] = None
                return None
            calls.append(operations[span]['id'])
        result = None if not calls else {'declaration': producer['declaration'], 'operation_refs': calls,
                                        'basis': 'all_nominal_calls_in_exact_input_have_one_bound_source_identity'}
        self._embedded_bindings[key] = result
        return result

    def _carrier_scopes(self, a):
        """Entry and supplied helper invocation paths, independent of literal scope."""
        if a in self._carrier_paths:
            return self._carrier_paths[a]
        program, view = self.programs[a], self._view(a)
        graph = self.bridge.source_graph(program['source'])
        entries = [scope['id'] for scope in graph.scopes if scope['kind'] == 'function'
                   and [scope['ast'].start_byte, scope['ast'].end_byte] == program['body_range']]
        if len(entries) != 1:
            self._carrier_paths[a] = {}
            return {}
        paths = {(program['source'], entries[0]): []}
        calls = []
        for piece in view['pieces']:
            facts = self.bridge.shared_source(piece['source'])['behavior']
            owned = set(piece['owned']['operation_refs'])
            scopes = set(piece['owned']['scope_refs'])
            for operation in facts['operations']:
                if operation['id'] in owned:
                    calls.extend(((piece['source'], operation['scope']), (piece['source'], target['scope']),
                                  {'basis': 'existing_F_direct_callable_target', 'source': piece['source'],
                                   'operation': operation['id'], 'target_scope': target['scope']})
                                 for target in operation['targets'] if target['scope'] in scopes)
        for index, binding in enumerate(view['helper_bindings']):
            if (binding['status'] != 'source_positions_aligned' or
                    binding['invocation_ownership'] != 'owned' or binding['declaration_ownership'] != 'owned'):
                continue
            facts = self.bridge.shared_source(binding['invocation_source'])['behavior']
            for operation in facts['operations']:
                if operation['id'] in binding['operation_refs']:
                    calls.extend(((binding['invocation_source'], operation['scope']),
                                  (binding['declaration_source'], scope), {'helper_binding_ref': index})
                                 for scope in binding['scope_refs'])
        pending = list(paths)
        while pending:
            caller = pending.pop()
            for source, target, receipt in calls:
                if source == caller and target not in paths:
                    paths[target] = [*paths[caller], receipt]
                    pending.append(target)
        self._carrier_paths[a] = paths
        return paths

    def frame_offers(self, pairs, projection):
        """Rebind each proposal to this view's surviving host and target only."""
        pair_indices = {(p['a'], p['b']): index for index, p in enumerate(pairs)}
        frames, unresolved = defaultdict(list), []
        native_outputs, view_rows = {}, {}

        def native_rows(a):
            if a not in view_rows:
                ranges = self.programs[a]['ranges']
                located = defaultdict(list)
                for rows in projection['programs'][a].values():
                    for row in rows:
                        mapped = [original_coordinates(ranges, span) for span in row['receipt']['operation_ranges']]
                        # One row is an owner at each exact call site, even if
                        # several of its receipts refer to that same site.
                        exact = {tuple(m['source_ranges'][0]) for m in mapped if m['status'] == 'one_original_interval'}
                        for span in exact:
                            located[span].append((row, mapped))
                view_rows[a] = located
            return view_rows[a]

        for proposal_ref, proposal in enumerate(self.proposals):
            a, b = self._indices[proposal['A']], self._indices[proposal['B']]
            if (a, b) not in pair_indices:
                continue
            connection = self.recovery['connections'][proposal['connection_ref']]
            producer = connection['producer']
            program, call = self.programs[a], producer['call']
            hosts = []
            reasons = set()
            if call['source'] == program['source']:
                if a not in native_outputs:
                    view = self._view(a)
                    shared = self.bridge.shared_source(program['source'])
                    owned = set(view['pieces'][0]['owned']['operation_refs'])
                    outputs_by_range = defaultdict(list)
                    for op in shared['behavior']['operations']:
                        if op['kind'] == 'call' and op['id'] in owned:
                            outputs_by_range[tuple(op['expression_range'])].append((op['id'], op['result']['id']))
                    native_outputs[a] = outputs_by_range
                span = tuple(call['range'])
                outputs = [{'operation': op, 'result': result, 'output_slot': producer['output_slot']}
                           for op, result in native_outputs[a].get(span, ())]
                if not outputs:
                    unresolved.append({'proposal_ref': proposal_ref,
                                       'reason': 'native_F_output_not_aligned', 'source_host_matches': 0})
                    continue
                for row, mapped in native_rows(a).get(span, ()):
                    if any(m['status'] != 'one_original_interval' for m in mapped):
                        reasons.add('native_profile_contains_joined_source_mapping')
                        continue
                    bindings = [self._seeds[program['id'], program['source'], tuple(m['source_ranges'][0])]
                                for m in mapped]
                    if any(not seeds or {_identity(s['callee']) for _, s in seeds} !=
                           {_identity(producer['declaration'])} for seeds in bindings):
                        reasons.add('native_profile_contains_mixed_or_unbound_source_calls')
                        continue
                    hosts.append((row, 'result', row['targets'], {'basis': 'exact_native_source_call',
                        'source_producer_binding': producer['declaration'], 'output_refs': outputs}))
            else:
                for frame in self._view(a)['derived_input_frames']:
                    if frame['source'] != call['source'] or frame['status'] != 'source_owned_input_frame':
                        continue
                    outputs = [binding for binding in frame['output_bindings'] if
                               self.recovery['seeds'][binding['seed_ref']]['A_call'] == call and
                               self.recovery['seeds'][binding['seed_ref']]['output'] == producer['output_slot']]
                    identity = self._embedded_identity(a, frame, producer)
                    if not outputs or identity is None:
                        reasons.add('derived_output_not_aligned' if not outputs else
                                    'input_nominal_family_not_uniquely_source_bound')
                        continue
                    embedding = self.recovery['embedded_sources'][frame['embedding_ref']]
                    origin = embedding['origin']
                    carriers = self._carrier_scopes(a)
                    if not carriers:
                        reasons.add('formal_A_entry_or_helper_path_unresolved')
                        continue
                    shared = self.bridge.shared_source(origin['source'])
                    operations = {o['id']: o for o in shared['behavior']['operations']}
                    reachable = [owner for owner in frame['host_input_owners'] if any(
                        (origin['source'], operations[ref]['scope']) in carriers for ref in owner['operation_refs'])]
                    entry = [owner for owner in reachable if any(
                        carriers.get((origin['source'], operations[ref]['scope'])) == []
                        for ref in owner['operation_refs'])]
                    owners = entry or reachable
                    if not owners:
                        reasons.add('no_H_input_source_owner_on_A_entry_or_helper_path')
                    for owner in owners:
                        if owner['piece'] != 0:
                            reasons.add('part_owner_has_no_primary_H_operation')
                            continue
                        occurrence = self.analyses[a]['occurrences'][owner['occurrence']]
                        for row in projection['programs'][a].get(occurrence['api'], ()):
                            if (row['profile'] != occurrence['profile'] or
                                    tuple(occurrence['range']) not in row['receipt']['operation_ranges']):
                                continue
                            targets, proofs = [], []
                            for target in row['targets']:
                                for binding in row['target_bindings'].get(target, ()):
                                    if (binding['basis'] == 'embedded_public_operation' and
                                            binding['target'] == 'embedded:' + producer['declaration']['name'] and
                                            tuple(owner['closed_literal_range']) in binding['literal_ranges']):
                                        targets.append(target)
                                        proofs.append(binding)
                            if targets:
                                hosts.append((row, owner['slot'], tuple(sorted(set(targets), key=repr)),
                                    {'basis': 'entry_or_supplied_helper_input_program_edit', 'embedding_ref': frame['embedding_ref'],
                                     'input_owner': owner, 'producer_output_bindings': outputs,
                                     'source_producer_binding': identity, 'current_view_bindings': proofs,
                                     'carrier_paths': [carriers[origin['source'], operations[ref]['scope']]
                                                       for ref in owner['operation_refs']
                                                       if (origin['source'], operations[ref]['scope']) in carriers]}))
                            else:
                                reasons.add('current_view_has_no_matching_source_bound_target')
            # A single source edit must not earn independent credit from several
            # recursive/static owners. Ambiguous same-frame consumers stay open.
            if len(hosts) != 1 or not hosts[0][2]:
                unresolved.append({'proposal_ref': proposal_ref,
                    'reason': 'host_or_target_not_unique' if hosts else 'no_source_bound_current_view_target',
                    'source_host_matches': len(hosts), 'details': sorted(reasons)})
                continue
            host, port, targets, proof = hosts[0]
            provider_use = self._provider_use(a, b, proposal, producer)
            behavior = ('source_return_use', producer['output_slot'], proposal['access_path'],
                        tuple((self.templates[t]['output_slot'],
                               self.templates[t]['shape'] if provider_use is None else
                               (self.templates[t]['shape'], provider_use['shape']))
                              for t in proposal['template_refs']))
            ports = dict(host['ports'])
            atom = ('observed_by', behavior) if port == 'result' else ('condition', ('input_program_edit', behavior))
            ports[port] = tuple(sorted(set(ports.get(port, ())) | {atom}, key=repr))
            frames[pair_indices[a, b]].append({**host, 'ports': tuple(sorted(ports.items())),
                'targets': tuple(targets),
                'target_bindings': {target: host['target_bindings'][target]
                                    for target in targets if target in host['target_bindings']},
                'receipt': {**host['receipt'], 'host': host['receipt'],
                            'returned_proposal_ref': proposal_ref, 'source_binding': proof,
                            'returned_provider': provider_use,
                            'interpretation': 'source_after_view_not_execution_or_oracle'}})
        return {'pair_frames': dict(frames), 'unrooted': unresolved,
                'summary': {'frame_offers': sum(map(len, frames.values())), 'unrooted': len(unresolved)}}

    def export(self):
        involved = {row[key] for row in self.recovery['connections']
                    if row['kind'] == 'returned_object_consumer_declaration' for key in ('A', 'B')}
        return {'templates': self.templates, 'proposals': self.proposals, 'unresolved': self.unresolved,
                'returned_value_projections': self.value_projection.projections,
                'returned_value_unresolved': self.value_projection.unresolved,
                'source_shape_unresolved': self.source_shapes.unresolved,
                'material_refs': [_material_ref(p) for p in self.programs if p['id'] in involved],
                'material_views': list(self._views.values()), 'shared_sources': self.bridge.shared_sources,
                'consumer_material_views': list(self._consumer_views.values()),
                'derived_sources': self.recovery['derived_sources'],
                'recovery': {key: value for key, value in self.recovery.items()
                             if key not in {'programs', 'derived_sources'}},
                'summary': {'templates': len(self.templates), 'proposals': len(self.proposals)}}
