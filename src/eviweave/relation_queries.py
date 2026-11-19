"""Factored, rooted-port queries over original conditional behavior rows.

Classes share a difference skeleton; profiles share its exact bindings. Members
remain original (view, source, operation) occurrences. A transfer query borrows
an existing edge through one aligned endpoint, without claiming that the new
cross-material connection occurred historically.
"""
from collections import defaultdict

from .directed_index import _aliases, _canonical
from .relational_alignment import digest


class _APIs:
    """Small source-backed identities, deliberately short of method dispatch."""

    def __init__(self, index):
        self.index, self.cache, self.import_ranges = index, {}, {}
        for source, (graph, behavior) in index.sources.items():
            ranges, pending = [], [graph.root]
            while pending:
                node = pending.pop()
                if node.type in {'import_statement', 'import_from_statement',
                                 'import_spec', 'use_declaration'}:
                    relative, aliases = False, _aliases([graph.text(node)])
                    if behavior.suffix == '.py':
                        aliases = {}
                        module = node.child_by_field_name('module_name')
                        relative = module is not None and module.type == 'relative_import'
                        for item in node.children_by_field_name('name'):
                            name_node, alias_node = item.child_by_field_name('name'), item.child_by_field_name('alias')
                            name = graph.text(item if name_node is None else name_node)
                            alias = None if alias_node is None else graph.text(alias_node)
                            if module is None:
                                # ``import os.path`` binds os; ``as p`` binds
                                # p to os.path. No second parser is needed.
                                aliases[alias or name.split('.')[0]] = name if alias else name.split('.')[0]
                            else:
                                aliases[alias or name] = graph.text(module) + '.' + name
                    ranges.append((node.start_byte, node.end_byte, aliases, relative,
                                   graph.text(node)))
                else:
                    pending.extend(node.named_children)
            self.import_ranges[source] = ranges

    def get(self, key, active=()):
        if key in self.cache:
            return self.cache[key]
        source, _ = key
        graph, behavior = self.index.sources[source]
        op = self.index.operations[key]
        spelling = op['name'] if op['callee'] is None else op['callee']['text']
        status, basis, identity = 'nominal', 'unresolved_callee', None
        hints = {}
        definitions = set() if op['callee'] is None else set(op['callee']['definition_versions'])
        if op['targets']:
            targets = {target['scope'] for target in op['targets']}
            matches = {}
            for target in op['targets']:
                scope = graph.scopes[target['scope']]
                matched = {definition for definition in definitions
                           if self.index.definitions[source, definition]['statement'] == scope['header']}
                if matched:
                    matches[target['scope']] = matched
            if len(targets) == len(matches) == 1 and next(iter(matches.values())) == definitions:
                scope, names = graph.scopes[next(iter(matches))], []
                while scope['parent'] is not None:
                    names.append(scope['name'])
                    scope = graph.scopes[scope['parent']]
                identity = [op['kind'], 'declaration', [[graph.source['path'], list(reversed(names))]]]
                status, basis = 'resolved', 'reaching_lexical_declaration'
            else:
                hints['lexical_candidates'] = sorted(targets)
                hints['reaching_callee_definitions'] = sorted(definitions)
                basis = 'lexical_candidate_not_established_by_reaching_definitions'
        if identity is None and op['callee'] is not None:
            head = spelling.replace('::', '.').split('.')[0]
            definitions = {identity for read in [op['callee'], *op['callee']['reads']]
                           if read['text'] == head for identity in read['definition_versions']}
            targets, supported = set(), set()
            for definition in definitions:
                left, right = self.index.definitions[source, definition]['range']
                for start, end, aliases, relative, statement in self.import_ranges[source]:
                    if start <= left and right <= end and head in aliases:
                        if relative:
                            hints.setdefault('relative_import_context', []).append({
                                'statement': statement, 'path': graph.source['path'], 'range': [start, end]})
                            basis = 'relative_import_context_not_resolved'
                        else:
                            targets.add(_canonical(spelling, aliases))
                            supported.add(definition)
            if definitions and supported == definitions and len(targets) == 1:
                identity = [op['kind'], 'import', targets.pop()]
                status, basis = 'resolved', 'explicit_import'
            elif behavior.suffix == '.go' and '.' in spelling and graph._binding(op['scope'], head) == (0, head):
                # Go package identifiers are namespaces, not first-class
                # assignable values. The local scope still may shadow them.
                namespaces = {_canonical(spelling, aliases)
                              for _, _, aliases, _, _ in self.import_ranges[source] if head in aliases}
                if len(namespaces) == 1:
                    identity = [op['kind'], 'import', namespaces.pop()]
                    status, basis = 'resolved', 'package_namespace'
        if identity is None and key not in active and op['receiver'] is not None:
            producers = {other for role, other in self.index.feature(key)['inputs']
                         if role == 'receiver' and other != key and other not in active}
            origins = [self.get(other, (*active, key)) for other in sorted(producers)]
            if origins and all(origin['status'] != 'nominal' for origin in origins):
                identity = [op['kind'], 'produced_receiver', op['name'],
                            sorted(origin['key'] for origin in origins)]
                status, basis = 'provenance', 'receiver_producer'
        if identity is None:
            # The source/scope distinguish unresolved identities, while lookup
            # below retains a separate, explicitly unproved nominal query.
            identity = [op['kind'], 'nominal', op['name'], source, op['scope']]
        result = {'key': digest(identity), 'identity': identity, 'status': status,
                  'basis': basis, 'spelling': spelling,
                  'hints': hints,
                  'name': op['name'], 'kind': op['kind'],
                  'lookup': digest(['nominal', op['kind'], op['name']]) if status == 'nominal'
                  else digest(identity)}
        self.cache[key] = result
        return result


def _port_paths(index, consumer, role, edge_ids):
    """Retain the source subgraph connecting each producer to this one port."""
    outgoing, todo, seen = defaultdict(list), [], set()
    for before, edge in index.incoming[consumer]:
        if edge['evidence'].get('port', 'result') == role:
            outgoing[before].append((consumer, edge_ids[id(edge)]))
            todo.append(before)
    while todo:
        current = todo.pop()
        if current in seen or current in index.operations:
            continue
        seen.add(current)
        for before, edge in index.incoming[current]:
            outgoing[before].append((current, edge_ids[id(edge)]))
            todo.append(before)
    paths = {}
    for producer in outgoing.keys() & index.operations.keys():
        todo, reached, support = [producer], set(), set()
        while todo:
            current = todo.pop()
            if current in reached:
                continue
            reached.add(current)
            for after, identity in outgoing[current]:
                support.add(identity)
                todo.append(after)
        paths[producer] = sorted(support)
    return paths


def build_relation_queries(comparison, *, lift_flow=True):
    """Index classes and support domains, never concrete member-pair products.

    Explicit anchors initiate queries. ``lift_flow`` additionally admits their
    existing flow anchors; disabling it preserves every member and edge while
    limiting independent queries to the original anchors.
    """
    index, apis = comparison.index, _APIs(comparison.index)
    members, profiles, classes = [], {}, {}
    occurrence_profiles, profile_codes, class_codes = {}, {}, {}
    endpoint_supports, support_codes = {}, {}
    by_lookup, seed_profiles = defaultdict(set), defaultdict(set)
    by_name, seed_names, nominal_profiles, nominal_seeds = [defaultdict(set) for _ in range(4)]

    def profile_for(record):
        key = record['key']
        selected_endpoints = tuple(
            (direction, role, other, apis.get(other)['key'])
            for direction in ('inputs', 'outputs') for role, other in record[direction]
            if (record['view'], *other) in comparison.by_member)
        cache_key = key, tuple(sorted(record['roles'], key=repr)), selected_endpoints
        if cache_key in occurrence_profiles:
            return occurrence_profiles[cache_key]
        api = apis.get(key)
        facets = [{'address': list(address), 'exact': exact, 'shape': shape}
                  for address, (exact, shape) in sorted(comparison.deltas.facets(record).items(),
                                                       key=lambda row: repr(row[0]))]
        endpoints, incidences, semantic_endpoints = defaultdict(list), defaultdict(set), []
        for direction, role, other, _ in selected_endpoints:
            incidences[other].add((direction, role))
        # A root neighborhood is a star over named ports. Sorting each
        # endpoint's API and incidence set canonically labels its topology;
        # source positions never break a semantic tie. Tied endpoints occur at
        # exactly the same ports and are interchangeable in this representation.
        endpoint_order = sorted(incidences, key=lambda other: (
            apis.get(other)['lookup'], apis.get(other)['status'], tuple(sorted(incidences[other]))))
        endpoint_names = {other: number for number, other in enumerate(endpoint_order)}
        for direction, role, other, _ in selected_endpoints:
            endpoint_api = apis.get(other)
            endpoint = endpoint_names[other]
            semantic = endpoint_api['lookup'], endpoint_api['status'], endpoint
            endpoints[direction, role].append(semantic)
            semantic_endpoints.append({'direction': direction, 'port': role,
                                       'api': endpoint_api['lookup'], 'status': endpoint_api['status'],
                                       'endpoint': endpoint})
        semantic_endpoints.sort(key=lambda row: (row['direction'], row['port'], row['api'],
                                                 row['status'], row['endpoint']))
        for address, others in sorted(endpoints.items()):
            facets.append({'address': ['endpoint_api', *address],
                           'exact': digest(sorted(others)), 'shape': digest(sorted(others))})
        shape = digest([[row['address'], row['shape']] for row in facets])
        class_code = api['key'], shape
        class_id = class_codes.setdefault(class_code, str(len(class_codes)))
        exact = digest([[row['address'], row['exact']] for row in facets])
        profile_id = profile_codes.setdefault((class_id, exact), str(len(profile_codes)))
        if class_id not in classes:
            classes[class_id] = {'api': api, 'shape': shape, 'profiles': []}
        if profile_id not in profiles:
            profiles[profile_id] = {'class': class_id, 'exact': exact, 'facets': facets,
                                    'endpoint_relations': semantic_endpoints,
                                    'members': []}
            classes[class_id]['profiles'].append(profile_id)
        support_id = support_codes.setdefault(selected_endpoints, str(len(support_codes)))
        if support_id not in endpoint_supports:
            endpoint_supports[support_id] = [
                {'direction': direction, 'port': role, 'key': list(other), 'api': api}
                for direction, role, other, api in selected_endpoints]
        occurrence_profiles[cache_key] = profile_id, support_id
        return profile_id, support_id

    for record in comparison.records:
        key, api = record['key'], apis.get(record['key'])
        profile_id, support_id = profile_for(record)
        identity = len(members)
        members.append({'view': record['view'], 'key': list(key), 'profile': profile_id,
                        'endpoint_support': support_id,
                        'anchor': record['anchor'], 'flow_anchor': record['flow_anchor']})
        profiles[profile_id]['members'].append(identity)
        by_lookup[api['lookup']].add(profile_id)
        name = api['kind'], api['name']
        by_name[name].add(profile_id)
        if api['status'] == 'nominal':
            nominal_profiles[name].add(profile_id)
        if record['anchor'] or (lift_flow and record['flow_anchor']):
            seed_profiles[api['lookup']].add(profile_id)
            seed_names[name].add(profile_id)
            if api['status'] == 'nominal':
                nominal_seeds[name].add(profile_id)

    # Source graph edges are shared once. An operation relation refers to the
    # original graph, rather than duplicating its path for each historical view.
    graph_edges, graph_edge_ids = [], {}
    for after, incoming in index.incoming.items():
        for before, edge in incoming:
            identity = len(graph_edges)
            graph_edges.append(edge)
            graph_edge_ids[id(edge)] = identity
    edge_rows, edge_codes, path_cache = {}, {}, {}
    endpoint_profiles = defaultdict(lambda: {'producer': set(), 'consumer': set()})
    for record in comparison.records:
        source, consumer = record['key']
        consumer_profile, _ = profile_for(record)
        for role, producer in record['inputs']:
            producer_record = comparison.by_member.get((record['view'], *producer))
            if role == 'callee' or producer_record is None:
                continue
            code = (*producer, consumer, role)
            edge_id = edge_codes.setdefault(code, str(len(edge_codes)))
            if edge_id not in edge_rows:
                cache_key = record['key'], role
                if cache_key not in path_cache:
                    path_cache[cache_key] = _port_paths(index, record['key'], role, graph_edge_ids)
                support = path_cache[cache_key][producer]
                evidence = [graph_edges[identity] for identity in support]
                edge_rows[edge_id] = {
                    'source': source, 'producer': list(producer),
                    'consumer': [source, consumer], 'port': role, 'kind': 'static_dependency_to_port',
                    'producer_api': apis.get(producer), 'consumer_api': apis.get(record['key']),
                    'root_graph_edges': support, 'views': set(),
                    'conditions': sorted({edge['condition'] for edge in evidence}),
                    'certainty': sorted({edge['certainty'] for edge in evidence}),
                    'unknowns': sorted({unknown for edge in evidence for unknown in edge['unknowns']} |
                                       {'dependency_does_not_establish_value_identity'}),
                    'execution': 'not_established'}
            edge_rows[edge_id]['views'].add(record['view'])
            endpoint_profiles[edge_id]['producer'].add(
                profile_for(producer_record)[0])
            endpoint_profiles[edge_id]['consumer'].add(consumer_profile)

    query_domains, left_domain_sources = {}, {}
    left_domain_postings_read = 0

    def add_query(kind, relation, left, right, edge_id=None):
        nonlocal left_domain_postings_read
        code = digest([kind, relation])
        if code not in query_domains:
            query_domains[code] = {
                'id': code, 'kind': kind, 'relation': relation,
                'left_profiles': set(), 'right_profiles': set(), 'historical_support': set(),
                'left_selection': 'anchor_or_flow_anchor' if lift_flow else 'anchor',
                'difference_mode': 'joint_root_port_facets',
                'unknowns': ['cross_material_connection_not_established'] if kind == 'relation_transfer' else []}
            left_domain_sources[code] = []
        query = query_domains[code]
        if all(left is not previous for previous in left_domain_sources[code]):
            query['left_profiles'].update(left)
            left_domain_sources[code].append(left)
            left_domain_postings_read += len(left)
        query['right_profiles'].update(right)
        if edge_id is not None:
            query['historical_support'].add(edge_id)
        if relation['api_status'] == 'nominal':
            query['unknowns'] = sorted(set(query['unknowns']) | {'api_correspondence_not_established'})
        elif relation['api_status'] == 'provenance':
            query['unknowns'] = sorted(set(query['unknowns']) | {'receiver_dispatch_not_established'})

    for lookup, left in sorted(seed_profiles.items()):
        example = classes[profiles[next(iter(left))]['class']]['api']
        if example['status'] == 'nominal':
            continue
        add_query('root', {'direction': 'root', 'port': 'root', 'api': lookup,
                           'api_status': example['status']}, left, by_lookup[lookup])
    # An unresolved endpoint may correspond to a resolved one. The nominal
    # bridge is a separate query and never merges their identity classes.
    for name, left in nominal_seeds.items():
        add_query('root', {'direction': 'root', 'port': 'root', 'api': list(name),
                           'api_status': 'nominal', 'basis': 'nominal_seed'}, left, by_name[name])
    for name, right in nominal_profiles.items():
        left = seed_names[name] - nominal_seeds[name]
        if left:
            add_query('root', {'direction': 'root', 'port': 'root', 'api': list(name),
                               'api_status': 'nominal', 'basis': 'nominal_donor'}, left, right)
    for edge_id, edge in edge_rows.items():
        for endpoint, other, direction in [('producer', 'consumer', 'output'),
                                            ('consumer', 'producer', 'input')]:
            api = edge[endpoint + '_api']
            name = api['kind'], api['name']
            candidates = []
            if api['status'] == 'nominal':
                candidates.append((seed_names[name], 'nominal', 'nominal_historical_endpoint'))
            else:
                candidates.append((seed_profiles.get(api['lookup'], set()), api['status'], 'endpoint_identity'))
                candidates.append((nominal_seeds[name], 'nominal', 'nominal_seed'))
            for left, status, basis in candidates:
                if not left:
                    continue
                add_query('relation_transfer', {
                    'direction': direction, 'port': edge['port'], 'kind': edge['kind'],
                    'api': api['lookup'], 'api_status': status, 'basis': basis,
                    'other_api': edge[other + '_api']['key'], 'historical_endpoint': other},
                    left, endpoint_profiles[edge_id][other], edge_id)
    for edge_id, edge in edge_rows.items():
        edge['views'] = sorted(edge['views'], key=str)
        for endpoint in ('producer', 'consumer'):
            edge[endpoint + '_profiles'] = sorted(endpoint_profiles[edge_id][endpoint], key=int)
    queries = list(query_domains.values())
    for query in queries:
        for field in ('left_profiles', 'right_profiles', 'historical_support'):
            query[field] = sorted(query[field], key=int)
    return {'members': members, 'profiles': profiles, 'classes': classes,
            'endpoint_supports': endpoint_supports,
            'queries': queries, 'historical_edges': edge_rows, 'graph_edges': graph_edges,
            'metrics': {'members': len(members), 'profiles': len(profiles), 'classes': len(classes),
                        'queries': len(queries), 'historical_edges': len(edge_rows),
                        'operation_role_profiles_computed': len(occurrence_profiles),
                        'endpoint_support_domains': len(endpoint_supports),
                        'left_domain_postings_read': left_domain_postings_read,
                        'anchor_members': sum(row['anchor'] for row in members),
                        'flow_anchor_members': sum(row['flow_anchor'] for row in members),
                        'initiating_members': sum(row['anchor'] or (lift_flow and row['flow_anchor'])
                                                  for row in members),
                        'lift_flow': lift_flow,
                        'concrete_pairs_materialized': 0}}


def select_members(result, profile_ids, conditions=(), *, seed_only=False):
    """Intersect exact facet conditions within each original supporting row.

    A condition is ``[address, exact_hash]`` from a profile's facets. Conditions
    never join facts across profiles, historical scenes, or query sides.
    """
    required = {(digest(address), value) for address, value in conditions}
    selected = []
    for identity in profile_ids:
        profile = result['profiles'][str(identity)]
        facts = {(digest(row['address']), row['exact']) for row in profile['facets']}
        if required <= facts:
            selected.extend(member for member in profile['members']
                            if not seed_only or result['members'][member]['anchor']
                            or result['members'][member]['flow_anchor'])
    return selected


def select_query_members(result, query, side, conditions=()):
    """Select one side; a new combination need not share a historical view."""
    selected = select_members(result, query[side + '_profiles'], conditions)
    if side == 'left':
        return [identity for identity in selected
                if result['members'][identity]['anchor'] or (
                    query['left_selection'] == 'anchor_or_flow_anchor'
                    and result['members'][identity]['flow_anchor'])]
    if query['kind'] == 'root':
        return selected
    endpoint = query['relation']['historical_endpoint']
    supported = defaultdict(set)
    for identity in query['historical_support']:
        edge = result['historical_edges'][identity]
        supported[tuple(edge[endpoint])].update(edge['views'])
    return [identity for identity in selected
            if result['members'][identity]['view'] in supported[tuple(result['members'][identity]['key'])]]


def align_members(comparison, result, left, right):
    """Low-level root alignment, including unseeded historical anchor members.

    The caller selects corresponding roots. Query admission and seed support
    belong to ``align_query_members`` rather than this difference operation.
    """
    aa, bb = [result['members'][identity] for identity in (left, right)]
    a, b = [comparison.by_member[row['view'], *row['key']] for row in (aa, bb)]
    apis = [result['classes'][result['profiles'][row['profile']]['class']]['api'] for row in (aa, bb)]
    assert apis[0]['key'] == apis[1]['key'] or (
        'nominal' in {api['status'] for api in apis}
        and (apis[0]['kind'], apis[0]['name']) == (apis[1]['kind'], apis[1]['name'])
    ), 'Different root APIs require align_query_members at the historical anchor'
    endpoint_facets = [{tuple(facet['address']): facet for facet in result['profiles'][row['profile']]['facets']
                        if facet['address'][0] == 'endpoint_api'} for row in (aa, bb)]
    endpoint_difference = []
    for address in sorted(endpoint_facets[0].keys() | endpoint_facets[1].keys()):
        old, new = [facets.get(address) for facets in endpoint_facets]
        if old != new:
            endpoint_difference.append({'address': list(address), 'left': old, 'right': new})
    return {'left': left, 'right': right,
            'api_correspondence': 'source_backed' if apis[0]['key'] == apis[1]['key']
            and apis[0]['status'] == 'resolved' else 'not_established',
            'difference': comparison.deltas.difference(a, b),
            'endpoint_api_difference': endpoint_difference,
            'source_edits': comparison.deltas.syntax_difference(a['key'], b['key']),
            'execution': 'not_established'}


def align_query_members(comparison, result, query, left, right):
    """Align roots at the historical anchor, then expose its transferable edge.

    A producer seed is compared with the historical producer, even though the
    query's right material is its consumer. The dual case aligns consumers.
    Multiple supporting anchor occurrences remain explicit alternatives.
    """
    seed, donor = [result['members'][identity] for identity in (left, right)]
    assert seed['profile'] in query['left_profiles'] and (
        seed['anchor'] or (query['left_selection'] == 'anchor_or_flow_anchor' and seed['flow_anchor']))
    assert donor['profile'] in query['right_profiles']
    if query['kind'] == 'root':
        return {**align_members(comparison, result, left, right),
                'query': query['id'], 'unknowns': query['unknowns']}
    endpoint = query['relation']['historical_endpoint']
    anchor_endpoint = 'producer' if endpoint == 'consumer' else 'consumer'
    transfers = []
    for edge_id in query['historical_support']:
        edge = result['historical_edges'][edge_id]
        if edge[endpoint] != donor['key'] or donor['view'] not in edge['views']:
            continue
        anchors = [identity for identity in select_members(result, edge[anchor_endpoint + '_profiles'])
                   if result['members'][identity]['view'] == donor['view']
                   and result['members'][identity]['key'] == edge[anchor_endpoint]]
        for historical_anchor in anchors:
            transfers.append({'historical_edge': edge_id, 'historical_anchor': historical_anchor,
                              'other_endpoint': right, 'port': edge['port'], 'kind': edge['kind'],
                              'alignment': align_members(comparison, result, left, historical_anchor),
                              'graph_edge_support': edge['root_graph_edges'],
                              'unknowns': sorted(set(query['unknowns']) | set(edge['unknowns'])),
                              'new_connection': 'not_established'})
    assert transfers, 'A selected transfer must retain a jointly supported historical edge'
    return {'query': query['id'], 'left': left, 'right': right, 'transfers': transfers,
            'execution': 'not_established'}
