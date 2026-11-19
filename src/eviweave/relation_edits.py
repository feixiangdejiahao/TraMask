"""Port-local edit requests with correlated, concrete material supports.

The search unit is an edit at one actual Agent operation, rather than a pair of
whole tests.  Shape sharing never establishes execution equivalence.  Concrete
values, source occurrences and unclosed context remain in support rows.
"""
from collections import defaultdict
from itertools import product
import hashlib
import re

from .anchors import _call_name, _parser
from .directed_index import ANONYMOUS, ASSIGNMENTS, DECLARATIONS, _aliases, _canonical, _grammar, _member_parts, _single
from .pre_slice import covered, merge_ranges
from .relational_alignment import digest


_OBSERVE = re.compile(r'^(?:assert.*|expect.*|require|print.*|equal.*|.*equal|.*error|.*nil|.*true|.*false)$', re.I)
_NUMBERS = {'integer', 'float', 'int_literal', 'float_literal', 'integer_literal', 'number'}
_STRINGS = {'string', 'string_literal', 'raw_string_literal', 'interpreted_string_literal', 'template_string', 'concatenated_string'}
_REFERENCES = {'identifier', 'type_identifier', 'field_identifier', 'property_identifier', 'package_identifier'}
_SELECTORS = {'attribute', 'field', 'property', 'index', 'subscript', 'key', 'function', 'constructor', 'type'}
_TEST_FRAMEWORK = re.compile(r'^(?:pytest(?:\.|$)|unittest(?:\.|$)|(?:github\.com/)?stretchr/testify/(?:assert|require)(?:\.|$)|@jest/globals(?:\.|$)|vitest(?:\.|$))')


class RelationEditIndex:
    def __init__(self, bindings, eligible_regions, carrier_scope='body'):
        assert carrier_scope in {'body', 'slice'}
        self.bindings = bindings
        self.eligible = eligible_regions
        self.carrier_scope = carrier_scope
        self.raw = {source: row['text'].encode() for source, row in bindings.sources.items()}
        self.trees, self.aliases, self.rebindings, self.metadata, self.shapes = {}, {}, {}, {}, {}
        self.typed_test_receivers = {}
        self.port_profiles, self.setup_profiles, self.consumer_profiles = {}, {}, {}
        self.rows = bindings.conditions
        self.local = bindings.local_conditions
        self.source_rows = {}
        for member, row in self.rows.items():
            self.source_rows.setdefault(member[1:], row)
        self.view_carriers = defaultdict(set)
        if carrier_scope == 'slice':
            for member in self.rows:
                self.view_carriers[member[0]].update(self.body_carriers(member))
        self.view_costs = {}
        self.member_costs = {}
        self.view_file_hashes = {}
        for view, row in bindings.views.items():
            documents = {link['material'] for link in row['material_links']}
            self.view_file_hashes[view] = {hashlib.sha256(bindings.materials[d]['text'].encode()).hexdigest()
                                           for d in documents if bindings.materials[d]['kind'] == 'file'}
            self.view_costs[view] = (sum(b-a for a, b in merge_ranges(row['ranges'])) +
                                     sum(len(bindings.materials[d]['text'].encode()) for d in documents))

    def tree(self, source):
        if source not in self.trees:
            raw = self.raw[source]
            root = _parser(_grammar(self.bindings.sources[source]['path'])).parse(raw).root_node
            self.trees[source] = root
            pending, imports, rebindings, typed_parameters = [root], [], [], []

            def scope(node):
                while node is not None and node.type not in DECLARATIONS | ANONYMOUS:
                    node = node.parent
                return (0, len(raw)) if node is None else (node.start_byte, node.end_byte)

            while pending:
                node = pending.pop()
                if node.type in {'import_statement', 'import_from_statement', 'import_spec', 'use_declaration'}:
                    imports.append(raw[node.start_byte:node.end_byte].decode())
                else:
                    pending.extend(node.named_children)
                if node.type in ASSIGNMENTS:
                    left = next((node.child_by_field_name(f) for f in ('left', 'name', 'pattern')
                                 if node.child_by_field_name(f) is not None), None)
                    name = _single(raw, left)
                    if name is not None:
                        rebindings.append((name, *scope(node.parent)))
                if node.type in DECLARATIONS | ANONYMOUS:
                    parameters = node.child_by_field_name('parameters')
                    if parameters is not None:
                        for declaration in parameters.named_children:
                            type_node = declaration.child_by_field_name('type')
                            names = declaration.children_by_field_name('name')
                            if type_node is not None:
                                typed_parameters.extend((raw[name.start_byte:name.end_byte].decode(),
                                                         raw[type_node.start_byte:type_node.end_byte].decode(),
                                                         node.start_byte, node.end_byte) for name in names)
                        todo = [parameters]
                        while todo:
                            parameter = todo.pop()
                            if parameter.type == 'identifier':
                                rebindings.append((raw[parameter.start_byte:parameter.end_byte].decode(),
                                                   node.start_byte, node.end_byte))
                            else:
                                todo.extend(parameter.named_children)
            self.aliases[source] = _aliases(imports)
            self.rebindings[source] = rebindings
            self.typed_test_receivers[source] = [(name, left, right) for name, spelling, left, right in typed_parameters
                if (match := re.fullmatch(r'\*?(\w+)\.(?:T|B|TB|F)', spelling)) is not None and
                self.aliases[source].get(match[1]) == 'testing']
        return self.trees[source]

    def syntax_shape(self, source, span):
        key = source, tuple(span)
        if key in self.shapes:
            return self.shapes[key]
        raw = self.raw[source]
        node = self.tree(source).descendant_for_byte_range(span[0], span[1])
        names = {}

        def shape(current, selector=False):
            text = raw[current.start_byte:current.end_byte].decode()
            kind = current.type
            if kind in _REFERENCES:
                return [kind, text if selector else names.setdefault(text, len(names))]
            if kind in _NUMBERS:
                return [kind, text if selector else '$number']
            if kind in _STRINGS:
                opaque = any(mark in text for mark in ('\\n', '\n', '{', '}', ';', '\\x1b', '(module'))
                byte_prefix = bool(re.match(r'(?i)^[rubf]*b[rubf]*[\'\"]', text))
                return [kind, 'bytes' if byte_prefix else 'text', text if selector or opaque else '$string']
            children = []
            for number, child in enumerate(current.children):
                field = current.field_name_for_child(number)
                if child.is_named:
                    children.append([field, shape(child, selector or field in _SELECTORS)])
                elif raw[child.start_byte:child.end_byte].strip():
                    children.append(['token', raw[child.start_byte:child.end_byte].decode()])
            return [kind, children]

        result = shape(node)
        self.shapes[key] = result
        return result

    def operation(self, key):
        key = tuple(key)
        if key in self.metadata:
            return self.metadata[key]
        source, identity = key
        row = self.source_rows[key]
        begin, end = row['operation_range']
        node = self.tree(source).descendant_for_byte_range(begin, end)
        raw = self.raw[source]
        kind = identity.rsplit(':', 3)[-3]
        name = _call_name(raw, node) if kind == 'call' else None
        spelling, status = name, 'nominal'
        if kind == 'call':
            callee = node.child_by_field_name('function') or node.child_by_field_name('constructor')
            if callee is not None:
                spelling = raw[callee.start_byte:callee.end_byte].decode()
        if name is None:
            _, name = _member_parts(raw, node)
        if name is None:
            name = kind
        aliases = self.aliases[source]
        head = None if spelling is None else spelling.split('.')[0]
        rebound = any(name == head and left <= begin < right for name, left, right in self.rebindings[source])
        if spelling is not None and head in aliases and not rebound:
            family = [kind, 'import', _canonical(spelling, aliases)]
            status = 'import'
        else:
            family = [kind, 'nominal', name]
            if rebound:
                status = 'rebound_import_spelling'
        observation_basis = 'assert_syntax' if node.type == 'assert_statement' else None
        parent = node.parent
        while parent is not None and parent.type not in DECLARATIONS | ANONYMOUS:
            if parent.type == 'assert_statement':
                observation_basis = 'assert_syntax'
                break
            if parent.type in {'call', 'call_expression'}:
                callee = parent.child_by_field_name('function')
                if callee is not None:
                    text = raw[callee.start_byte:callee.end_byte].decode()
                    head = text.split('.')[0]
                    shadowed = any(bound == head and left <= begin < right for bound, left, right in self.rebindings[source])
                    if head in aliases and not shadowed and _TEST_FRAMEWORK.match(_canonical(text, aliases)):
                        observation_basis = 'imported_test_framework_argument'
                        break
                    if text.rsplit('.', 1)[-1] in {'Fatal', 'Fatalf', 'Error', 'Errorf', 'Fail', 'FailNow'} and any(
                            receiver == head and left <= begin < right for receiver, left, right in self.typed_test_receivers[source]):
                        observation_basis = 'typed_testing_receiver_argument'
                        break
            parent = parent.parent
        result = {'family': family, 'name': name, 'kind': kind, 'status': status,
                  'range': [begin, end], 'observer': observation_basis is not None or kind == 'assert' or bool(_OBSERVE.fullmatch(name)),
                  'observation_basis': observation_basis,
                  'framework_observation': kind == 'assert' or (status == 'import' and bool(_TEST_FRAMEWORK.match(family[-1])))}
        self.metadata[key] = result
        return result

    def body_carriers(self, member):
        _, source, _ = member
        begin, end = self.rows[member]['operation_range']
        return [row['carrier'] for row in self.eligible.get(source, [])
                if row['start'] <= begin and end <= row['end']]

    def eligible_carriers(self, member):
        if self.carrier_scope == 'slice':
            return sorted(self.view_carriers[member[0]])
        return self.body_carriers(member)

    def port_profile(self, member, roles):
        """Project only the requested roles and their joint source relations.

        These are source-derived edit proposals. The actual selected member's
        local row and frontier qualify their availability; a source relation is
        never silently promoted to a material-local proof.
        """
        cache_key = member[1:], tuple(sorted(roles))
        if cache_key in self.port_profiles:
            return self.port_profiles[cache_key]
        row = self.source_rows[member[1:]]
        source = member[1]
        selected = [p for p in row['ports'] if p['role'] in roles]
        names, topology = {}, []
        for p in selected:
            cells = [p['binding']] + [read['binding'] for read in p['reads']]
            topology.append([p['role'], [None if cell is None else names.setdefault(tuple(cell), len(names)) for cell in cells]])
        result = {'roles': sorted(roles),
                'expressions': [[p['role'], self.syntax_shape(source, p['range'])] for p in selected],
                'producer_edges': sorted([[role, self.operation(other)['family']] for role, other in row['inputs']
                                          if role in roles and tuple(other) in self.source_rows], key=repr),
                'identity': [r for r in row['identity_relations'] if r[0] in roles or r[1] in roles],
                'numeric': [r for r in row['value_relations'] if r[0] in roles or r[1] in roles],
                'topology': topology,
                'required_existing_roles': sorted({r for relation in row['identity_relations'] + row['value_relations']
                                                   if relation[0] in roles or relation[1] in roles
                                                   for r in relation[:2] if r not in roles})}
        self.port_profiles[cache_key] = result
        return result

    def setup_profile(self, member):
        key = member[1:]
        if key in self.setup_profiles:
            return self.setup_profiles[key]
        row = self.source_rows[key]
        result = {'guards': [[g['polarity'], self.syntax_shape(member[1], g['range'])] for g in row['guards']],
                'frames': [[f['kind'], f.get('mode'), f.get('branch')] for f in row['frames']],
                'order': sorted([[self.operation(c)['family'], self.operation(e)['family'], *rest]
                                 for c, e, *rest in row['consumer_state']
                                 if tuple(c) in self.source_rows and tuple(e) in self.source_rows], key=repr)}
        self.setup_profiles[key] = result
        return result

    def consumers(self, member):
        key = member[1:]
        if key not in self.consumer_profiles:
            self.consumer_profiles[key] = sorted([[role, self.operation(other)['family'], self.operation(other)['observer']]
                for role, other in self.source_rows[key]['outputs'] if tuple(other) in self.source_rows], key=repr)
        return self.consumer_profiles[key]

    def member_cost(self, member, policy):
        key = member, policy
        if key in self.member_costs:
            return self.member_costs[key]
        local = self.local[member]
        missing = {(item['source'], *item['range']) for frontier in local['frontier_conditions']
                   for item in frontier.get('outside_view', [])}
        amount = self.view_costs[member[0]]
        if policy == 'broadest':
            cost = (-amount, len(missing), member)
        elif policy == 'first':
            cost = (member,)
        else:
            assert policy == 'complete_small'
            cost = (len(missing), amount, member)
        self.member_costs[key] = cost
        return cost

    def readable(self, view, source, span):
        row = self.bindings.views[view]
        return ((row['source'] == source and covered(*span, row['ranges'])) or
                self.bindings.sources[source]['sha256'] in self.view_file_hashes[view])

    def readable_operation(self, member):
        return self.readable(member[0], member[1], self.rows[member]['operation_range'])

    def consumer_bindings(self, member, edge):
        return [{'producer': list(member[1:]), 'consumer': endpoint, 'port': role}
                for role, endpoint in self.rows[member]['outputs']
                if tuple(endpoint) in self.source_rows and role == edge['consumer_port'] and
                self.operation(endpoint)['family'] == edge['consumer'] and
                self.operation(endpoint)['observer'] == edge['consumer_observer'] and
                self.readable(member[0], endpoint[0], self.operation(endpoint)['range'])]

    def supports_move(self, member, before):
        for consumer, event, position, *qualifiers in self.local[member]['consumer_state']:
            if tuple(consumer) in self.source_rows and tuple(event) in self.source_rows:
                c, e = self.operation(consumer), self.operation(event)
                actual = [c['family'], e['family'], position, qualifiers]
                if actual == before and (c['observer'] or e['observer']):
                    return True
        return False


def build_relation_edits(bindings, eligible_regions, *, representatives=3,
                         policies=('complete_small', 'broadest', 'first'), site_mode='physical',
                         observation_initiators=False, carrier_scope='body'):
    """Build shared local requests and emit concrete representatives.

    The returned supports are factorized domains of actual original members.
    Emitted records name one A and one B (or a single view for internal edits).
    No source program, oracle or execution is generated by this function.
    """
    index = RelationEditIndex(bindings, eligible_regions, carrier_scope)
    assert site_mode in {'physical', 'profile'}
    groups, grouped = [], {}
    by_family = defaultdict(list)
    for member in sorted(index.rows):
        operation = index.operation(member[1:])
        row = index.rows[member]
        roles = [p['role'] for p in row['ports']]
        profiles = {role: index.port_profile(member, [role]) for role in roles}
        profiles['joint_inputs'] = index.port_profile(member, roles)
        setup = index.setup_profile(member)
        consumers = index.consumers(member)
        key = digest([operation['family'], profiles, setup, consumers])
        if key not in grouped:
            grouped[key] = len(groups)
            groups.append({'id': len(groups), 'operation': {k: v for k, v in operation.items() if k != 'range'}, 'profiles': profiles,
                           'setup': setup, 'consumers': consumers, 'members': []})
            by_family[digest(operation['family'])].append(grouped[key])
        groups[grouped[key]]['members'].append(member)

    a_groups, a_map = [], {}
    for group in groups:
        for member in group['members']:
            carriers = index.eligible_carriers(member)
            if not carriers:
                continue
            if group['operation']['framework_observation'] and not observation_initiators:
                continue
            key = (member[1:], group['id']) if site_mode == 'physical' else group['id']
            if key not in a_map:
                a_map[key] = len(a_groups)
                a_groups.append({'id': len(a_groups), 'source_operation': member[1:],
                                 'profile': group['id'], 'members': [], 'carriers': set(),
                                 'anchor': False, 'flow_anchor': False,
                                 'family': group['operation']['family'],
                                 'context': {'guards': group['setup']['guards'], 'frames': group['setup']['frames']}})
            a = a_groups[a_map[key]]
            a['members'].append(member)
            a['carriers'].update(carriers)
            a['anchor'] |= index.rows[member]['anchor']
            a['flow_anchor'] |= index.rows[member]['flow_anchor']

    requests, request_ids = [], {}

    def add(a, b, action, role, old, new, edge=None):
        site_identity = a['source_operation'] if site_mode == 'physical' else [a['family'], old, a['context']]
        key = digest([site_identity, action, role, old, new, edge])
        if key not in request_ids:
            request_ids[key] = len(requests)
            requests.append({'id': key, 'action': action,
                'site': {'mode': site_mode, 'source': a['source_operation'][0] if site_mode == 'physical' else None,
                         'operation': a['source_operation'][1] if site_mode == 'physical' else None,
                         'interface': a['family'], 'role': role},
                'delta': {'before_profile': a['profile'], 'after_profile': b, 'projection': role,
                          **({'old': old, 'new': new} if b is None else {})},
                'edge': edge, 'supports': [], 'anchor': a['anchor'], 'flow_anchor': a['flow_anchor']})
        request = requests[request_ids[key]]
        request['supports'].append([a['id'], b])
        request['anchor'] |= a['anchor']
        request['flow_anchor'] |= a['flow_anchor']

    for a in a_groups:
        old = groups[a['profile']]
        for bid in by_family[digest(old['operation']['family'])]:
            donor = groups[bid]
            for role in sorted(old['profiles'].keys() & donor['profiles'].keys()):
                before, after = old['profiles'][role], donor['profiles'][role]
                if role == 'joint_inputs' and len(before['roles']) == len(after['roles']) == 1 and before['roles'] == after['roles']:
                    continue
                if before != after:
                    add(a, bid, 'replace_joint_inputs' if role == 'joint_inputs' else 'replace_port_construction',
                        role, before, after)
            if old['setup'] != donor['setup']:
                add(a, bid, 'transfer_setup_state', 'receiver_or_phase', old['setup'], donor['setup'])
            # A historical consumer edge can be moved through the aligned
            # producer. This permits different APIs without type-name joins.
            exemplar = donor['members'][0]
            for role, endpoint in index.rows[exemplar]['outputs']:
                endpoint = tuple(endpoint)
                if endpoint not in index.source_rows:
                    continue
                consumer = index.operation(endpoint)
                edge = {'direction': 'producer_to_consumer', 'consumer_port': role,
                        'producer': donor['operation']['family'], 'consumer': consumer['family'],
                        'consumer_observer': consumer['observer']}
                old_edges = {(r, digest(family), observed) for r, family, observed in old['consumers']}
                if (role, digest(consumer['family']), consumer['observer']) not in old_edges:
                    add(a, bid, 'attach_observer' if consumer['observer'] else 'attach_consumer',
                        'result', [], [consumer['family']], edge)
        # An explicit local order relation supplies a bounded A-only move.
        for member in a['members']:
            for consumer, event, position, *qualifiers in index.local[member]['consumer_state']:
                if tuple(consumer) not in index.source_rows or tuple(event) not in index.source_rows:
                    continue
                c, e = index.operation(consumer), index.operation(event)
                if c['observer'] or e['observer']:
                    add(a, None, 'move_observation', 'phase', [c['family'], e['family'], position, qualifiers],
                        [c['family'], e['family'], 'before_root' if position == 'after_root' else 'after_root', qualifiers])

    emitted = []
    selected_a, selected_b = {}, {}
    for request in requests:
        support_pairs = sorted(set(map(tuple, request['supports'])))
        request['supports'] = [list(pair) for pair in support_pairs]
        for policy in policies:
            choices = {}
            for aid, bid in support_pairs:
                a_clause = request['id'] if request['action'] == 'move_observation' else 'readable_operation'
                akey = aid, policy, a_clause
                if akey not in selected_a:
                    allowed = [m for m in a_groups[aid]['members'] if index.readable_operation(m) and
                               (request['action'] != 'move_observation' or index.supports_move(m, request['delta']['old']))]
                    selected_a[akey] = sorted(allowed, key=lambda m: index.member_cost(m, policy))[:representatives]
                aa = selected_a[akey]
                if bid is None:
                    bb = [None]
                else:
                    b_clause = digest(request['edge']) if request['edge'] is not None else 'readable_operation'
                    bkey = bid, policy, b_clause
                    if bkey not in selected_b:
                        allowed = [m for m in groups[bid]['members'] if index.readable_operation(m) and
                                   (request['edge'] is None or index.consumer_bindings(m, request['edge']))]
                        selected_b[bkey] = sorted(allowed, key=lambda m: index.member_cost(m, policy))[:representatives]
                    bb = selected_b[bkey]
                for am, bm in product(aa, bb):
                    members = [am] if bm is None else [am, bm]
                    views = tuple(sorted({m[0] for m in members}))
                    cost = tuple(index.member_cost(m, policy) for m in members)
                    if views not in choices or cost < choices[views][0]:
                        choices[views] = cost, members
            for rank, (views, (cost, members)) in enumerate(sorted(choices.items(), key=lambda item: (item[1][0], item[0]))[:representatives], 1):
                edge_bindings = []
                if request['edge'] is not None:
                    donor = members[-1]
                    edge_bindings = index.consumer_bindings(donor, request['edge'])
                    assert edge_bindings, 'Selected donor must support the named consumer edge'
                emitted.append({'request_id': request['id'], 'policy': policy, 'rank': rank,
                    'kind': 'A_only' if len(views) == 1 else 'A_plus_B', 'views': list(views),
                    'members': [list(m) for m in members], 'action': request['action'],
                    'site': {'source': members[0][1], 'operation': members[0][2], 'role': request['site']['role']},
                    'anchor': index.rows[members[0]]['anchor'], 'flow_anchor': index.rows[members[0]]['flow_anchor'],
                    'edge_bindings': edge_bindings,
                    'joint_role_requirements': ([] if request['action'] not in {'replace_port_construction', 'replace_joint_inputs'} else
                                                describe_relation_edit({'supports': {'B': groups}}, request)['new']['required_existing_roles']),
                    'requirements': [{'member': list(m), 'local_condition_member': list(m),
                                      'source_context': 'edit_proposal_not_local_proof'} for m in members],
                    'cross_material_binding_status': 'requires_composition'})
    for a in a_groups:
        a['carriers'] = sorted(a['carriers'])
        a['members'] = [list(m) for m in a['members']]
    for group in groups:
        group['members'] = [list(m) for m in group['members']]
    return {'requests': requests, 'supports': {'A': a_groups, 'B': groups}, 'emitted': emitted,
            'metrics': {'source_members': len(index.rows), 'eligible_A_occurrences': sum(len(a['members']) for a in a_groups),
                        'eligible_A_operations': len({tuple(member[1:]) for a in a_groups for member in a['members']}),
                        'eligible_A_profiles': len(a_groups),
                        'local_requests': len(requests), 'source_condition_profiles': len(groups),
                        'emitted_edit_candidates': len(emitted),
                        'emitted_material_viewsets': len({tuple(row['views']) for row in emitted}),
                        'site_mode': site_mode, 'observation_initiators': observation_initiators,
                        'carrier_scope': carrier_scope,
                        'first_connection_cross_API_supported': False, 'joint_multi_B_supported': False,
                        'parameter_only_changes_as_independent_requests': False}}


def describe_relation_edit(result, request):
    """Resolve shared profile references for a small inspected/generated queue."""
    delta = request['delta']
    if delta['after_profile'] is None:
        return {'old': delta['old'], 'new': delta['new']}
    before, after = [result['supports']['B'][delta[name]] for name in ('before_profile', 'after_profile')]
    if request['action'] == 'transfer_setup_state':
        return {'old': before['setup'], 'new': after['setup']}
    if request['edge'] is not None:
        return {'old': before['consumers'], 'new': request['edge']}
    role = delta['projection']
    return {'old': before['profiles'][role], 'new': after['profiles'][role]}
