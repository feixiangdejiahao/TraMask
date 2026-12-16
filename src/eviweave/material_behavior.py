"""Source-coordinate bridge from supplied program materials to F's typed facts.

The input is the existing material-search schema: ``sources[sid]`` contains
``path``, ``sha256`` and ``text``; programs contain ``id``, ``source``, ``sha256``,
``ranges``, ``text`` and explicit ``parts``. Source ranges are half-open UTF-8 byte ranges.
H occurrence ranges are in the primary text formed by joining ranges with a
newline. This module selects existing facts; it implements no new flow analysis.
"""
from collections import defaultdict
import hashlib

from .evidence import SourceGraph
from .pre_slice import covered
from .slice_behavior import source_behavior


def original_coordinates(ranges, span):
    """Map a closed-text span without silently discarding inserted newlines.

    An expression crossing a join is deliberately unresolved: fragments do not
    establish a single original AST occurrence, even when their text parses.
    """
    start, end = span
    length = sum(b - a for a, b in ranges) + len(ranges) - 1
    if not 0 <= start < end <= length:
        raise ValueError('Occurrence range lies outside the closed material')
    fragments, joins, offset = [], [], 0
    for index, (a, b) in enumerate(ranges):
        left, right = max(start, offset), min(end, offset + b - a)
        if left < right:
            fragments.append([a + left - offset, a + right - offset])
        offset += b - a
        if index + 1 < len(ranges):
            if start <= offset < end:
                joins.append([offset, offset + 1])
            offset += 1
    exact = len(fragments) == 1 and not joins
    return {'source_ranges': fragments, 'join_ranges': joins,
            'status': 'one_original_interval' if exact else 'unknown',
            'reason': None if exact else 'closed_span_crosses_material_join'}


def _ports(operation):
    return (operation['arguments']
            + ([operation['receiver']] if operation['receiver'] is not None else [])
            + ([operation['callee']] if operation['callee'] is not None else []))


def _evidence_ranges(value):
    """Find coordinate receipts in F's existing nested edge evidence."""
    if isinstance(value, dict):
        for name, item in value.items():
            if name == 'range' or name.endswith('_range'):
                yield item
            else:
                yield from _evidence_ranges(item)
    elif isinstance(value, list):
        for item in value:
            yield from _evidence_ranges(item)


class MaterialBehaviorBridge:
    """One SourceGraph/BehaviorIndex/RelationIndex for each original version.

    ``shared_sources`` owns full facts once. A projected piece contains IDs and
    array indices into those facts. In particular, a cell reference authorizes
    only its listed use/definition refs, never the cell's other whole-file uses.
    All certainty, guard, frame, observation and unknown fields remain in the
    original F records. Dereferencing a boundary does not make it supplied code.
    """

    def __init__(self, sources, *, derived_inputs=None, call_sites=()):
        """Optionally consume one ``recover_return_ports`` result.

        That extractor owns literal decoding, candidate grammar and parse
        status. Only its parsed Go candidates enter F here; unparsed payloads
        retain their original/decoded source receipts as opaque inputs.
        """
        self.derived_inputs = derived_inputs
        self.call_sites = defaultdict(list)
        for site in (derived_inputs['call_sites'] if derived_inputs is not None else call_sites):
            self.call_sites[site['source']].append(site)
        self._derived_by_program = defaultdict(list)
        self._derived_seeds = defaultdict(list)
        if derived_inputs is None:
            self.sources = sources
        else:
            supported = {}
            for number, item in enumerate(derived_inputs['embedded_sources']):
                self._derived_by_program[item['A']].append((number, item))
                if item['candidate_grammar'] == 'go' and item['parse_status'] == 'parsed':
                    supported[item['source']] = derived_inputs['derived_sources'][item['source']]
            self.sources = {**sources, **supported}
            derived = derived_inputs['derived_sources']
            for number, seed in enumerate(derived_inputs['seeds']):
                if seed['A_call']['source'] in derived:
                    self._derived_seeds[seed['A'], seed['A_call']['source']].append((number, seed))
        self.shared_sources = {}
        self._graphs = {}
        self._operations_at = {}

    def shared_source(self, source):
        if source not in self.shared_sources:
            entry = self.sources[source]
            raw = entry['text'].encode()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != entry['sha256']:
                raise ValueError('Source bytes do not match their source-version digest')
            graph = SourceGraph({'id': source, 'path': entry['path'], 'raw': raw},
                        call_sites=self.call_sites[source])
            facts = source_behavior(graph, [node['id'] for node in graph.nodes])
            self._graphs[source] = graph
            self.shared_sources[source] = {
                'source': source, 'path': entry['path'], 'sha256': digest,
                'nodes': graph.export_nodes(), 'behavior': facts}
            at = defaultdict(list)
            for operation in facts['operations']:
                at[tuple(operation['expression_range'])].append(operation['id'])
            self._operations_at[source] = at
        return self.shared_sources[source]

    def source_graph(self, source):
        """Read the same source AST/CFG used by the shared F facts."""
        self.shared_source(source)
        return self._graphs[source]

    def align_occurrences(self, source, ranges, occurrences):
        """Join H occurrence IDs to exact original F expression coordinates.

        The same API works for a part's separately profiled closed text. API
        names/profile equality never substitute for a matching source span.
        """
        shared = self.shared_source(source)
        by_id = {op['id']: op for op in shared['behavior']['operations']}
        aligned = []
        for number, occurrence in enumerate(occurrences):
            coordinates = original_coordinates(ranges, occurrence['range'])
            operations = ([] if coordinates['status'] == 'unknown' else
                          self._operations_at[source].get(tuple(coordinates['source_ranges'][0]), []))
            reason = coordinates['reason']
            if not operations and reason is None:
                reason = ('source_parse_error' if any(issue['kind'] == 'source_parse_error'
                                                     for issue in shared['behavior']['issues']) else
                          'no_F_operation_at_exact_original_range')
            inputs = []
            for expression in occurrence['input_expressions']:
                mapped = original_coordinates(ranges, expression['range'])
                refs = ([] if mapped['status'] == 'unknown' else
                        [{'operation': identity, 'role': port['role']}
                         for identity in operations for port in _ports(by_id[identity])
                         if port['range'] == mapped['source_ranges'][0]])
                basis = 'exact_port_range' if refs else None
                # H records a Python keyword's whole argument, while F's
                # native port records its value child. Use that same original
                # AST, requiring both exact child coordinates and keyword role.
                if not refs and operations and mapped['status'] != 'unknown':
                    a, b = mapped['source_ranges'][0]
                    graph = self._graphs[source]
                    node = graph.root.descendant_for_byte_range(a, b - 1)
                    if node.type == 'keyword_argument' and [node.start_byte, node.end_byte] == [a, b]:
                        name = graph.text(node.child_by_field_name('name'))
                        value = node.child_by_field_name('value')
                        refs = [{'operation': identity, 'role': port['role']}
                                for identity in operations for port in by_id[identity]['arguments']
                                if port['role'] == 'keyword:' + name and
                                port['range'] == [value.start_byte, value.end_byte]]
                        if refs:
                            basis = 'exact_keyword_argument_AST_value_child'
                inputs.append({'slot': expression['slot'], 'closed_range': expression['range'],
                               **mapped, 'port_refs': refs,
                               'basis': basis,
                               'status': 'same_exact_source_port' if refs else 'unknown',
                               'reason': None if refs else mapped['reason'] or
                               ('parent_occurrence_not_aligned' if not operations else
                                'no_F_port_at_exact_original_range')})
            static_alignment = []
            for argument in occurrence.get('type_arguments', ()):
                mapped = original_coordinates(ranges, argument['range'])
                refs = [{'operation': identity, 'role': port['role']}
                        for identity in operations for port in by_id[identity].get('type_arguments', ())
                        if mapped['status'] == 'one_original_interval' and port['range'] == mapped['source_ranges'][0]]
                static_alignment.append({'closed_range': argument['range'], **mapped,
                    'kind': 'static_type_argument', 'port_refs': refs,
                    'status': 'same_exact_static_type_argument' if refs else 'unknown'})
            aligned.append({'occurrence': number, 'api': occurrence['api'],
                            'profile': occurrence['profile'], 'closed_range': occurrence['range'],
                            **coordinates, 'operation_refs': list(operations),
                            'input_alignment': inputs,
                            **({'type_argument_alignment': static_alignment} if static_alignment else {}),
                            'status': 'same_exact_source_occurrence' if operations else 'unknown',
                            'reason': reason})
        return aligned

    def _piece(self, source, ranges):
        shared = self.shared_source(source)
        facts = shared['behavior']
        owned_operations = {op['id'] for op in facts['operations']
                            if covered(*op['expression_range'], ranges)}
        owned_definitions = {d['id'] for d in facts['definitions'] if covered(*d['range'], ranges)}
        # A retained header can have several disjoint source ranges. Owning one
        # of them does not authorize the other ranges or the enclosing body.
        statements = {node['id'] for node in shared['nodes']
                      if all(covered(*span, ranges) for span in node['ranges'])}
        port_refs = [{'operation': op['id'], 'role': port['role']}
                     for op in facts['operations'] for port in _ports(op)
                     if covered(*port['range'], ranges)]
        cell_refs, cell_vertices = [], set()
        for number, cell in enumerate(facts['cells']):
            uses = [i for i, use in enumerate(cell['uses'])
                    if covered(*use['range'], ranges)]
            definitions = [d for d in cell['definitions'] if d in owned_definitions]
            if uses or definitions:
                cell_refs.append({'cell': number, 'use_refs': uses, 'definition_refs': definitions})
                cell_vertices.add(f'{source}:cell:{cell["binding"][0]}:{cell["binding"][1]}')
        vertices = owned_operations | owned_definitions | cell_vertices
        operation_ids = {op['id'] for op in facts['operations']}
        definition_ids = {d['id'] for d in facts['definitions']}
        internal, boundary_relations, boundary_vertices = [], [], set()
        for number, edge in enumerate(facts['relations']['edges']):
            ends = {edge['from'], edge['to']}
            evidence_ranges = list(_evidence_ranges(edge['evidence']))
            evidence_owned = all(covered(*span, ranges) for span in evidence_ranges)
            if ends <= vertices and evidence_owned:
                internal.append(number)
            elif ends & vertices:
                # Owning a cell's selected reads does not supply every sibling
                # consumer of that same lexical binding. Those edges remain in
                # the shared graph; retain boundaries for supplied reads and
                # external definitions, not unrelated whole-file consumers.
                if (ends & vertices <= cell_vertices and ends - vertices <= operation_ids
                        and not any(covered(*span, ranges) for span in evidence_ranges)):
                    continue
                boundary_relations.append(number)
                boundary_vertices.update(ends - vertices)
        scope_ids = {op['scope'] for op in facts['operations'] if op['id'] in owned_operations}
        scope_ids.update(d['binding'][0] for d in facts['definitions'] if d['id'] in owned_definitions)
        by_scope = {scope['id']: scope for scope in facts['scopes']}
        for scope in list(scope_ids):
            parent = by_scope[scope]['parent']
            while parent is not None:
                scope_ids.add(parent)
                parent = by_scope[parent]['parent']
        scopes = {s['id'] for s in facts['scopes'] if s['id'] in scope_ids and covered(*s['range'], ranges)}
        # References carried by ports include unresolved/may definitions too.
        # Keep these as boundaries even if an incident edge was not emitted.
        for op in facts['operations']:
            for port in _ports(op):
                if not covered(*port['range'], ranges):
                    continue
                for read in [port, *port['reads']]:
                    boundary_vertices.update(set(read['definition_versions']) - owned_definitions)
                if port['binding'] is None:
                    boundary_vertices.update(set(port['producer_operations']) - owned_operations)
            if op['id'] in owned_operations:
                scope_ids.update(target['scope'] for target in op['targets'] + op['callback_values'])
        return {'source': source, 'ranges': ranges,
                'owned': {'operation_refs': sorted(owned_operations),
                          'definition_refs': sorted(owned_definitions), 'port_refs': port_refs,
                          'statement_refs': sorted(statements), 'scope_refs': sorted(scopes),
                          'cell_refs': cell_refs, 'relation_refs': internal,
                          'order_refs': [i for i, e in enumerate(facts['order'])
                                         if e['before'] in owned_operations and e['after'] in owned_operations],
                          'cfg_refs': [i for i, e in enumerate(facts['cfg'])
                                       if e['before'] in statements and e['after'] in statements],
                          'effect_refs': [i for i, e in enumerate(facts['effects'])
                                          if e['operation'] in owned_operations]},
                'boundary': {'operation_refs': sorted(boundary_vertices & operation_ids |
                                                      {p['operation'] for p in port_refs} - owned_operations),
                             'definition_refs': sorted(boundary_vertices & definition_ids),
                             'other_vertex_refs': sorted(boundary_vertices - operation_ids - definition_ids),
                             'scope_refs': sorted(scope_ids - scopes),
                             'relation_refs': boundary_relations,
                             'order_refs': [i for i, e in enumerate(facts['order'])
                                            if bool(e['before'] in owned_operations) != bool(e['after'] in owned_operations)],
                             'cfg_refs': [i for i, e in enumerate(facts['cfg'])
                                          if bool(e['before'] in statements) != bool(e['after'] in statements)]},
                'issues_ref': source}

    def project_source_pieces(self, program, source):
        """Project supplied pieces of one source for an ownership query.

        Pieces keep their individual ranges. This query builds neither helper
        bindings nor derived-input frames; ``project`` supplies that full view.
        """
        pieces = [{'source': program['source'], 'ranges': program['ranges']}, *program['parts']]
        return [self._piece(source, piece['ranges']) for piece in pieces if piece['source'] == source]

    def project(self, program, *, occurrences=(), part_occurrences=None):
        """Project primary and every explicit part; optionally align primary H.

        Program receipts remain separate from shared facts and contain no source
        text or copied operations. To align H for a part, call
        ``part_occurrences`` maps each zero-based part index to occurrences in
        that part's own joined text. Derived source frames retain a separate
        coordinate domain and the extractor's exact literal decoder mapping.
        A host owner is a recursive H input-source witness, never its result.
        """
        source = program['source']
        shared = self.shared_source(source)
        if program['sha256'] != shared['sha256']:
            raise ValueError('Program and original source-version digest differ')
        raw = self._graphs[source].raw
        if b'\n'.join(raw[a:b] for a, b in program['ranges']) != program['text'].encode():
            raise ValueError('Primary ranges do not reproduce the closed program text')
        pieces = [{'source': source, 'ranges': program['ranges']}, *program['parts']]
        projected = [self._piece(piece['source'], piece['ranges']) for piece in pieces]
        occurrence_sets = {0: tuple(occurrences)}
        occurrence_sets.update({index + 1: tuple(rows)
                                for index, rows in ({} if part_occurrences is None else part_occurrences).items()})
        aligned = {index: self.align_occurrences(pieces[index]['source'], pieces[index]['ranges'], rows)
                   for index, rows in occurrence_sets.items()}
        return {'program': program['id'],
                'pieces': projected,
                'helper_bindings': self._helper_bindings(program, projected),
                'occurrence_alignment': aligned[0],
                'part_occurrence_alignment': [{'part': index - 1, 'occurrences': rows}
                                              for index, rows in aligned.items() if index],
                'derived_input_frames': self._derived_frames(program, pieces, occurrence_sets, aligned),
                'interpretation': 'supplied_source_refs_to_static_F_facts_not_execution_or_oracle'}

    def _derived_frames(self, program, pieces, occurrences, alignments):
        frames = []
        for number, item in self._derived_by_program[program['id']]:
            origin = item['origin']
            owning_pieces = [index for index, piece in enumerate(pieces)
                             if piece['source'] == origin['source']
                             and covered(*origin['range'], piece['ranges'])]
            owners = []
            for index in owning_pieces:
                for occurrence, row in enumerate(occurrences.get(index, ())):
                    for input_source in row['input_sources']:
                        for literal in input_source['literal_ranges']:
                            mapped = original_coordinates(pieces[index]['ranges'], literal)
                            if (mapped['status'] != 'one_original_interval'
                                    or mapped['source_ranges'][0] != origin['range']):
                                continue
                            aligned = alignments[index][occurrence]
                            ports = [ref for port in aligned['input_alignment']
                                     if port['slot'] == input_source['slot'] for ref in port['port_refs']]
                            owners.append({'piece': index, 'occurrence': occurrence,
                                           'slot': input_source['slot'], 'closed_literal_range': literal,
                                           'operation_refs': aligned['operation_refs'], 'port_refs': ports,
                                           'basis': 'H_recursive_input_source_at_exact_original_literal',
                                           'status': 'source_input_owner' if ports else 'unknown',
                                           'reason': None if ports else 'host_input_port_not_aligned'})
            frame = {'embedding_ref': number, 'source': item['source'],
                     'origin_piece_refs': owning_pieces, 'host_input_owners': owners,
                     'literal_decoding_ref': number, 'activation_ref': number,
                     'operation_domain': 'derived_input_source',
                     'interpretation': 'decoded_source_candidate_not_consumer_language_or_execution_proof'}
            if not owning_pieces:
                frame.update({'status': 'unknown', 'reason': 'origin_literal_not_supplied',
                              'piece': None, 'output_bindings': []})
            elif item['candidate_grammar'] != 'go' or item['parse_status'] != 'parsed':
                frame.update({'status': 'opaque_unknown', 'reason': 'candidate_grammar_not_parsed',
                              'piece': None, 'output_bindings': []})
            else:
                piece = self._piece(item['source'], item['ranges'])
                shared = self.shared_sources[item['source']]
                by_id = {op['id']: op for op in shared['behavior']['operations']}
                outputs = []
                for seed_ref, seed in self._derived_seeds[program['id'], item['source']]:
                    operations = self._operations_at[item['source']].get(tuple(seed['A_call']['range']), [])
                    outputs.append({'seed_ref': seed_ref, 'operation_refs': list(operations),
                                    'output_refs': [{'operation': identity,
                                                     'result': by_id[identity]['result']['id'],
                                                     'output_slot': seed['output']} for identity in operations],
                                    'slot_basis': 'source_return_ports_declaration_result_slot',
                                    'source_context_certainty': seed['source_context_certainty'],
                                    'value_context': seed['value_context'],
                                    'status': 'source_operation_output_aligned' if operations else 'unknown',
                                    'reason': None if operations else 'no_F_operation_at_exact_derived_range'})
                frame.update({'status': 'source_owned_input_frame', 'reason': None,
                              'piece': piece, 'output_bindings': outputs,
                              'host_binding_status': 'source_input_owners' if owners else 'unknown'})
            frames.append(frame)
        return frames

    def _helper_bindings(self, program, pieces):
        """Join existing helper receipts; do not resolve another callee."""
        material = defaultdict(list)
        for piece in pieces:
            material[piece['source']].extend(piece['ranges'])
        bindings = []
        for number, edge in enumerate(program.get('helper_dependencies', ())):
            if 'invocation' not in edge:
                bindings.append({'dependency': number, 'status': 'unknown',
                                 'reason': 'dependency_has_no_invocation_receipt'})
                continue
            invocation, declaration = edge['invocation'], edge['declaration']
            caller, callee = invocation['source'], declaration['source']
            if caller not in material or callee not in material:
                bindings.append({'dependency': number, 'status': 'unknown',
                                 'reason': 'helper_source_not_supplied'})
                continue
            operations = self._operations_at[caller].get(tuple(invocation['range']), [])
            facts = self.shared_sources[callee]['behavior']
            graph = self._graphs[callee]
            scopes = []
            if graph.root is not None:
                a, b = declaration['range']
                target = graph.root.descendant_for_byte_range(a, b - 1)
                if [target.start_byte, target.end_byte] == [a, b]:
                    if target.type == 'variable_declarator':
                        target = target.child_by_field_name('value')
                    if target is not None and target.id in graph.scope_nodes:
                        scopes = [graph.scope_nodes[target.id]]
            arguments = []
            for index, argument in enumerate(edge['arguments']):
                formal = argument['formal']
                a, b = formal['range']
                name = self._graphs[callee].raw[a:b].decode()
                definitions = [d['id'] for d in facts['definitions']
                               if d['value_kind'] == 'parameter' and d['binding'][0] in scopes
                               and d['binding'][1] == name]
                ports = []
                for actual in argument['actuals']:
                    for op in self.shared_sources[caller]['behavior']['operations']:
                        if op['id'] in operations:
                            ports.extend({'operation': op['id'], 'role': port['role'],
                                          'ownership': 'owned' if covered(*actual['range'], material[caller]) else 'boundary'}
                                         for port in op['arguments'] if port['range'] == actual['range'])
                definition_ownership = {
                    d['id']: 'owned' if covered(*d['range'], material[callee]) else 'boundary'
                    for d in facts['definitions'] if d['id'] in definitions}
                arguments.append({'argument': index, 'actual_port_refs': ports,
                                  'parameter_definition_refs': definition_ownership,
                                  'status': 'source_positions_aligned' if ports and definitions else 'unknown'})
            bindings.append({'dependency': number, 'invocation_source': caller,
                             'operation_refs': list(operations),
                             'invocation_ownership': 'owned' if covered(*invocation['range'], material[caller]) else 'boundary',
                             'declaration_source': callee, 'scope_refs': scopes,
                             'declaration_ownership': 'owned' if covered(*declaration['range'], material[callee]) else 'boundary',
                             'arguments': arguments, 'certainty': edge['argument_basis'],
                             'status': 'source_positions_aligned' if operations and scopes else 'unknown'})
        return bindings
