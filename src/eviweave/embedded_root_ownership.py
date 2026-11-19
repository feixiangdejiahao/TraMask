"""An experimental source-carrier view of embedded-root scoring ownership.

The physical identity available in the existing projection is an embedded
target plus the exact host literal range.  This modifier does not parse a new
language, infer execution, or create public roots.  It combines the existing
per-occurrence source receipts with the already parsed input value recipes.
A whole-input call result in the same source scope permits assigning score to
the earlier carrier in this *ablation*, not proving redundant execution.  For
example, Eval(format_source(raw)) can execute code that format_source merely
returns: these inputs alone cannot establish an executor or byte identity.
Literal, aggregate, conditional, ambiguous call and unresolved cycle inputs
retain their old qualification with an explicit non-proof receipt.
"""

from collections import Counter, defaultdict, deque


def _input_heads(row):
    """Read each input recipe once; definition IDs are local to this row."""
    values = {slot: [atom[1] for atom in atoms if atom[0] == 'value']
              for slot, atoms in row['ports']}
    definitions = {}
    pending = [value for entries in values.values() for value in entries]
    while pending:
        value = pending.pop()
        if not isinstance(value, tuple):
            continue
        # Generic AST recipes also contain field pairs such as
        # ('definition', function_node); those are not memo definitions.
        if len(value) == 3 and value[0] == 'definition':
            number, body = value[1:]
            if number in definitions and definitions[number] != body:
                raise ValueError('Input recipe reuses a definition ID for different bodies')
            definitions[number] = body
        pending.extend(value)

    def head(value):
        seen = set()
        while isinstance(value, tuple) and value:
            kind = value[0]
            if kind == 'definition' and len(value) == 3:
                number, body = value[1:]
                if number in seen:
                    return None, 'input_definition_cycle'
                seen.add(number)
                value = body
            elif kind == 'definition_ref':
                number = value[1]
                if number in seen:
                    return None, 'input_definition_cycle'
                if number not in definitions:
                    return None, 'input_definition_not_in_value_recipes'
                seen.add(number)
                value = definitions[number]
            elif kind == 'expression_list' and len(value[1]) == 1 and value[1][0][0] is None:
                value = value[1][0][1]
            elif kind == 'call':
                return value[1], None
            else:
                return None, 'whole_input_is_not_a_single_call_result'
        return None, 'whole_input_is_not_a_single_call_result'

    return {slot: (head(entries[0]) if len(entries) == 1 else
                   (None, 'input_slot_has_no_unique_value_recipe'))
            for slot, entries in values.items()}


def source_carrier_score_view(programs, analyses, projection):
    """Return ``projection, removed, unknown, summary`` without mutating inputs.

    Input projections follow ``project_material_ports``'s internal tuple
    contract (JSON callers first use ``restore_projection``).  Every removal
    covers *all* grouped occurrences and *all* slots carrying that literal.
    Named providers must already carry the same embedded target/literal, have
    one exact occurrence identity, and share the consumer's scope.  Unknown
    rows remain valid original roots; unknown is never interpreted as absence.

    Ports, signatures, operation/source receipts, materials and native target
    bindings remain unchanged.  Only embedded_public_operation bindings and
    their target/receipt mirrors change in the returned scoring projection.
    ``removed`` means suppressed scoring qualification, not an invalid root,
    equal executions, or unchanged embedded bytes.  The original projection
    is untouched.  No target/API-name whitelist is used.
    """
    output = list(projection['programs'])
    removed, unknown = [], []
    counts = Counter()
    for program_index, (program, analysis, operations) in enumerate(
            zip(programs, analyses, projection['programs'])):
        rows = [row for group in operations.values() for row in group]
        nodes = {}
        for row_index, row in enumerate(rows):
            for target, bindings in row['target_bindings'].items():
                for binding in bindings:
                    if binding['basis'] != 'embedded_public_operation':
                        continue
                    for span in binding['literal_ranges']:
                        key = row_index, target, tuple(span)
                        nodes[key] = {'row': row, 'dependencies': set(), 'proofs': [], 'problems': []}
        if not nodes:
            continue
        counts['programs_with_embedded_roots'] += 1
        counts['literal_qualifications_before'] += len(nodes)
        occurrences = analysis['occurrences']
        by_profile, by_call = defaultdict(list), defaultdict(list)
        for occurrence_index, occurrence in enumerate(occurrences):
            by_profile[occurrence['api'], occurrence['profile']].append(occurrence_index)
            by_call[occurrence['api'], *occurrence['range']].append(occurrence_index)
        row_occurrences = {}
        carrier_nodes = defaultdict(set)
        for row_index, target, span in nodes:
            if row_index not in row_occurrences:
                row = rows[row_index]
                spans = {tuple(value) for value in row['receipt']['operation_ranges']}
                matched = [index for index in by_profile[row['api'], row['profile']]
                           if tuple(occurrences[index]['range']) in spans]
                row_occurrences[row_index] = matched
            for index in row_occurrences[row_index]:
                carrier_nodes[index, target, span].add((row_index, target, span))
        heads = {}
        parse_error = any(issue['kind'] == 'program_projection_parse_error' for issue in analysis['issues'])
        for key, node in nodes.items():
            row_index, target, span = key
            row, problems = node['row'], node['problems']
            matched = row_occurrences[row_index]
            actual_spans = {tuple(occurrences[index]['range']) for index in matched}
            if parse_error:
                problems.append({'reason': 'host_source_parse_error'})
                continue
            if not matched or actual_spans != {tuple(value) for value in row['receipt']['operation_ranges']}:
                problems.append({'reason': 'row_occurrence_sources_not_aligned'})
                continue
            if 'return_provenance' in row['receipt']:
                problems.append({'reason': 'contextual_return_root_not_supported'})
                continue
            if row_index not in heads:
                heads[row_index] = _input_heads(row)
            for index in matched:
                occurrence = occurrences[index]
                proof = {'occurrence': index, 'range': occurrence['range'], 'scope': occurrence['scope'], 'slots': []}
                node['proofs'].append(proof)
                sources = [source for source in occurrence['input_sources']
                           if span in {tuple(value) for value in source['literal_ranges']}]
                if not sources:
                    problems.append({'occurrence': index, 'reason': 'literal_has_no_owned_input_slot'})
                for source in sources:
                    slot = source['slot']
                    where = {'occurrence': index, 'slot': slot}
                    if occurrence['scope'] is None:
                        problems.append({**where, 'reason': 'consumer_scope_unresolved'})
                        continue
                    if not source['operation_ranges']:
                        problems.append({**where, 'reason': 'no_named_input_provider'})
                        continue
                    head_api, reason = heads[row_index][slot]
                    if reason:
                        problems.append({**where, 'reason': reason})
                        continue
                    providers = {tuple(value) for value in source['operation_ranges'] if value[0] == head_api}
                    if len(providers) != 1:
                        problems.append({**where, 'reason': 'whole_input_call_has_no_unique_named_provider',
                                         'head_api': head_api, 'provider_ranges': sorted(providers)})
                        continue
                    provider_range = next(iter(providers))
                    provider_indices = by_call[provider_range]
                    if len(provider_indices) != 1:
                        problems.append({**where, 'reason': 'provider_occurrence_not_unique',
                                         'provider_range': provider_range})
                        continue
                    provider_index, = provider_indices
                    provider = occurrences[provider_index]
                    if tuple(provider['scope'] or ()) != tuple(occurrence['scope']):
                        problems.append({**where, 'reason': 'provider_has_different_or_unresolved_scope',
                                         'provider_range': provider_range})
                        continue
                    owners = carrier_nodes[provider_index, target, span]
                    if len(owners) != 1:
                        problems.append({**where, 'reason': 'provider_has_no_unique_same_literal_embedded_root',
                                         'provider_range': provider_range})
                        continue
                    owner, = owners
                    node['dependencies'].add(owner)
                    proof['slots'].append({'slot': slot, 'head_api': head_api,
                        'provider_occurrence': provider_index, 'provider_range': provider_range,
                        'provider_row': owner[0]})

        # Resolve towards retained source owners in linear graph time.  Any
        # unresolved remainder contains or depends on a cycle; it stays intact.
        candidates = {key for key, node in nodes.items() if not node['problems'] and node['dependencies']}
        reverse = defaultdict(set)
        remaining = {}
        for key in candidates:
            remaining[key] = len(nodes[key]['dependencies'])
            for dependency in nodes[key]['dependencies']:
                reverse[dependency].add(key)
        pending = deque(key for key in nodes if key not in candidates)
        removable = set()
        while pending:
            owner = pending.popleft()
            for dependent in reverse[owner]:
                remaining[dependent] -= 1
                if not remaining[dependent]:
                    removable.add(dependent)
                    pending.append(dependent)
        for key in candidates - removable:
            nodes[key]['problems'].append({'reason': 'cyclic_or_cycle_dependent_embedded_ownership'})

        changed_rows = {}
        for key, node in nodes.items():
            row_index, target, span = key
            receipt = {'program': program['id'], 'program_index': program_index, 'path': program['path'],
                       'api': node['row']['api'], 'profile': node['row']['profile'], 'row': row_index,
                       'target': target, 'literal_range': span, 'occurrences': node['proofs']}
            if key in removable:
                removed.append({**receipt, 'reason': 'earlier_source_carrier_scoring_ablation',
                    'not_proved': ['redundant_execution', 'embedded_executor_identity', 'returned_byte_identity']})
                changed_rows.setdefault(row_index, set()).add((target, span))
            else:
                unknown.append({**receipt, 'reasons': node['problems']})
        counts['literal_qualifications_removed'] += len(removable)
        counts['rows_changed'] += len(changed_rows)
        if not changed_rows:
            continue
        changed = {}
        row_index = 0
        for api, group in operations.items():
            updated = []
            for row in group:
                discarded = changed_rows.get(row_index)
                row_index += 1
                if discarded is None:
                    updated.append(row)
                    continue
                bindings = {}
                for target, entries in row['target_bindings'].items():
                    retained = []
                    for binding in entries:
                        if binding['basis'] == 'embedded_public_operation':
                            spans = [span for span in binding['literal_ranges']
                                     if (target, tuple(span)) not in discarded]
                            if spans:
                                retained.append({**binding, 'literal_ranges': spans})
                        else:
                            retained.append(binding)
                    if retained:
                        bindings[target] = retained
                lost = {target for target, _ in discarded if target not in bindings}
                updated.append({**row, 'target_bindings': bindings,
                    'targets': tuple(target for target in row['targets'] if target not in lost),
                    'receipt': {**row['receipt'], 'target_port_bindings': [binding
                        for entries in bindings.values() for binding in entries]}})
                counts['row_targets_removed'] += len(lost)
            changed[api] = updated
        output[program_index] = changed
    summary = {key: counts[key] for key in ('programs_with_embedded_roots', 'literal_qualifications_before',
               'literal_qualifications_removed', 'rows_changed', 'row_targets_removed')}
    summary['retained_nonproof_reasons'] = dict(Counter(problem['reason'] for entry in unknown
                                                     for problem in entry['reasons']))
    return {'projection': {**projection, 'programs': output}, 'removed': removed, 'unknown': unknown,
            'summary': summary}
