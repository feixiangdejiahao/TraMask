"""Build material packages from an Agent seed and attributable matches.

Same-operation variants and explicit producer/consumer candidates have separate
bases. Packages hold material references; they do not assert that a new program
or oracle has been constructed. Variant portfolios are an explicit additional
arm, with full and representative material domains both exposed.
"""
from collections import defaultdict
from heapq import heapify, heappop, heappush
from itertools import chain

from .behavior_projection import (
    carrier_connections, cluster_packages, same_operation_difference, select_representatives,
)
from .relational_alignment import digest


def _name(value):
    return value.replace('::', '.').rsplit('.', 1)[-1]


def _facts(identities, projections, projection_facts, fact_tokens):
    result = set()
    for identity in identities:
        if identity not in projection_facts:
            projection = projections[identity]
            facts = ['exact:' + projection['exact_signature'], 'shape:' + projection['signature']]
            if projection['mode'] == 'program':
                operation = projection['operation']
                facts.append('operation:' + operation['kind'] + ':' + str(operation['name']))
            projection_facts[identity] = tuple(fact_tokens.setdefault(fact, fact) for fact in facts)
        result.update(projection_facts[identity])
    return result


def _package(kind, seed, matches, projection_ids, projections, relations, *, projection_facts, fact_tokens):
    materials = sorted({ref for record in [seed, *matches] for ref in record['materials']})
    ids = sorted(set(projection_ids), key=str)
    relation_facts = set()
    for row in relations:
        fact = 'relation:' + row['kind'] + ':' + row['signature']
        relation_facts.add(fact_tokens.setdefault(fact, fact))
    facts = sorted(_facts(ids, projections, projection_facts, fact_tokens) | relation_facts)
    return {'id': digest([kind, seed['carrier'], seed['view'], materials, ids, facts]),
            'kind': kind, 'seed': seed['carrier'], 'seed_view': seed['view'],
            'materials': materials, 'projections': ids, 'facts': facts, 'relations': relations}


def _cover(packages):
    """Deterministic cover of observed facts, not a human missing-test label."""
    candidates = list(packages)
    fact_candidates, material_candidates = defaultdict(list), defaultdict(list)
    gains, added, material_counts = [], [], []
    for number, package in enumerate(candidates):
        facts, materials = set(package['facts']), set(package['materials'])
        gains.append(len(facts))
        added.append(len(materials))
        material_counts.append(len(materials))
        for fact in facts:
            fact_candidates[fact].append(number)
        for material in materials:
            material_candidates[material].append(number)
    versions = [0] * len(candidates)
    # The list position preserves min()'s stable tie when package IDs repeat.
    heap = [(-gain / max(1, added[number]), added[number], material_counts[number],
             candidates[number]['id'], number, 0)
            for number, gain in enumerate(gains) if gain]
    heapify(heap)
    selected = []
    while fact_candidates:
        *_, number, version = heappop(heap)
        if version != versions[number]:
            continue
        chosen = candidates[number]
        selected.append(chosen)
        changed = set()
        # Removing a posting consumes each fact/material only once. Candidate
        # fact sets need not stay resident alongside the shared package lists.
        for fact in chosen['facts']:
            for candidate in fact_candidates.pop(fact, ()):
                gains[candidate] -= 1
                changed.add(candidate)
        for material in chosen['materials']:
            for candidate in material_candidates.pop(material, ()):
                added[candidate] -= 1
                changed.add(candidate)
        for candidate in changed:
            versions[candidate] += 1
            if gains[candidate]:
                heappush(heap, (-gains[candidate] / max(1, added[candidate]), added[candidate],
                                material_counts[candidate], candidates[candidate]['id'],
                                candidate, versions[candidate]))
    return selected


def _relation_key(relation):
    # A concrete left/right pair has one deterministic difference. Hashing its
    # repeated full fact bundle at every index hit only duplicates that work.
    return digest({key: value for key, value in relation.items() if key != 'difference'})


def _agent_packages(seeds, projections, projection_facts, fact_tokens):
    return [_package('single_agent_material', seed, [], seed['projections'], projections, [],
                     projection_facts=projection_facts, fact_tokens=fact_tokens)
            for seed in seeds]


def build_agent_packages(seeds, projections):
    """Single-material control, without unused supplement-query expansion."""
    packages = _agent_packages(seeds, projections, {}, {})
    clusters = cluster_packages(packages, projections)
    representatives = [p for cluster in clusters for p in select_representatives(cluster)]
    return {'packages': packages, 'clusters': clusters, 'representatives': representatives,
            'variant_domains': [], 'variant_packages': {'full': [], 'representative': []},
            'unattributed_matches': [], 'seed_interface_domains': [],
            'metrics': {'seeds': len(seeds), 'matches': 0, 'single_packages': len(packages),
                        'pair_packages': 0, 'operation_comparisons': 0,
                        'clusters': len(clusters), 'conservative_representatives': len(representatives)}}


def build_packages(seeds, matches, projections, *, expansions=()):
    """Inputs use shared projection IDs and material references.

    seeds: carrier/view/projections/materials/query (source-query hints).
    matches: view/projections/materials/hit (a directed-index result).
    A hit is attributed through an operation, producer or interface index before
    any concrete pair is compared; the function does not enumerate seed×match.
    """
    interfaces, names, owners = defaultdict(set), defaultdict(set), defaultdict(set)
    material_requests = defaultdict(set)
    produced, consumed = defaultdict(set), defaultdict(set)
    seed_operations, domains = [], []
    for number, seed in enumerate(seeds):
        for field in ('names', 'fields', 'paths'):
            for term in seed['query'][field]:
                material_requests[term].add(number)
        operations, projection_domains = [], {}
        for identity in seed['projections']:
            projection = projections[identity]
            if projection['mode'] != 'program':
                continue
            operation = projection['operation']
            operations.append((identity, projection))
            interfaces[operation['kind'], operation['name']].add(number)
            visible_names = {operation['name'], *projection['query_terms']['operations']}
            projection_domains[identity] = {
                'names': visible_names | set(seed['query']['names']),
                'owners': set(projection['query_terms']['constructors']) | set(seed['query']['owners']),
                'hints': set(seed['query']['names']) - visible_names, 'lineage': set()}
            environment = projection['source'], str(projection['context'])
            for definition in operation['result']['definitions']:
                produced[environment, definition].add(number)
            produced[environment, operation['id']].add(number)
            for port in operation['ports']:
                for definition in port['visible_definitions']:
                    consumed[environment, definition].add(number)
                for producer in port.get('producer_operations', []):
                    consumed[environment, producer].add(number)
        seed_operations.append(operations)
        domains.append(projection_domains)
    # Lineage IDs name the same expansion in every domain. Enumerate once so
    # their immutable integer objects are shared along with the expansion rows.
    indexed_expansions = tuple(enumerate(expansions))
    for round_number in range(1, max((edge['round'] for edge in expansions), default=0) + 1):
        for projection_domains in domains:
            for domain in projection_domains.values():
                previous = domain['names'] | domain['owners']
                edges = [(index, edge) for index, edge in indexed_expansions if edge['round'] <= round_number
                         and edge['from'] in previous and edge['field'] in {'names', 'owners'}]
                for index, edge in edges:
                    domain[edge['field']].add(edge['value'])
                    domain['lineage'].add(index)
    for number, projection_domains in enumerate(domains):
        for identity, projection in seed_operations[number]:
            domain = projection_domains[identity]
            domain['producer_names'] = domain['names'] | {
                name for port in projection['operation']['ports'] for name in port['producer_names']}
            for name in domain['names']:
                names[name].add(number)
            for owner in domain['owners']:
                owners[owner].add(number)

    projection_facts, fact_tokens = {}, {}
    packages = _agent_packages(seeds, projections, projection_facts, fact_tokens)
    pairs, unmatched, compared, match_count = {}, [], 0, 0
    differences, source_relations, relation_keys = {}, {}, {}
    # Share immutable candidate fields, never the concrete left/right edge.
    producer_payloads, interface_payloads, source_payloads = {}, {}, {}
    for match in matches:
        match_count += 1
        hit = match['hit']
        right_ids = [identity for identity in match['projections']
                     if projections[identity]['mode'] == 'program'
                     and hit['start'] < projections[identity]['operation']['range'][1]
                     and projections[identity]['operation']['range'][0] < hit['end']]
        eligible = set()
        for identity in right_ids:
            projection = projections[identity]
            if projection['mode'] != 'program':
                continue
            operation = projection['operation']
            eligible.update(interfaces[operation['kind'], operation['name']])
            environment = projection['source'], str(projection['context'])
            for port in operation['ports']:
                for definition in port['visible_definitions']:
                    eligible.update(produced[environment, definition])
                for producer in port.get('producer_operations', []):
                    eligible.update(produced[environment, producer])
            for definition in operation['result']['definitions']:
                eligible.update(consumed[environment, definition])
            eligible.update(consumed[environment, operation['id']])
        if hit['kind'] in {'call', 'field'}:
            for producer in hit['receiver_producers']:
                eligible.update(names[_name(producer['producer'])])
            for producer in hit['producer_inputs']:
                eligible.update(names[_name(producer['producer'])])
            for owner in hit['owner_candidates']:
                eligible.update(owners[owner])
        elif hit['kind'] == 'declaration':
            eligible.update(names[hit['name']])
            eligible.update(owners[hit['owner']])
            for owner in hit['input_interfaces'] + hit['result_interfaces']:
                eligible.update(owners[owner])
        elif hit['kind'] in {'input_string', 'material'}:
            eligible.update(material_requests[hit['name']])
            eligible.update(names[hit['name']])
        if hit['kind'] in {'call', 'field'}:
            producer_names = {_name(row['producer']) for row in hit['receiver_producers']}
            producer_names.update(_name(row['producer']) for row in hit['producer_inputs'])
            producer_basis = tuple(sorted(set(hit['basis']) & {
                'receiver_from_requested_producer', 'argument_from_requested_producer'}))
            owner_candidates = set(hit['owner_candidates'])
        admitted = False
        for number in sorted(eligible):
            seed = seeds[number]
            if seed['view'] == match['view']:
                continue
            relations = []
            for left_id, left in seed_operations[number]:
                domain = domains[number][left_id]
                if hit['kind'] in {'call', 'field'}:
                    shared_producers = tuple(sorted(producer_names & domain['producer_names']))
                    shared_owners = tuple(sorted(domain['owners'] & owner_candidates))
                for right_id in right_ids:
                    right = projections[right_id]
                    if right['mode'] != 'program':
                        continue
                    a, b = left['operation'], right['operation']
                    if (a['kind'], a['name']) == (b['kind'], b['name']):
                        compared += 1
                        signatures = (left['exact_signature'], left['signature'],
                                      right['exact_signature'], right['signature'])
                        if signatures not in differences:
                            difference = same_operation_difference(left, right)
                            differences[signatures] = {key: value for key, value in difference.items()
                                                       if key not in {'left', 'right'}}
                        difference = {'left': left['id'], 'right': right['id'], **differences[signatures]}
                        kind = ('same_operation_variant' if difference['changed'] else 'historical_reuse')
                        relations.append({'left': left_id, 'right': right_id, 'kind': kind,
                                          'basis': ('jsx_element_syntax_candidate' if a['kind'] == 'jsx_element'
                                                    else 'nominal_operation_candidate'),
                                          'signature': difference['signature'],
                                          'difference': difference})
                        if a['kind'] == 'jsx_element':
                            relations[-1]['unknowns'] = ['component_identity_and_rendering_not_established']
                        continue
                    for first, second, direction in [(left, right, 'seed_producer'),
                                                       (right, left, 'supplement_producer')]:
                        for connection in carrier_connections(first, second):
                            relations.append({'left': left_id, 'right': right_id,
                                              'kind': 'producer_consumer', 'basis': connection['basis'],
                                              'direction': direction, 'connection': connection,
                                              'signature': digest([connection['kind'], connection['port'], direction])})
                    if hit['kind'] in {'call', 'field'}:
                        if shared_producers:
                            payload_key = a['name'], b['name'], producer_basis, shared_producers
                            if payload_key not in producer_payloads:
                                basis, producers = list(producer_basis), list(shared_producers)
                                producer_payloads[payload_key] = {
                                    'kind': 'producer_consumer_candidate', 'basis': basis,
                                    'direction': 'seed_supplies_producer', 'seed_producers': producers,
                                    'signature': digest([a['name'], b['name'], basis, producers]),
                                    'unknowns': ['cross_material_port_compatibility_not_established']}
                            relations.append({'left': left_id, 'right': right_id,
                                              **producer_payloads[payload_key]})
                        if shared_owners:
                            payload_key = a['name'], b['name'], shared_owners
                            if payload_key not in interface_payloads:
                                basis = list(shared_owners)
                                interface_payloads[payload_key] = {
                                    'kind': 'interface_candidate', 'basis': basis,
                                    'signature': digest([a['name'], b['name'], basis]),
                                    'unknowns': ['shared_interface_is_not_a_flow_proof']}
                            relations.append({'left': left_id, 'right': right_id,
                                              **interface_payloads[payload_key]})
            if hit['kind'] == 'declaration':
                for left_id, _ in seed_operations[number]:
                    domain = domains[number][left_id]
                    shared = domain['owners'] & set(
                        [hit['owner'], *hit['input_interfaces'], *hit['result_interfaces']])
                    if shared or hit['name'] in domain['names']:
                        payload_key = 'interface_material', hit['name'], tuple(sorted(shared))
                        source_key = number, left_id, *payload_key
                        if source_key not in source_relations:
                            if payload_key not in source_payloads:
                                source_payloads[payload_key] = {
                                    'kind': 'interface_material', 'basis': 'source_declaration_candidate',
                                    'signature': digest([hit['name'], sorted(shared)]),
                                    'unknowns': ['new_consumer_call_not_constructed',
                                                 'source_query_hint_is_not_a_dynamic_invocation']}
                            relation = {'left': left_id, 'right': None, **source_payloads[payload_key]}
                            source_relations[source_key] = relation
                            relation_keys[id(relation)] = _relation_key(relation)
                        relations.append(source_relations[source_key])
            elif hit['kind'] in {'input_string', 'material'}:
                for left_id, _ in seed_operations[number]:
                    domain = domains[number][left_id]
                    if (hit['name'] in domain['names'] or hit['name'] in seed['query']['fields']
                            or hit['name'] in seed['query']['paths']):
                        payload_key = 'input_material', hit['kind'], hit['name'], tuple(hit['basis'])
                        source_key = number, left_id, *payload_key
                        if source_key not in source_relations:
                            if payload_key not in source_payloads:
                                source_payloads[payload_key] = {
                                    'kind': 'input_material', 'basis': hit['basis'],
                                    'signature': digest([hit['kind'], hit['name']]),
                                    'unknowns': ['input_or_path_hint_is_not_a_dynamic_invocation']}
                            relation = {'left': left_id, 'right': None, **source_payloads[payload_key]}
                            source_relations[source_key] = relation
                            relation_keys[id(relation)] = _relation_key(relation)
                        relations.append(source_relations[source_key])
            if not relations:
                continue
            admitted = True
            key = number, match['view']
            if key not in pairs:
                pairs[key] = {'seed': seed, 'materials': set(), 'relations': {},
                              'projections': set()}
            record = pairs[key]
            record['materials'].update(match['materials'])
            for relation in relations:
                key = (relation_keys[id(relation)] if relation['kind'] in {'input_material', 'interface_material'}
                       else _relation_key(relation))
                record['relations'][key] = relation
            record['projections'].update(match['projections'])
        if not admitted:
            unmatched.append({'view': match['view'], 'source': hit['source'], 'basis': hit['basis']})
    pair_count = len(pairs)
    # Pair accumulators are no longer needed once their material package exists.
    # Preserve insertion order without keeping both full containers alive.
    for key in list(pairs):
        row = pairs.pop(key)
        relation_keys.update((id(relation), key) for key, relation in row['relations'].items())
        packages.append(_package('pair', row['seed'], [{'materials': row['materials']}],
                                 chain(row['seed']['projections'], row['projections']), projections,
                                 list(row['relations'].values()),
                                 projection_facts=projection_facts, fact_tokens=fact_tokens))

    # A portfolio explicitly gathers observed alternatives for one seed focus.
    # Its larger material bag is reported separately from individual pair bags.
    portfolios = defaultdict(list)
    for package in packages:
        if package['kind'] == 'pair':
            for focus in {relation['left'] for relation in package['relations'] if relation['left'] is not None}:
                portfolios[package['seed'], package['seed_view'], focus].append(package)
    variant_domains, full_variants, representative_variants = [], [], []
    alternative_groups, variant_packages = {}, {'behavior_variants_full': {}, 'behavior_variants_representative': {}}
    by_seed = {(seed['carrier'], seed['view']): seed for seed in seeds}
    for (carrier, view, focus), alternatives in sorted(portfolios.items(), key=lambda item: str(item[0])):
        seed = by_seed[carrier, view]
        alternative_ids = tuple(p['id'] for p in alternatives)
        group = carrier, view, alternative_ids
        if group not in alternative_groups:
            chosen = _cover(alternatives)
            portfolios_for_group = []
            for kind, members, destination in [('behavior_variants_full', alternatives, full_variants),
                                                ('behavior_variants_representative', chosen, representative_variants)]:
                supplementary = [{'materials': p['materials']} for p in members]
                ids = {p for member in members for p in member['projections']}
                relations = {relation_keys[id(r)]: r for member in members for r in member['relations']}
                portfolio = _package(kind, seed, supplementary, ids, projections, list(relations.values()),
                                     projection_facts=projection_facts, fact_tokens=fact_tokens)
                portfolio['member_packages'] = sorted(p['id'] for p in members)
                if portfolio['id'] not in variant_packages[kind]:
                    portfolio['focuses'] = []
                    variant_packages[kind][portfolio['id']] = portfolio
                    destination.append(portfolio)
                else:
                    shared = variant_packages[kind][portfolio['id']]
                    assert {key: value for key, value in shared.items() if key != 'focuses'} == portfolio, \
                        'Shared portfolio IDs must preserve every material, member and relation'
                portfolios_for_group.append(variant_packages[kind][portfolio['id']])
            alternative_groups[group] = portfolios_for_group
        portfolios_for_group = alternative_groups[group]
        domain = {'seed': carrier, 'seed_view': view, 'focus': focus,
                  'packages': portfolios_for_group[0]['member_packages'],
                  'representative_packages': portfolios_for_group[1]['member_packages']}
        variant_domains.append(domain)
        for portfolio in portfolios_for_group:
            portfolio['focuses'].append(focus)
    clusters = cluster_packages(packages, projections)
    representatives = [p for cluster in clusters for p in select_representatives(cluster)]
    return {'packages': packages, 'clusters': clusters, 'representatives': representatives,
            'variant_domains': variant_domains,
            'variant_packages': {'full': full_variants, 'representative': representative_variants},
            'unattributed_matches': unmatched,
            'seed_interface_domains': [
                {'seed': seeds[number]['carrier'], 'projection': identity,
                 'names': sorted(domain['names'], key=lambda name: (name is None, name)),
                 'owners': sorted(domain['owners']),
                 'input_or_source_hints': sorted(domain['hints']),
                 'expansion_ids': sorted(domain['lineage'])}
                for number, projection_domains in enumerate(domains)
                for identity, domain in projection_domains.items()],
            'metrics': {'seeds': len(seeds), 'matches': match_count,
                        'operation_comparisons': compared, 'single_packages': len(seeds),
                        'distinct_operation_differences': len(differences),
                        'distinct_source_only_relations': len(source_relations),
                        'pair_packages': pair_count, 'clusters': len(clusters),
                        'conservative_representatives': len(representatives),
                        'variant_domains': len(variant_domains),
                        'distinct_variant_alternative_groups': len(alternative_groups),
                        'stored_full_variant_packages': len(full_variants),
                        'stored_representative_variant_packages': len(representative_variants),
                        'variant_domain_member_pairs': sum(len(d['packages']) for d in variant_domains),
                        'variant_representative_member_pairs': sum(len(d['representative_packages']) for d in variant_domains),
                        'unattributed_matches': len(unmatched)}}
