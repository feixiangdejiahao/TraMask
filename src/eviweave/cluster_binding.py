"""Concrete material bindings underneath shared behavior queries.

Class pairs only select a search domain. A binding names original occurrences
and reads the ranges of those particular views, never the union of a class.
The pair masks are an explicit compact enumeration: each set bit names one
concrete two-view candidate, with no Cartesian-product inference at read time.
"""
from collections import defaultdict
import hashlib
from pathlib import Path

from .behavior_clusters import BehaviorTable
from .pre_slice import covered, merge_ranges
from .relational_alignment import digest, ports
from .slice_behavior import read_behavior_graph


def concrete_pair_masks(memberships, queries):
    """Enumerate all concrete view pairs admitted by the supplied class queries."""
    class_views = {c: {row[0] for row in rows} for c, rows in memberships.items()}
    class_masks = {c: sum(1 << v for v in vs) for c, vs in class_views.items()}
    masks = defaultdict(int)
    for left, right in queries:
        for view in class_views[left]:
            masks[view] |= class_masks[right]
    return dict(masks)


def _supported_origins(table, bits):
    selected = []
    while bits:
        bit = bits & -bits
        selected.append(table.origins[bit.bit_length() - 1])
        bits ^= bit
    return selected


class ClusterBindings:
    """Read exact source occurrences and their correlated condition rows."""

    def __init__(self, memberships, queries, views, sources, materials, conditions=(), local_conditions=()):
        self.memberships = {c: {tuple(row) for row in rows} for c, rows in memberships.items()}
        self.queries = {tuple(pair) for pair in queries}
        self.views, self.sources, self.materials = views, sources, materials
        self.table = BehaviorTable()
        self.conditions = {}
        for row in conditions:
            member = tuple(row['member'])
            self.conditions[member] = row
            self.table.add(row['cluster'], member, {tuple(fact) for fact in row['facts']})
        self.local_table = BehaviorTable()
        self.local_conditions = {}
        for row in local_conditions:
            member = tuple(row['member'])
            self.local_conditions[member] = row
            self.local_table.add(row['cluster'], member, {tuple(fact) for fact in row['facts']})

    def support(self, cluster, conditions):
        """Return joint source-context support; this alone is not local proof."""
        bits = self.table.support(cluster, conditions)
        return _supported_origins(self.table, bits)

    def local_support(self, cluster, conditions):
        """Query facts proven readable in one concrete view, keeping its frontier."""
        bits = self.local_table.support(cluster, conditions)
        return _supported_origins(self.local_table, bits)

    def material(self, view_ids):
        """Read only the named views and explicitly linked auxiliary documents."""
        selected = list(dict.fromkeys(view_ids))
        ranges = defaultdict(list)
        links = defaultdict(list)
        for view in selected:
            row = self.views[view]
            ranges[row['source']].extend(row['ranges'])
            for link in row['material_links']:
                links[link['material']].append({'view': view, **link})
        code = []
        for source, spans in sorted(ranges.items()):
            row = self.sources[source]
            raw = row['text'].encode()
            spans = merge_ranges(spans)
            code.append({'source': source, 'path': row['path'], 'sha256': row['sha256'],
                         'origin': row['origin'], 'ranges': spans,
                         'fragments': [{'range': [a, b], 'text': raw[a:b].decode()} for a, b in spans]})
        return {'views': selected, 'code': code,
                'auxiliary_documents': [{'document': self.materials[identity], 'support': support}
                                        for identity, support in sorted(links.items())]}

    def bind(self, class_pair, members):
        """Bind one actual occurrence on each side of an existing class query.

        Port identities and local order facts describe their original sources.
        Cross-material object sharing and execution order remain obligations for
        a later edit; an interface match alone does not establish these edges.
        """
        class_pair = tuple(class_pair)
        members = [tuple(member) for member in members]
        assert class_pair in self.queries, 'Binding requires an existing class query'
        assert len(members) == 2
        for cluster, member in zip(class_pair, members):
            assert member in self.memberships[cluster], 'Occurrence must belong to its selected class'
        left_condition = self.local_conditions.get(members[0], self.conditions.get(members[0]))
        seed_status = ('not_exported' if left_condition is None else
                       'original_anchor_or_flow_anchor' if left_condition['anchor'] or left_condition['flow_anchor'] else
                       'nonseed_member_in_shared_class')
        return {'class_pair': list(class_pair), 'members': [list(member) for member in members],
                'domain': 'shared_class_member_cartesian_potential_domain',
                'left_member_seed_status': seed_status,
                'condition_scope': 'source_context_not_certified_material_local',
                'material': self.material(member[0] for member in members),
                'conditions': [self.conditions[member] for member in members if member in self.conditions],
                'local_conditions': [self.local_conditions[member] for member in members if member in self.local_conditions],
                'cross_material_binding_status': 'requires_composition'}


def read_cluster_bindings(directory, *, condition_file=None, local_condition_file=None):
    """Parse one frozen export, checking source-coordinate version invariants."""
    directory = Path(directory)
    sources = read_behavior_graph(directory / 'sources.json.gz')
    views = {int(v): row for v, row in read_behavior_graph(directory / 'views.json.gz').items()}
    for source, row in sources.items():
        assert hashlib.sha256(row['text'].encode()).hexdigest() == row['sha256'], (source, 'source version')
    for view, row in views.items():
        assert row['sha256'] == sources[row['source']]['sha256'], (view, 'view source version')
        assert all(0 <= a < b <= len(sources[row['source']]['text'].encode()) for a, b in row['ranges']), (view, 'source ranges')
    memberships = {int(c): rows for c, rows in read_behavior_graph(directory / 'memberships.json.gz').items()}
    for rows in memberships.values():
        assert all(views[v]['source'] == source for v, source, _ in rows), 'Occurrence source must match its view'
    conditions = [] if condition_file is None else read_behavior_graph(Path(condition_file))
    local = [] if local_condition_file is None else read_behavior_graph(Path(local_condition_file))
    member_sets = {c: {tuple(member) for member in rows} for c, rows in memberships.items()}
    for row in [*conditions, *local]:
        assert tuple(row['member']) in member_sets[row['cluster']], 'Condition must belong to its named class'
    return ClusterBindings(memberships, read_behavior_graph(directory / 'queries.json.gz'), views, sources,
                           read_behavior_graph(directory / 'documents.json.gz'), conditions, local)


def local_condition_row(index, cluster_index, record, view, visible_members):
    """Project source facts to readable material, retaining every frontier reason.

    This function has no source-operation cache. The view's ranges and actual
    member set determine which dependency, identity and order facts are local.
    """
    source, operation = record['key']
    op = index.operations[record['key']]
    spans = view['ranges']
    frontier = []
    rows = []

    def readable(span):
        return span is not None and covered(*span, spans)

    def endpoint(key):
        key = tuple(key)
        return key in visible_members and readable(index.operations[key]['expression_range'])

    def definition_context(port, owner_source):
        missing = []
        definitions = set(port['definition_versions'])
        definitions.update(d for read in port['reads'] for d in read['definition_versions'])
        for identity in sorted(definitions):
            definition = index.definitions[owner_source, identity]
            for field in ('range', 'value_range'):
                span = definition[field]
                if span is not None and not readable(span):
                    missing.append({'source': owner_source, 'range': span, 'kind': field, 'definition': identity})
        return missing

    endpoint_contexts = {}

    def endpoint_context(key):
        key = tuple(key)
        if key not in endpoint_contexts:
            operation = index.operations[key]
            missing = []
            if not endpoint(key):
                missing.append({'source': key[0], 'range': operation['expression_range'], 'kind': 'operation_expression'})
            for port in ports(operation):
                missing.extend(definition_context(port, key[0]))
            for guard in operation['guards']:
                if not readable(guard['range']):
                    missing.append({'source': key[0], 'range': guard['range'], 'kind': 'guard'})
            endpoint_contexts[key] = missing
        return endpoint_contexts[key]

    port_rows = {p['role']: p for p in ports(op)}
    port_local = {}
    for role, port in port_rows.items():
        missing = []
        if not readable(port['range']):
            missing.append({'source': source, 'range': port['range'], 'kind': 'port_expression'})
        missing.extend(definition_context(port, source))
        port_local[role] = not missing
        if missing:
            frontier.append({'kind': 'port_definition_context', 'role': role, 'outside_view': missing})
    input_properties = []
    for role, descriptions in cluster_index.value_shapes(record['key']):
        port = port_rows[role]
        local = []
        if readable(port['range']):
            local.append(descriptions[0])
        if len(descriptions) == 2:
            definition = index.definitions[source, port['definition_versions'][0]]
            if readable(definition['value_range']):
                local.append(descriptions[1])
        if local:
            rows.append((('input', role), local))
            input_properties.append((role, local))
    relations = {}
    for name, address in [('identity_relations', 'identity'), ('value_relations', 'numeric_relation')]:
        local = []
        for a, b, value in record[name]:
            if port_local[a] and port_local[b]:
                local.append((a, b, value))
                rows.append(((address, a, b), value))
            else:
                frontier.append({'kind': address, 'roles': [a, b], 'value': value,
                                 'reason': 'port_definition_context_outside_view'})
        relations[name] = local
    literals = []
    for a, b, path, ak, bk, value in cluster_index.literal_relations(record['key']):
        if port_local[a] and port_local[b]:
            literals.append((a, b, path, ak, bk, value))
            rows.append((('literal_relation', a, b, path, ak, bk), value))
        else:
            frontier.append({'kind': 'literal_relation', 'roles': [a, b], 'path': path,
                             'value': value, 'reason': 'port_definition_context_outside_view'})
    edges = {}
    for direction in ('inputs', 'outputs'):
        local = []
        for role, other in record[direction]:
            missing = endpoint_context(record['key']) + endpoint_context(other)
            if not missing:
                local.append((role, other))
                if role != 'callee':
                    rows.append(((direction, role, *index.descriptor(other)), True))
            else:
                frontier.append({'kind': direction, 'role': role, 'endpoint': other,
                                 'range': index.operations[tuple(other)]['expression_range'],
                                 'outside_view': missing,
                                 'reason': 'operation_or_dependency_context_not_readable_in_view'})
        edges[direction] = local
    order = []
    for state in record['consumer_state']:
        consumer, event, position, *certainty = state
        missing = endpoint_context(consumer) + endpoint_context(event)
        if endpoint(consumer) and endpoint(event):
            order.append(state)
            rows.append((('order', index.descriptor(consumer), index.descriptor(event)), (position, *certainty)))
            if missing:
                frontier.append({'kind': 'order_dependency_context', 'source_context': state,
                                 'outside_view': missing,
                                 'reason': 'lexical_order_visible_but_receiver_or_guard_context_outside_view'})
        else:
            frontier.append({'kind': 'order', 'source_context': state,
                             'outside_view': missing,
                             'reason': 'operation_or_dependency_context_not_readable_in_view'})
    guards = []
    for guard in op['guards']:
        if readable(guard['range']):
            guards.append(guard)
            rows.append((('guard', cluster_index.skeleton(source, guard['range'])), guard['polarity']))
        else:
            frontier.append({'kind': 'guard', 'source': source, 'source_context': guard,
                             'reason': 'guard_not_readable_in_view'})
    for frame in op['frames']:
        frontier.append({'kind': 'frame_context', 'source_context': frame,
                         'reason': 'frame_has_no_material_local_fact_proof'})
    return {'member': [record['view'], source, operation], 'facts': sorted({(digest(a), digest(v)) for a, v in rows}),
            'condition_scope': 'view_local_with_explicit_frontier',
            'operation_readable': endpoint(record['key']), 'input_properties': input_properties,
            'order_interpretation': 'Static lexical ordering with original possibility/identity qualifiers; no runtime object identity or effect proof. Missing endpoint context remains a frontier condition.',
            **relations, 'literal_relations': literals, **edges, 'consumer_state': order,
            'guards': guards, 'frontier_conditions': frontier}
