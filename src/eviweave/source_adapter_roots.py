"""Associate existing source-adapter rows with witnessed public operation roots.

This optional experiment changes relation groups, never the supplied material
domain or source atoms. Exact operation/source-path locations establish roots;
names and common-file membership do not. Observations retain their recorded
static may-flow basis, not an execution or oracle claim.
"""
from collections import defaultdict

from .python_source_links import source_callable_paths


def _freeze(value):
    return tuple(_freeze(part) for part in value) if isinstance(value, (list, tuple)) else value


def source_connection_view(rooted):
    """Count a declaration/caller link once per target and port.

    File and declaration names establish provenance, not a distinct behavioral
    condition. This ablation keeps that provenance in each receipt while the
    ordinary operation projection still distinguishes the materials' inputs,
    state and observations. It is not source or behavior equivalence.
    """
    return {index: [
        {**row, 'atom': (row['atom'][0],),
         'receipt': {**row['receipt'], 'source_identity_atom': row['atom']}}
        if row['atom'][0] in {'source_definition', 'source_caller'} else row
        for row in rows] for index, rows in rooted.items()}


def source_links_unscored_view(rooted):
    """Keep source links as eligibility evidence without coverage credit.

    The caller retains ``rooted`` and the full material domain. This ablation
    tests whether location-only evidence should count as a new behavior. It
    can also expose real conditions not yet represented in operation rows.
    """
    return {index: [row for row in rows
                    if row['atom'][0] not in {'source_definition', 'source_caller'}]
            for index, rows in rooted.items()}


def source_behavior_view(rooted, projection, pairs):
    """Group source-link credit by the donor's existing operation contexts.

    Paths remain provenance. Context IDs reference the shared returned table;
    they are interned by complete API/port/binding content, not program IDs.
    Empty projections retain original link identity because unknown behavior
    cannot establish equal material. No source, root or pair is removed.
    """
    contexts, identities, donor_contexts = [], {}, {}
    for donor in sorted({pairs[index]['b'] for index in rooted}):
        frames = set()
        for rows in projection['programs'][donor].values():
            for row in rows:
                ports = tuple((slot, tuple(sorted((_freeze(atom) for atom in atoms), key=repr)))
                              for slot, atoms in row['ports'] if slot != 'invocation')
                bindings = tuple(sorted(((_freeze(target), tuple(sorted({
                    (b['root_port'], b['basis'], b.get('result_slot'),
                     tuple(frame['result_slot'] for frame in b.get('call_context', ())))
                    for b in entries}, key=repr)))
                    for target, entries in row['target_bindings'].items()), key=repr))
                frames.add((row['api'], ports, bindings))
        content = tuple(sorted(frames, key=repr))
        if content:
            if content not in identities:
                identities[content] = len(contexts)
                contexts.append(content)
            donor_contexts[donor] = identities[content]
    answer, unknown = {}, []
    for index, rows in rooted.items():
        donor = pairs[index]['b']
        answer[index] = []
        for row in rows:
            if row['atom'][0] not in {'source_definition', 'source_caller'}:
                answer[index].append(row)
            elif donor not in donor_contexts:
                answer[index].append(row)
                unknown.append({'pair_index': index, 'relation': row,
                                'reason': 'donor_operation_context_not_represented'})
            else:
                context = donor_contexts[donor]
                answer[index].append({**row, 'atom': (row['atom'][0], 'source_context', context),
                    'receipt': {**row['receipt'], 'source_identity_atom': row['atom'],
                                'donor_context': context}})
    return {'pair_relations': answer, 'contexts': contexts, 'unrepresented': unknown}


def actual_agent_root_view(rooted, programs, pairs):
    """Score source adapters only at roots owned by the actual Agent endpoint.

    This is an experimental scoring view, not a material eligibility filter.
    Paths rooted only in a donor remain in the returned unscored receipts.
    Other relation kinds retain their original two-sided representation.
    """
    answer, unrooted = {}, []
    adapted = {'source_definition', 'source_caller', 'state_guard_observation'}
    for index, rows in rooted.items():
        agent_id = programs[pairs[index]['a']]['id']
        kept = []
        for number, row in enumerate(rows):
            if row['atom'][0] not in adapted:
                kept.append(row)
                continue
            association = row['root_association']
            anchors = [anchor for anchor in association['anchors'] if anchor['program'] == agent_id]
            if anchors:
                kept.append({**row, 'root_association': {**association, 'anchors': anchors}})
            else:
                unrooted.append({'pair_index': index, 'rooted_row_number': number,
                    'reason': 'source_path_has_no_actual_A_root', 'relation': row})
        if kept:
            answer[index] = kept
    return answer, unrooted


def reanchor_external_relations(programs, analyses, pairs, projection, pair_relations):
    """Regroup source definitions, caller paths and callback context relations.

    ``analyses`` and ``projection`` describe these exact closed program texts.
    Public field/option roots require occurrence-owned source receipts even
    when several calls share one projected profile. Unrooted external rows
    remain in the audit output with their original pair and relation indices.
    The caller supplies one common candidate domain to both experimental arms.
    """
    if projection['lexical_targets']:
        raise ValueError('Source-adapter roots require source-backed public targets')
    identities = {program['id']: index for index, program in enumerate(programs)}
    declarations = defaultdict(list)
    roots, observed_roots = defaultdict(list), defaultdict(list)
    unowned_targets = []
    for index, (program, analysis, operations) in enumerate(
            zip(programs, analyses, projection['programs'], strict=True)):
        declarations[program['source'], tuple(program['body_range'])].append(index)
        rows_at = defaultdict(list)
        for rows in operations.values():
            for row in rows:
                for span in row['receipt']['operation_ranges']:
                    rows_at[row['api'], row['profile'], tuple(span)].append(row)
        for occurrence in analysis['occurrences']:
            api, profile, span = occurrence['api'], occurrence['profile'], tuple(occurrence['range'])
            source = analysis['operation_sources'][api][profile]
            owned_fields = {tuple(source['input_relations'][number][1:])
                            for number in occurrence['source_indices'].get('input_relations', ())}
            owned_arguments = {tuple(expression['range']) for expression in occurrence['input_expressions']
                               if expression['slot'].startswith('arg')}
            owned_literals = {tuple(source['literals'][number])
                              for number in occurrence['source_indices'].get('literals', ())}
            for row in rows_at[api, profile, span]:
                for target in map(_freeze, row['targets']):
                    bindings = row['target_bindings'].get(target, ())
                    anchors = []
                    if bindings:
                        for binding in bindings:
                            providers = binding.get('provider_ranges', ())
                            if providers and (api, *span) not in map(tuple, providers):
                                continue
                            if (binding['basis'] == 'embedded_public_operation'
                                    and not owned_literals.intersection(map(tuple, binding['literal_ranges']))):
                                continue
                            anchors.append({'root_port': binding['root_port'],
                                            'basis': binding['basis'], 'binding': binding})
                    elif isinstance(target, tuple) and target[0] == 'public_field':
                        anchors.extend({'root_port': record['port'], 'basis': 'owned_public_field',
                                        'source_receipt': record}
                                       for record in row['receipt'].get('public_field_sources', ())
                                       if record['field'] == target[1] and tuple(record['range']) in owned_fields)
                    elif isinstance(target, tuple) and target[0] == 'public_input':
                        anchors.extend({'root_port': target[2], 'basis': 'owned_public_input',
                                        'source_receipt': record}
                                       for alias in row['receipt']['field_root_aliases']
                                       if tuple(alias['root']) == target
                                       for record in alias['sources']
                                       if record['port'] == target[2] and tuple(record['range']) in owned_fields)
                    elif isinstance(target, tuple) and target[0] == 'public_fields':
                        anchors.extend({'root_port': record['port'], 'basis': 'owned_public_fields',
                                        'source_receipt': record}
                                       for alias in row['receipt']['field_root_aliases']
                                       if _freeze(alias['root']) == target
                                       for record in alias['sources']
                                       if record['port'] != 'input_unresolved'
                                       and tuple(record['range']) in owned_fields)
                    elif isinstance(target, tuple) and target[0] == 'public_option':
                        anchors.extend({'root_port': record['port'], 'basis': 'owned_public_option',
                                        'source_receipt': record}
                                       for record in row['receipt'].get('public_option_sources', ())
                                       if record['option'] == target[1]
                                       and tuple(record['argument_range']) in owned_arguments)
                    elif target == api:
                        anchors.append({'root_port': None, 'basis': 'existing_projected_operation_root'})
                    if not anchors:
                        unowned_targets.append({'program': program['id'], 'api': api, 'profile': profile,
                                                'range': span, 'target': target,
                                                'reason': 'projected_target_not_owned_by_occurrence'})
                    roots[index, span].extend({'target': target, 'operation_api': api,
                                              'operation_range': span, **anchor} for anchor in anchors)
        for occurrence in analysis['occurrences']:
            for observation in occurrence['observations']:
                for anchor in roots[index, tuple(occurrence['range'])]:
                    observed_roots[index, tuple(observation['range'])].append({
                        **anchor, 'root_port': anchor['root_port'] or 'result',
                        'basis': 'recorded_root_observation', 'observation': observation,
                        'observed_root': anchor})

    def original_span(index, receipt):
        program = programs[index]
        if receipt['source'] != program['source']:
            return None
        begin, end = receipt['range']
        offset = 0
        for start, stop in program['ranges']:
            if start <= begin < end <= stop:
                return offset + begin - start, offset + end - start
            offset += stop - start + 1
        return None

    material_ranges = []
    for program in programs:
        locations = defaultdict(list)
        locations[program['source']].extend(program['ranges'])
        for part in program['parts']:
            locations[part['source']].extend(part['ranges'])
        material_ranges.append(locations)
    material_scope_cache, callable_paths = {}, {}

    def supplied_context(origin, endpoints):
        key = origin, endpoints
        if key not in material_scope_cache:
            program = programs[origin]
            intervals = sorted(span for index in endpoints for span in material_ranges[index][program['source']])
            covered = True
            for start, end in program['ranges']:
                cursor = start
                for begin, stop in intervals:
                    if begin > cursor:
                        break
                    cursor = max(cursor, stop)
                covered &= cursor >= end
            material_scope_cache[key] = covered
        return material_scope_cache[key]

    scored, unrooted = {}, []
    adapter_kinds = {'source_definition', 'source_caller', 'state_guard_observation'}
    adapted, retained, unproved_paths = 0, 0, 0
    for pair_index, rows in pair_relations.items():
        a, b = pairs[pair_index]['a'], pairs[pair_index]['b']
        kept = []
        for relation_number, row in enumerate(rows):
            kind, receipt = row['atom'][0], row['receipt']
            if kind not in adapter_kinds:
                kept.append(row)
                continue
            adapted += 1
            if programs[a]['kind'] == 'validation_input':
                unrooted.append({'pair_index': pair_index, 'relation_number': relation_number,
                    'reason': 'fixed_input_source_call_is_not_its_consumer_operation',
                    'relation': row, 'stations': [], 'missing': []})
                continue
            stations, missing, path_valid = [], [], True

            def station(index, span, role, callable_path=()):
                if span is None:
                    missing.append({'reason': 'source_path_outside_primary_analysis',
                                    'program': programs[index]['id'], 'role': role})
                else:
                    stations.append((index, tuple(span), role, callable_path))

            if kind == 'source_definition':
                route = receipt['definition_path']
                station(a, receipt['call_range'], 'A_imported_call')
                for previous, edge in zip(route, route[1:]):
                    caller = identities[previous['B']]
                    span = original_span(caller, {'source': edge['call_source'], 'range': edge['call_range']})
                    if caller not in callable_paths:
                        callable_paths[caller] = source_callable_paths(programs[caller])
                    matched = [row for row in callable_paths[caller]['calls'] if tuple(row['range']) == span]
                    if not matched:
                        path_valid = False
                        missing.append({'reason': 'definition_path_call_not_in_invoked_scope',
                                        'program': programs[caller]['id'], 'range': span})
                        break
                    station(caller, span, 'definition_path_call', matched[0]['local_call_path'])
            elif kind == 'source_caller':
                station(a, original_span(a, receipt['A_call']), 'A_shared_definition_call')
                for edge in receipt['caller_path']:
                    caller = edge['caller']
                    matching = list(declarations[caller['source'], tuple(caller['range'])])
                    # B may contain this explicitly recorded path call inside
                    # its lexical closure, even if another declaration owns it.
                    if b not in matching and original_span(b, edge['call']) is not None:
                        matching.append(b)
                    if not matching:
                        station(b, None, 'caller_path_call')
                    for index in matching:
                        station(index, original_span(index, edge['call']), 'caller_path_call')
            else:
                for index, role in [(a, 'A_write'), (a, 'A_observation'),
                                    (b, 'registration'), (b, 'B_guard'), (b, 'B_production')]:
                    for entry in receipt[role]:
                        station(index, original_span(index, entry), role)

            grouped = defaultdict(list)
            for index, span, role, callable_path in (stations if path_valid else ()):
                for anchor in [*roots[index, span], *observed_roots[index, span]]:
                    if index in {a, b}:
                        scope = 'actual_endpoint'
                    elif supplied_context(index, (b,) if kind == 'source_caller' else (a, b)):
                        scope = 'explicit_endpoint_material'
                    elif (kind == 'source_definition' and role == 'definition_path_call'
                          and anchor['basis'] == 'existing_projected_operation_root'):
                        # An invoked body's verified forward call can prove
                        # task association without donating that body's inputs
                        # or observations as another material endpoint.
                        scope = 'background_forward_call'
                    else:
                        missing.append({'reason': 'root_context_not_in_actual_pair_material',
                                        'program': programs[index]['id'], 'target': anchor['target'],
                                        'range': anchor['operation_range']})
                        continue
                    key = anchor['target'], anchor['root_port'] or row['port']
                    grouped[key].append({'program': programs[index]['id'], 'source_path_role': role,
                                         'span': span, 'material_scope': scope,
                                         'callable_path': callable_path, **anchor})
            if not grouped:
                unproved_paths += not path_valid
                unrooted.append({'pair_index': pair_index, 'relation_number': relation_number,
                                 'reason': ('no_bound_public_root_on_recorded_source_path' if path_valid else
                                            'definition_path_call_not_in_invoked_scope'),
                                 'relation': row, 'stations': stations, 'missing': missing})
                continue
            retained += 1
            for (target, port), anchors in grouped.items():
                kept.append({**row, 'target': target, 'port': port,
                             'root_association': {'anchors': anchors, 'missing': missing}})
        if kept:
            scored[pair_index] = kept
    return {'pair_relations': scored, 'unrooted': unrooted, 'unowned_targets': unowned_targets,
            'callable_scope_unresolved': [{'program': programs[index]['id'], 'issues': row['unresolved']}
                                          for index, row in callable_paths.items() if row['unresolved']],
            'summary': {'input_external_relations': sum(map(len, pair_relations.values())),
                        'source_adapter_relations': adapted, 'rooted_source_adapter_relations': retained,
                        'unrooted_source_adapter_relations': len(unrooted),
                        'unproved_frozen_definition_paths': unproved_paths,
                        'output_external_relations': sum(map(len, scored.values())),
                        'unowned_projected_target_occurrences': len(unowned_targets),
                        'pair_domain_changed': False,
                        'policy': 'existing_public_roots_on_exact_adapter_source_paths'}}
