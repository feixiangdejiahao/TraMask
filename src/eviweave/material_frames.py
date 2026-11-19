"""Concrete operation/slot contexts with a bounded set of donor differences."""
from collections import defaultdict

from .uniform_material_selection import _freeze


def _excerpt(program, row):
    raw = program['text'].encode()
    start, end = min(row['receipt']['operation_ranges'])
    return {'range': [start, end], 'text': raw[start:end].decode(),
            'other_occurrences': [list(span) for span in row['receipt']['operation_ranges'] if tuple(span) != (start, end)]}


def _atom_kinds(atoms):
    return sorted({str(atom[0]) + (':' + str(atom[1][0]) if atom[0] == 'condition' else '')
                   for atom in atoms})


def connection_frames(index, pairs, relations, seeds, *, alternatives=6):
    """One frame per seed, retaining that concrete seed among the offers.

    A frame fixes a real operation occurrence and a port, or an explicit
    source-bound interface. Donors compete by their different facts at that
    same port. Full material remains available; grouped static facts are not
    claimed to co-execute at the chosen occurrence.
    """
    programs = index.programs
    by_a = defaultdict(list)
    wanted = {row['a'] for row in seeds}
    for number, pair in enumerate(pairs):
        if pair['a'] in wanted:
            by_a[pair['a']].append((number, pair))
    frames, offered = [], []

    def register(frame, b, details):
        identity = f'C{len(offered):03d}'
        offered.append({'id': identity, 'frame': frame['id'], 'a': frame['a'], 'b': b,
                        'A': programs[frame['a']]['id'],
                        'B': None if b is None else programs[b]['id'], **details})
        frame['candidates'].append(identity)

    used_contexts = set()
    for seed in seeds:
        a, b = seed['a'], seed['b']
        pair_number = seed['pair_index']
        witnesses = [] if pair_number is None else index.witnesses(pairs[pair_number], interfaces=True)
        witnesses.sort(key=lambda row: (row['host'] != 'A',
            (a, row['api'], row['slot']) in used_contexts, row['api'], row['slot'], row['left'], row['right']))
        frame = {'id': f'F{len(frames):02d}', 'a': a, 'A': programs[a]['id'], 'candidates': []}
        if witnesses:
            witness = witnesses[0]
            api, slot = witness['api'], witness['slot']
            host = index.enriched[a][api][witness['left']]
            frame.update(kind='operation_port', interface=api, slot=slot,
                         A_operation=_excerpt(programs[a], host),
                         source_targets=list(host['targets']), rooted_side=witness['host'])
            used_contexts.add((a, api, slot))
            own = index.port_cache[host['signature']][slot]
            choices = []
            for _, pair in by_a[a]:
                peer = pair['b']
                if api not in pair['common']:
                    continue
                for donor_index, donor in enumerate(index.enriched[peer][api]):
                    if not api.startswith('@interface:'):
                        left_id = index.interfaces[a][api][witness['left']]
                        right_id = index.interfaces[peer][api][donor_index]
                        if left_id is not None and right_id is not None and left_id != right_id:
                            continue
                    ports = index.port_cache[donor['signature']]
                    if slot not in ports or ports[slot] == own:
                        continue
                    additions, removals = ports[slot] - own, own - ports[slot]
                    choices.append({'b': peer, 'row': donor, 'facts': additions | removals,
                        'signature': ports[slot], 'details': {
                            'B_operation': _excerpt(programs[peer], donor),
                            'difference_kinds': _atom_kinds(additions | removals),
                            'B_only_fact_count': len(additions), 'A_only_fact_count': len(removals)}})
            seed_rows = [row for row in choices if row['b'] == b]
            if seed_rows:
                first = seed_rows[0]
                register(frame, b, {'seed': True, **first['details']})
                covered = set(first['facts'])
                signatures, used_b = {first['signature']}, {b}
            else:
                register(frame, b, {'seed': True, 'difference_kinds': [],
                    'note': 'Original selected package; its useful relation may occur at another supplied call.'})
                covered, signatures, used_b = set(), set(), {b}
            while len(frame['candidates']) < alternatives:
                available = [row for row in choices if row['b'] not in used_b and row['signature'] not in signatures]
                if not available:
                    break
                best = min(available, key=lambda row: (-len(row['facts'] - covered),
                    len(programs[row['b']]['text'].encode()), programs[row['b']]['id'],
                    tuple(row['details']['B_operation']['range'])))
                register(frame, best['b'], {'seed': False, **best['details']})
                covered.update(best['facts'])
                signatures.add(best['signature'])
                used_b.add(best['b'])
        elif pair_number is not None and relations.get(pair_number):
            first = relations[pair_number][0]
            target, slot = _freeze(first['target']), first['port']
            frame.update(kind='source_bound_port', interface=target, slot=slot,
                         connection=first['receipt'])
            register(frame, b, {'seed': True, 'source_relation': first['atom']})
            choices = []
            for number, pair in by_a[a]:
                for relation in relations.get(number, ()):
                    if _freeze(relation['target']) == target and relation['port'] == slot:
                        choices.append((pair['b'], relation))
            signatures, used_b = {_freeze(first['atom'])}, {b}
            for peer, relation in sorted(choices, key=lambda item: (len(programs[item[0]]['text']), programs[item[0]]['id'])):
                signature = _freeze(relation['atom'])
                if peer in used_b or signature in signatures:
                    continue
                register(frame, peer, {'seed': False, 'source_relation': relation['atom']})
                signatures.add(signature)
                used_b.add(peer)
                if len(frame['candidates']) == alternatives:
                    break
        else:
            frame.update(kind='within_material', interface=None, slot=None,
                         note='A-only or no distinct anchored relation; retained as a concrete baseline offer.')
            register(frame, b, {'seed': True})
        frames.append(frame)
    return {'frames': frames, 'candidates': offered}
