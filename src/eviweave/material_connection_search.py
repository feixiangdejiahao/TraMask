"""Optional interface and port constraints over concrete material packages."""
import ast
from collections import defaultdict

from .material_interfaces import InterfaceNames
from .uniform_material_selection import _freeze
from .validation_materials import _python_edit_guards


def restore_projection(projection):
    """Parse the JSON representation owned by this pilot's projection input."""
    for operations in projection['programs']:
        for rows in operations.values():
            for row in rows:
                row['ports'] = _freeze(row['ports'])
                row['targets'] = _freeze(row['targets'])
                row['signature'] = _freeze(row['signature'])
                for alias in row['receipt'].get('field_root_aliases', ()):
                    alias['target'] = _freeze(alias['target'])
                    alias['root'] = _freeze(alias['root'])
    return projection


def material_roles(programs):
    excluded, unresolved = {}, []
    for index, program in enumerate(programs):
        if any(issue['reason'] == 'multiple_named_registration_bodies_not_separated'
               for issue in program.get('unresolved_contexts', [])):
            excluded[index] = 'multiple_named_registration_bodies_not_separated'
            continue
        if not program['path'].endswith('.py') or not (
                program['kind'] == 'direct_script' or program['name'] == '<program>'):
            continue
        try:
            tree = ast.parse(program['text'])
        except SyntaxError as error:
            unresolved.append({'program': program['id'], 'reason': 'python_parse_error', 'line': error.lineno})
            continue
        if _python_edit_guards(tree):
            excluded[index] = 'source_editor_not_behavior_validation'
    return {'excluded': excluded, 'unresolved': unresolved}


def bind_state_transfer_consumers(pair_relations, *, retain_access_sites):
    """Keep the supplying dispatch choice in shared-state transfer identity.

    Two consumers can write the same field through the same helper and still
    supply different transformations. The original adapter's atom omitted the
    donor dispatch choice although its receipt retained that exact choice.
    Site-free identity is a separate ranking ablation; full access receipts
    remain attached in either setting.
    """
    result = {}
    for index, rows in pair_relations.items():
        updated = []
        for row in rows:
            if row['atom'][0] != 'state_read_write':
                updated.append(row)
                continue
            kind, target, field, site, predicates = row['atom']
            donor = row['receipt']['material']['donor_configuration']
            identity = (kind, target, donor, field)
            if retain_access_sites:
                identity += (_freeze(site),)
            updated.append({**row, 'atom': (*identity, _freeze(predicates))})
        result[index] = updated
    return result


class ConnectionIndex:
    def __init__(self, programs, projection, sources, submitted):
        self.programs, self.projection = programs, projection
        self.names = InterfaceNames(sources, submitted)
        self.interfaces, self.enriched = [], []
        self.port_cache, self.delta_cache = {}, {}
        for program, operations in zip(programs, projection['programs']):
            identities = {}
            aliases = defaultdict(list)
            for api, rows in operations.items():
                identities[api] = []
                for row in rows:
                    identity = self.names.interface(program, row)
                    identities[api].append(identity)
                    if identity is not None:
                        aliases['@interface:' + identity].append(row)
                    if row['signature'] not in self.port_cache:
                        self.port_cache[row['signature']] = {
                            slot: frozenset(atoms) for slot, atoms in row['ports'] if slot != 'invocation'}
            self.interfaces.append(identities)
            self.enriched.append(dict(operations) | dict(aliases))
        self.enriched_projection = {**projection, 'programs': self.enriched}

    def compatible(self, a, b, api):
        if api.startswith('@interface:'):
            return True
        left, right = set(self.interfaces[a][api]), set(self.interfaces[b][api])
        return None in left or None in right or bool(left & right)

    def operation_domain(self, agents, pairs, pair_relations):
        original = {(pair['a'], pair['b']): index for index, pair in enumerate(pairs)}
        peers = set(agents) | {pair['b'] for pair in pairs}
        postings = defaultdict(set)
        for index in peers:
            for api in self.enriched[index]:
                if api.startswith('@interface:'):
                    postings[api].add(index)
        possible = set(original)
        for a in agents:
            for api in self.enriched[a]:
                if api.startswith('@interface:'):
                    possible.update((a, b) for b in postings[api] if a != b)
        result, relations = [], {}
        incompatible = 0
        for a, b in sorted(possible):
            common = sorted(self.enriched[a].keys() & self.enriched[b].keys())
            supported = [api for api in common if self.compatible(a, b, api)]
            incompatible += len(common) - len(supported)
            old = original.get((a, b))
            extra = [] if old is None else pair_relations.get(old, [])
            if not supported and not extra:
                continue
            if extra:
                relations[len(result)] = extra
            result.append({'a': a, 'b': b, 'common': supported,
                'bytes': len(self.programs[a]['text'].encode()) + len(self.programs[b]['text'].encode())
                    + sum(end - start for part in self.programs[b]['parts'] for start, end in part['ranges'])})
        return result, relations, {'rejected_operation_name_links': incompatible,
            'added_pairs': sum((row['a'], row['b']) not in original for row in result)}

    def difference_slots(self, host, donor):
        key = host['signature'], donor['signature']
        if key not in self.delta_cache:
            own, other = self.port_cache[key[0]], self.port_cache[key[1]]
            self.delta_cache[key] = tuple(slot for slot in sorted(own.keys() & other.keys())
                if other[slot] - own[slot] and any(name != slot and facts for name, facts in own.items()))
        return self.delta_cache[key]

    def witnesses(self, pair, *, interfaces, first_only=False):
        operations = self.enriched if interfaces else self.projection['programs']
        a, b = pair['a'], pair['b']
        result = []
        for api in pair['common']:
            for left_index, left in enumerate(operations[a][api]):
                for right_index, right in enumerate(operations[b][api]):
                    if interfaces and not api.startswith('@interface:'):
                        left_id = self.interfaces[a][api][left_index]
                        right_id = self.interfaces[b][api][right_index]
                        if left_id is not None and right_id is not None and left_id != right_id:
                            continue
                    for direction, host, donor in [('A', left, right), ('B', right, left)]:
                        if not host['targets']:
                            continue
                        for slot in self.difference_slots(host, donor):
                            result.append({'api': api, 'host': direction, 'left': left_index,
                                'right': right_index, 'slot': slot})
                            if first_only:
                                return result
        return result

    def constrain(self, agents, pairs, pair_relations, *, interfaces=False, linked=False,
                  excluded=frozenset()):
        eligible = [index for index in agents if index not in excluded]
        if interfaces:
            domain, relations, stats = self.operation_domain(eligible, pairs, pair_relations)
        else:
            domain, relations, stats = pairs, pair_relations, {}
        selected, selected_relations = [], {}
        for index, pair in enumerate(domain):
            if pair['a'] in excluded or pair['b'] in excluded:
                continue
            rows = relations.get(index, ())
            if linked and not rows and not self.witnesses(pair, interfaces=interfaces, first_only=True):
                continue
            if rows:
                selected_relations[len(selected)] = rows
            selected.append(pair)
        return eligible, selected, selected_relations, stats
