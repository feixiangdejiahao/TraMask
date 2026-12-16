"""Adapt source dependency receipts to the shared operation-port objective."""
import hashlib
import re
from collections import defaultdict
from time import perf_counter

from .program_ranking import pair_effect_guidance, prepare_effect_guidance
from .program_relations import program_relations
from .source_parameter_relations import parameter_pair_cells, parameter_program_features
from .uniform_material_selection import project_material_ports, rank_uniform_materials
from .returned_consumer_proposals import ReturnedConsumerProposals


def prepare_returned_consumers(programs, analyses, recovery, sources):
    """Share source proposal preparation with selectors rebuilding their views."""
    return ReturnedConsumerProposals(programs, analyses, recovery, sources)


def prepare_port_sources(programs, analyses, guidance, *, projections=None, relation_rows=None,
                         task_entries=None, validation_input_roots='consumer'):
    """Build only the source relations and input-provider edges used here.

    Exact operation locations index providers once. Clause text scores and
    other fields of the older ranking policy are not inputs to this objective.
    Fresh profiles can seed ``projections`` before their recipes are serialized;
    each program's source ranges and operation receipts remain separate.
    Local-return instances stay on their static role row here. The common port
    projection expands them using exact consumer bindings, never this span index.
    Input-source calls retain their static template relations but own no query
    roots by default. Recorded consumer operations are projected separately and
    merged by the caller. ``validation_input_roots='internal'`` retains the
    source-root projection for explicit controlled experiments.
    """
    if validation_input_roots not in {'internal', 'consumer'}:
        raise ValueError(validation_input_roots)
    prepared = []
    projections = {} if projections is None else projections
    if relation_rows is None:
        relation_rows = [program_relations(program, analysis, projections=projections)
                         for program, analysis in zip(programs, analyses)]
    public = set(guidance['api_names']) | set(guidance['operation_contract']['operation_names'])
    for program, relations in zip(programs, relation_rows, strict=True):
        operations, located, targets = {}, defaultdict(list), set()
        source_entries = {(entry['api'], entry['profile']): entry
                          for entry in (() if task_entries is None else task_entries.get(program['id'], ()))}
        for api, rows in relations.items():
            entries = []
            for row in rows:
                facts = dict(row['embedded_relation_sources'])
                facts.update(row['input_relation_sources'])
                bridges = [{'target': 'embedded:' + fact[1], 'target_profile': row['profile'],
                            'basis': 'embedded_public_operation', 'provider_ranges': (),
                            'literal_ranges': facts[fact]}
                           for fact in row['embedded_relations']
                           if fact[0] == 'input_call' and fact[1] in public and facts[fact]]
                entry = {'roles': row, 'fact_sources': facts, 'target_bridges': bridges}
                entries.append(entry)
                for start, end in row['operation_ranges']:
                    located[api, start, end].append(entry)
                if (re.split(r'[.:/]', api)[-1] in public or set(row['call_spellings']) & public
                        or (api, row['profile']) in source_entries):
                    targets.add(api)
            operations[api] = entries
        for target in sorted(targets):
            for target_row in operations[target]:
                row = target_row['roles']
                if (re.split(r'[.:/]', target)[-1] not in public
                        and not set(row['call_spellings']) & public
                        and (target, row['profile']) not in source_entries):
                    continue
                target_row['target_bridges'].append({
                    'target': target, 'target_profile': row['profile'],
                    'basis': 'same_operation', 'provider_ranges': (),
                    'literal_ranges': row['source_ranges']})
                if (target, row['profile']) in source_entries:
                    target_row['target_bridges'][-1].update({
                        'basis': 'source_task_entry',
                        'source_entry': source_entries[target, row['profile']]})
                providers = defaultdict(list)
                for span in row['input_operation_ranges']:
                    for provider in located[span]:
                        providers[span[0], provider['roles']['profile']].append(span)
                for (api, index), spans in providers.items():
                    if api == target and index == row['profile']:
                        continue
                    provider = operations[api][index]
                    provider['target_bridges'].append({
                        'target': target, 'target_profile': row['profile'],
                        'basis': 'target_input_recipe', 'provider_ranges': tuple(sorted(spans)),
                        'literal_ranges': tuple(sorted(set(row['source_ranges'])
                            & set(provider['roles']['source_ranges'])))})
        material = {'operations': operations}
        if validation_input_roots == 'consumer' and program.get('kind') == 'validation_input':
            for entries in operations.values():
                for entry in entries:
                    entry['target_bridges'] = []
            material['source_role'] = 'static_input_program_template'
        prepared.append(material)
    return prepared


def state_write_relations(events, footprint, match):
    """Project every bound write occurrence; the caller owns the shared model."""
    for host in match['A_inputs']:
        for field in match['shared_typed_fields']:
            for event_id in footprint['writes'][field]:
                event = events[event_id]
                access = event['access']
                yield {
                    'target': host['api'], 'port': 'receiver',
                    'atom': ('state_read_write', match['target_configuration'],
                             field, (access['path'], access['sha256'], access['start'], access['end']),
                             tuple(host['predicates'])),
                    'receipt': {'material': match, 'write_access': access,
                                'write_event_id': event_id}}


def state_plan_relations(host, donor, match, *, donor_context):
    """Group a source-backed state offer by contexts and nominal consumer.

    The shared typed-field reads/writes establish the retrieval connection.
    Their count is not the number of test changes. Complete existing condition
    groups remain together; no simultaneous execution or state compatibility is
    inferred. Source positions identify proofs, not the plan's grouping key.
    ``donor_context`` separates the one-consumer and two-context ablations.
    """
    if host.get('source_role') == 'static_input_program_template':
        return

    def context(prepared, item):
        roles = prepared['operations'][item['api']][item['profile']]['roles']
        return (item['api'], roles['input_roles'], roles['input_conditions'],
                roles['embedded_relations'], roles['receiver_phase'],
                roles['observation_roles']), roles

    donors = [(None, None)] if not donor_context else [context(donor, item)
                                                       for item in match['B_inputs']]
    for source_input in match['A_inputs']:
        own, roles = context(host, source_input)
        for supplied, other in donors:
            yield {'target': source_input['api'], 'port': 'receiver',
                'atom': ('state_consumer_plan', match['target_configuration'],
                         match['source_consumer'], own, supplied),
                'receipt': {'material': match, 'host_operation_ranges': roles['operation_ranges'],
                            'donor_operation_ranges': None if other is None else other['operation_ranges'],
                            'basis': 'typed_field_connection_between_existing_contexts_not_execution'}}


def rank_uniform_programs(programs, analyses, agents, pairs, guidance, *, budget,
                          source_effects, parameter_relations, connections, projections=None,
                          relation_rows=None, task_entries=None, execution_inputs=None,
                          sources=None, submitted_sha=None, observed_executions=None,
                          returned_recovery=None, validation_usage=False, rust_connections=(), semantic=None):
    started = perf_counter()
    prepared = prepare_port_sources(programs, analyses, guidance, projections=projections,
                                    relation_rows=relation_rows, task_entries=task_entries)
    projected_started = perf_counter()
    projection = project_material_ports(programs, analyses, guidance, prepared=prepared)
    if task_entries is not None:
        projection['task_entries'] = task_entries
    source_started = perf_counter()
    effects = prepare_effect_guidance(prepared, source_effects, guidance)
    parameters = ([parameter_program_features(program, parameter_relations) for program in programs]
                  if parameter_relations['targets'] else None)
    relations = defaultdict(list)
    unresolved = []
    api_ranges = []
    for program in projection['programs']:
        mapping = defaultdict(set)
        for api, rows in program.items():
            for row in rows:
                for span in row['receipt']['operation_ranges']:
                    mapping[tuple(span)].add(api)
        api_ranges.append(mapping)
    identities = {p['id']: index for index,p in enumerate(programs)}

    def closed_span(program, original):
        offset = 0
        for start,end in program['ranges']:
            if start <= original[0] < original[1] <= end:
                return offset + original[0] - start, offset + original[1] - start
            offset += end - start + 1
        raise ValueError('A linked call must lie inside its named program material')

    native_count = len(pairs)
    for index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        if programs[a]['kind'] == 'validation_input':
            # Native source effects belong to the input template. Actual
            # checker/file/stdin ports are merged separately below.
            continue
        if pair.get('returned_consumer_only', False):
            continue
        # Validation ranks the two contexts after admission. Only the write-site
        # experiment needs the per-write expansion on this original pair domain.
        if not validation_usage:
            effects_here = pair_effect_guidance(effects['programs'][a], effects['programs'][b],
                                               effects, collect_evidence=True)
            for match in effects_here['matches']:
                footprint = effects['consumers'][match['donor_configuration']]['footprint']
                relations[index].extend(state_write_relations(source_effects['events'], footprint, match))
        if parameters is not None:
            for match in parameter_pair_cells(programs[a], programs[b], parameters[a], parameters[b]).values():
                source, target = match['mutation'], match['target']
                apis = api_ranges[identities[match['consumer']]][tuple(target['range'])]
                if not apis:
                    unresolved.append({'kind': 'parameter_target_operation_unresolved', 'receipt': match})
                for api in apis:
                    relations[index].append({
                        'target': api, 'port': 'arg' + str(target['guard']['input_slot']),
                        'atom': ('shared_state_argument', target['guard']['guard']['state'],
                                 source['target'], source['operator'], source['delta'], source['producers']),
                        'receipt': match})
        for link in connections.get(index, ()):
            if link['kind'] == 'returned_object_consumer_declaration':
                # Admission only. Its source-backed after frame is prepared
                # below; declaration identity earns no external relation atom.
                continue
            if link['kind'] == 'shared_global_guard_callback':
                for receipt in link['source_receipts']:
                    registration = tuple(row['interface'] for row in receipt['registration']
                                         if 'interface' in row)
                    relations[index].append({
                        'target': ('global_object', receipt['state'][0]), 'port': 'receiver',
                        'atom': ('state_guard_observation', tuple(receipt['state']), tuple(receipt['emitter']),
                                 receipt['event'], registration), 'receipt': receipt})
            elif link['kind'] == 'shared_definition_caller_path':
                for receipt in link['source_receipts']:
                    span = closed_span(programs[a], receipt['A_call']['range'])
                    apis = api_ranges[a][span]
                    if not apis:
                        unresolved.append({'kind': 'caller_target_operation_unresolved', 'receipt': receipt})
                    for api in apis:
                        relations[index].append({
                            'target': api, 'port': 'invocation',
                            'atom': ('source_caller', programs[b]['path'], programs[b]['name']),
                            'receipt': receipt})
            elif link['kind'] == 'imported_operation_definition':
                apis = api_ranges[a][tuple(link['call_range'])]
                if not apis:
                    unresolved.append({'kind': 'import_target_operation_unresolved', 'receipt': link})
                for api in apis:
                    relations[index].append({
                        'target': api, 'port': 'invocation',
                        'atom': ('source_definition', programs[b]['path'], programs[b]['name']),
                        'receipt': link})
            else:
                raise ValueError(link['kind'])
    if execution_inputs is not None:
        from .execution_input_ports import merge_execution_input_projection
        projection = merge_execution_input_projection(projection, execution_inputs['projection'])
        projection['execution_inputs'] = execution_inputs
    consumers = None
    if observed_executions is not None:
        from .execution_input_ports import merge_execution_input_projection
        from .python_consumer_ports import python_consumer_ports
        consumers = python_consumer_ports(programs, analyses, projection, sources,
                                          submitted_sha, observed_executions)
        projection = merge_execution_input_projection(projection, consumers['projection'])
        available = {(pair['a'], pair['b']): pair for pair in pairs}
        eligible = set(agents)
        for supplied in consumers['candidate_pairs']:
            if supplied['a'] not in eligible:
                continue
            key = supplied['a'], supplied['b']
            if key in available:
                pair = available[key]
                pair['common'] = sorted(set(pair['common']) | set(supplied['common']))
            else:
                pair = {**supplied, 'common': list(supplied['common'])}
                pairs.append(pair)
                available[key] = pair
    projection['python_consumers'] = consumers
    returned = None
    returned_offers = {'pair_frames': {}, 'unrooted': [], 'summary': {}}
    if returned_recovery is not None:
        returned = prepare_returned_consumers(programs, analyses, returned_recovery, sources)
    if validation_usage:
        from .validation_use import rank_validation_uses

        ranked = rank_validation_uses(
            programs, analyses, agents, pairs, guidance, projection, relations,
            budget=budget, rust_connections=rust_connections, sources=sources,
            prepared=prepared, effects=effects, native_count=native_count,
            execution_inputs=execution_inputs, consumers=consumers, returned=returned,
            semantic=semantic, submitted=submitted_sha)
        ranked['uniform_unresolved'].extend(unresolved)
        return ranked
    if returned is not None:
        returned_offers = returned.frame_offers(pairs, projection)
    ranked_started = perf_counter()
    ranked = rank_uniform_materials(programs if execution_inputs is None else execution_inputs['programs'],
                                    agents, pairs, projection,
                                    pair_relations=relations, pair_frames=returned_offers['pair_frames'], budget=budget)
    ranked['summary']['phase_seconds'] = {
        'prepare_relations': projected_started - started,
        'project_ports': source_started - projected_started,
        'source_port_adapters': ranked_started - source_started,
        'joint_selection': perf_counter() - ranked_started}
    candidates = []
    for choice in ranked['choices']:
        a = programs[choice['a']]['id']
        b = None if choice['b'] is None else programs[choice['b']]['id']
        index = choice['pair_index']
        links = [{'kind': 'within_validation_program'}] if index is None else [
            *({'kind': 'same_operation_program_context', 'api': api} for api in pairs[index]['common']),
            *connections.get(index, ())]
        candidates.append({'id': hashlib.sha256((a + '\0' + (b or 'A_only')).encode()).hexdigest(),
                           'A': a, 'B': b, 'connections': links,
                           'returned_proposal_refs': [] if index is None else [
                               row['receipt']['returned_proposal_ref']
                               for row in returned_offers['pair_frames'].get(index, ())],
                           'marginal_relation_gain': choice['marginal_gain']})
    return {'candidates': candidates, 'ranking_evidence': ranked['evidence'],
            'uniform_atom_table': ranked['atom_table'],
            'uniform_selection': ranked['summary'],
            'python_consumers': consumers,
            'returned_consumers': None if returned is None else returned.export(),
            'returned_consumer_frames': returned_offers,
            'source_parameter_unresolved': [] if parameters is None else [
                {'program': program['id'], **issue}
                for program, features in zip(programs, parameters) for issue in features['unresolved']],
            'uniform_unresolved': ranked['unresolved'] + unresolved}
