"""Deterministic ordering of complete, factorized material domains.

Ranking is a processing priority, never an admission rule. Exact source text and
concrete API provenance define work sharing; the caller retains every original
material packet and its bitset domain independently of this ordering.
"""
from collections import Counter, defaultdict
import hashlib
import heapq
import math
import re


IDENTIFIER = re.compile(r'[A-Za-z_$][\w$]*')
LITERAL = re.compile(r'''(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b\d+(?:\.\d+)?\b)''')
COMMON = set('''a an the this that is are was were be been being to of in on for
and or not as at by from with it its when if else elif then while do function
func def class return var let const import package public private static void
new true false null none self cls string str int bool float error err test
tests testing assert require print println printf fmt t x y v i j k n r
'''.split())
OBSERVERS = re.compile(r'\b(assert\w*|expect|raises|catch|except|panic|recover|print\w*|return)\b')
FRAMEWORK = {'pytest', 'unittest', 'testing', 'testify', 'require', 'assert', 'insta'}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def empty_operations():
    return {'apis': set(), 'concrete': set(), 'carriers': set(), 'producers': set(),
            'roles': set(), 'kinds': set(), 'receiver_relations': set(), 'input_relations': set()}


def add_operation(features, operation):
    target = operation['target']
    features['apis'].add(target['leaf'])
    if target['status'] != 'nominal':
        features['concrete'].add(target['name'])
    features['kinds'].add(operation['kind'])
    for slot in operation['slots']:
        features['roles'].add(slot['role'].split(':')[0])
        for row in slot['types']:
            if row['leaf'].lower() not in COMMON and len(row['leaf']) > 1:
                features['carriers'].add(row['name'])
        if slot['direction'] == 'input':
            for row in slot['producers']:
                if row['leaf'].lower() not in COMMON and len(row['leaf']) > 1:
                    features['producers'].add(row['name'])
                    relation = (target['name'], slot['role'], row['name'])
                    features['input_relations'].add(relation)
                    if slot['role'] == 'receiver':
                        features['receiver_relations'].add(relation)


def text_features(raw, operations, *, path, authored, creators):
    text = raw.decode()
    identifiers = set(IDENTIFIER.findall(text))
    names = {x for x in identifiers if x.lower() not in COMMON and len(x) > 1}
    literals = set(LITERAL.findall(text))
    observed_fields = set()
    for line in text.splitlines():
        if OBSERVERS.search(line):
            observed_fields.update(re.findall(r'\b[A-Za-z_$][\w$]*\.([A-Za-z_$][\w$]*)', line))
    # Shape features describe available edit ingredients; they do not assert a
    # type, execution outcome, oracle, or compatibility between the two units.
    shapes = set()
    for token, pattern in [('mapping', r'\{[^{}]*:'), ('sequence', r'\[[^\]]*[,\]]'),
                           ('callback', r'\b(lambda|func)\s*\('),
                           ('exception', r'\b(try|except|catch|defer|recover|panic)\b'),
                           ('condition', r'\b(if|switch|case|match)\b'),
                           ('loop', r'\b(for|while|range)\b')]:
        if re.search(pattern, text):
            shapes.add(token)
    test_path = bool(re.search(r'(^|[/_.])(tests?|specs?)([/_.]|$)', path.lower()))
    tier = 3 if authored else 2 if test_path else 1 if path.startswith('/app/') else 0
    provenance = tuple(tuple(sorted(operations[k])) for k in ('apis', 'concrete', 'carriers', 'producers', 'roles', 'kinds', 'receiver_relations', 'input_relations'))
    return {**operations, 'names': names, 'literals': literals, 'shapes': shapes,
            'observers': set(OBSERVERS.findall(text)), 'observed_fields': observed_fields, 'bytes': len(raw),
            'body': digest(raw), 'identity': digest(repr((digest(raw), provenance)).encode()),
            'path': path, 'tier': tier, 'creators': set(creators),
            'preview': text[:1800]}


def task_terms(text):
    """Identifiers in the public issue and changed Patch lines only."""
    return {x for x in IDENTIFIER.findall(text) if x.lower() not in COMMON and len(x) > 1}


def _weight(name, frequencies, size):
    if len(name) <= 1 or name.lower() in COMMON:
        return 0.0
    return math.log1p(size / (1 + frequencies[name]))


def _overlap(left, right, weights):
    return sum(weights[x] for x in left & right)


def pair_features(a, b, terms, weights):
    common_api = a['apis'] & b['apis']
    # Exact framework imports establish their own identity, but do not supply
    # correspondence for the task operation under investigation.
    concrete_names = {name for name in a['concrete'] & b['concrete']
                      if not set(name.lower().split('.')) & FRAMEWORK}
    anchored_api = {name for name in common_api if name in terms and name.lower() not in COMMON
                    and name.lower() not in FRAMEWORK}
    api = min(8.0, _overlap(anchored_api, anchored_api, weights))
    concrete = min(5, len({name for name in concrete_names if name.rsplit('.', 1)[-1] in anchored_api}))
    producer = min(3, len(a['producers'] & b['producers']))
    carrier = min(3, len(a['carriers'] & b['carriers']))
    anchored = min(12.0, _overlap(b['names'], terms, weights))
    shared_task = min(8.0, _overlap(a['names'] & b['names'], terms, weights))
    # Novel input values, shapes and observers become useful in the presence of
    # an operation/producer correspondence. Identical bodies get no edit bonus.
    novelty = min(3, len(b['literals'] - a['literals'])) / 3
    novelty += min(2, len(b['shapes'] - a['shapes'])) / 2
    novelty += min(2, len(b['observers'] - a['observers'])) / 2
    novelty += min(2, len(b['observed_fields'] - a['observed_fields'])) / 2
    relation = min(3, len(a['input_relations'] & b['input_relations']))
    correspondence = api + 1.5 * concrete + producer + carrier
    contrast = min(3.0, novelty) * min(1.0, correspondence / 4)
    episode = bool(a['creators'] & b['creators'])
    same_path = a['path'] == b['path']
    observed = min(2, len(b['observers']))
    structural = 2 * api + 2 * concrete + producer + carrier + relation + 3 * contrast + observed
    if contrast == 0:
        structural -= 4
    task = structural + anchored + shared_task + 0.5 * b['tier'] + episode + 0.5 * same_path
    signature = (tuple(sorted(common_api - COMMON)), tuple(sorted(b['shapes'] - a['shapes'])),
                 tuple(sorted(b['observers'] - a['observers'])),
                 tuple(sorted(b['literals'] - a['literals']))[:8])
    return {'structural': round(structural, 6), 'task_contrast': round(task, 6),
            'source_tier': b['tier'] * 10 + episode + 0.5 * same_path,
            'task_lexical': anchored + shared_task,
            'same_api': sorted(common_api), 'concrete_api_overlap': concrete,
            'producer_overlap': producer, 'carrier_overlap': carrier,
            'input_relation_overlap': relation, 'anchored_api': sorted(anchored_api),
            'task_anchor_weight': round(anchored, 6), 'shared_task_weight': round(shared_task, 6),
            'contrast': round(contrast, 6), 'signature': signature}


def _indices(bits):
    while bits:
        bit = bits & -bits
        yield bit.bit_length() - 1
        bits ^= bit


def rank_material_groups(agents, units, domains, terms, *, limit=50, reservoir=1000, route_limit=0):
    """Order exact-body groups while keeping their non-Cartesian memberships.

    ``domains`` maps each concrete Agent ID to its complete B-unit bitset.
    Returned group members are ``[agent_id, B-unit-bitset]``; expand these with
    the caller's original packet table, never with a Cartesian product.
    """
    a_groups, b_groups = defaultdict(list), defaultdict(list)
    for i, feature in agents.items():
        a_groups[feature['identity']].append(i)
    for i, feature in units.items():
        b_groups[feature['identity']].append(i)
    b_keys = list(b_groups)
    unit_group = {i: g for g, key in enumerate(b_keys) for i in b_groups[key]}
    b_representatives = [units[b_groups[key][0]] for key in b_keys]
    frequencies = Counter(x for key in b_keys for x in units[b_groups[key][0]]['names'])
    vocabulary = set(frequencies) | terms | {x for a in agents.values() for x in a['apis']} | {x for b in units.values() for x in b['apis']}
    weights = {x: _weight(x, frequencies, len(b_keys)) for x in vocabulary}
    heaps = {arm: [] for arm in ('structural', 'task_contrast', 'task_lexical', 'source_tier', 'random')}
    best_routes = {}
    total = 0
    # Heap entries contain one shared group, not one object per original pair.
    for a_key, a_ids in a_groups.items():
        candidate_groups = set()
        for a_id in a_ids:
            candidate_groups.update(unit_group[i] for i in _indices(domains[a_id]))
        a = agents[a_ids[0]]
        for g in sorted(candidate_groups):
            b_key, b = b_keys[g], b_representatives[g]
            feature = pair_features(a, b, terms, weights)
            group_id = digest((a_key + b_key).encode())
            random = int(group_id[:13], 16) / 16**13
            item = {'id': group_id, 'a_identity': a_key, 'b_identity': b_key,
                    'a_agents': a_ids, 'b_group': g, 'features': feature}
            if route_limit and (g not in best_routes or
                                feature['task_contrast'] > best_routes[g]['features']['task_contrast']):
                best_routes[g] = item
            total += 1
            for arm, heap in heaps.items():
                score = random if arm == 'random' else feature[arm]
                entry = (score, group_id, item)
                if len(heap) < reservoir:
                    heapq.heappush(heap, entry)
                elif entry[:2] > heap[0][:2]:
                    heapq.heapreplace(heap, entry)
    ordered = {arm: [entry[2] for entry in sorted(heap, reverse=True)] for arm, heap in heaps.items()}
    # Greedy coverage changes order only; all lower-priority groups remain in
    # the complete domains, including unresolved API/carrier correspondences.
    pool = list(ordered['task_contrast'])
    diverse, seen_api, seen_edit, seen_body = [], Counter(), Counter(), Counter()
    while pool and len(diverse) < limit:
        def priority(item):
            f = item['features']
            api = tuple(f['same_api'])
            edit = repr(f['signature'])
            penalty = 1 + 0.3 * seen_api[api] + 0.8 * seen_edit[edit] + seen_body[item['b_identity']]
            return f['task_contrast'] / penalty, item['id']
        chosen = max(pool, key=priority)
        pool.remove(chosen)
        diverse.append(chosen)
        seen_api[tuple(chosen['features']['same_api'])] += 1
        seen_edit[repr(chosen['features']['signature'])] += 1
        seen_body[chosen['b_identity']] += 1
    ordered['diverse_task_contrast'] = diverse
    for arm, items in ordered.items():
        for item in items[:limit]:
            g = item['b_group']
            mask = sum(1 << i for i in b_groups[b_keys[g]])
            item['members'] = [[a, format(domains[a] & mask, 'x')]
                               for a in item['a_agents'] if domains[a] & mask]
            item['b_units'] = b_groups[b_keys[g]]
        ordered[arm] = items[:limit]
    routes = sorted(best_routes.values(), key=lambda item: (item['features']['task_contrast'], item['id']), reverse=True)[:route_limit]
    for item in routes:
        item['b_units'] = b_groups[b_keys[item['b_group']]]
    return {'group_count': total, 'a_body_groups': len(a_groups), 'b_body_groups': len(b_groups),
            'reservoir': reservoir, 'rankings': ordered, 'routes': routes}


def bounded_material_payload(resources, b_source, b_raw, b_start, terms, *, budget=12000):
    """Select explicit source spans for one concrete A packet and one B unit.

    Source ranges remain original UTF-8 coordinates. Source text outside the
    emitted spans is not included in the payload, even though it remains in A.
    """
    candidates = []
    for role, source, start, raw in [('B', b_source, b_start, b_raw)] + [
            ('A', r['source'], r['start'], r['raw']) for r in resources]:
        text = raw.decode()
        # Line windows give command/input/output siblings a chance to appear
        # without silently materializing the whole referenced source file.
        offset = 0
        chunk, chunk_start, size = [], start, 0
        lines = [line[start:start+1200] for line in text.splitlines(keepends=True)
                 for start in range(0, len(line), 1200)]
        for line in lines:
            if chunk and size + len(line) > 1200:
                value = ''.join(chunk)
                names = set(IDENTIFIER.findall(value))
                score = 3 * len(names & terms) + len(OBSERVERS.findall(value)) + (2 if role == 'B' else 0)
                candidates.append((score, role, source, chunk_start, value))
                chunk, chunk_start, size = [], start + offset, 0
            chunk.append(line)
            size += len(line)
            offset += len(line.encode())
        if chunk:
            value = ''.join(chunk)
            names = set(IDENTIFIER.findall(value))
            score = 3 * len(names & terms) + len(OBSERVERS.findall(value)) + (2 if role == 'B' else 0)
            candidates.append((score, role, source, chunk_start, value))
    # Reserve one window on each side; the rest compete on task/observer cues.
    selected, used, identities, bodies = [], 0, set(), set()
    def take(candidate):
        nonlocal used
        score, role, source, start, value = candidate
        key = role, source, start
        if key in identities or (role, value) in bodies or used == budget:
            return
        value = value[:budget-used]
        selected.append({'role': role, 'source': source, 'bytes': [start, start+len(value.encode())], 'text': value})
        identities.add(key)
        bodies.add((role, value))
        used += len(value)
    whole_b = len(b_raw.decode()) <= budget // 2
    if whole_b:
        take((0, 'B', b_source, b_start, b_raw.decode()))
    for role in ('A', 'B'):
        if role == 'B' and whole_b:
            continue
        side = [c for c in candidates if c[1] == role]
        if side:
            take(max(side, key=lambda c: (c[0], c[2], c[3])))
    for candidate in sorted(candidates, key=lambda c: (c[0], c[1], c[2], c[3]), reverse=True):
        if candidate[1] == 'B' and whole_b:
            continue
        take(candidate)
    return {'snippets': selected, 'code_chars': used,
            'material_count': len({(r['role'], r['source']) for r in selected}),
            'budget_chars': budget,
            'available_chars': len(b_raw.decode()) + sum(len(r['raw'].decode()) for r in resources),
            'whole_B_unit_shown': whole_b,
            'omitted_actual_resources_are_not_payload': True}


def select_packet_candidates(routes, packet_domains, packet_features, b_features, terms):
    """Choose one concrete original packet for each B routing class."""
    frequencies = Counter(name for b in b_features.values() for name in b['names'])
    vocabulary = set(frequencies) | terms | {x for a in packet_features.values() for x in a['apis']}
    weights = {name: _weight(name, frequencies, len(b_features)) for name in vocabulary}
    queue = []
    for route in routes:
        b_ids = route['b_units']
        mask = sum(1 << i for i in b_ids)
        candidates = []
        for pid, bits in packet_domains.items():
            possible = bits & mask
            if not possible:
                continue
            b_id = (possible & -possible).bit_length()-1
            feature = pair_features(packet_features[pid], b_features[b_id], terms, weights)
            context = min(8, len(packet_features[pid]['names'] & terms))
            relation = min(4, len(packet_features[pid]['receiver_relations']))
            score = feature['task_contrast'] + context + relation
            candidates.append((score, -pid, b_id, feature))
        score, neg_pid, b_id, feature = max(candidates)
        queue.append({'routing_group': route['b_identity'],
            'routing_score': route['features']['task_contrast'], 'routing_b_units': b_ids,
            'routing_candidate_packets': len(candidates), 'selected_packet': -neg_pid,
            'selected_b_unit': b_id, 'selected_score': score, 'features': feature})
    queue.sort(key=lambda row: (row['selected_score'], row['routing_group']), reverse=True)
    return queue
