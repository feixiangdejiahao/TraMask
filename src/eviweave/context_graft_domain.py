"""Admit source-owned parent-hole grafts beyond same-renderer pairs."""
from collections import defaultdict

from .input_contexts import _digest
from .input_context_selection import context_frame_offers


def admit_context_graft_pairs(sidecars, hosts, pairs, programs, *, agent_indices):
    """Append directed A+B offers with a closed A root and a real B child hole.

    ``hosts`` are the exact rows returned by project_context_inputs. The caller
    supplies A eligibility explicitly; program names and metadata are not read.
    Existing pairs keep their indices. New pairs have no shared renderer API:
    only their existing host-to-after frames supply cross-material credit.
    Nominal identity and source closure belong to the input-context sidecar.
    This does not assert JSX component invocation or renderer equivalence.
    """
    agents = set(agent_indices)
    bound_hosts = {key: row for key, row in hosts.items()
                   if key[0] in agents and row['targets']}
    donors = defaultdict(list)
    for b, sidecar in sorted(sidecars.items()):
        for nominal in sidecar['context_index']:
            donors[nominal].append(b)

    extended = list(pairs)
    endpoints = {(pair['a'], pair['b']) for pair in pairs}
    for (a, input_id), host in sorted(bound_hosts.items()):
        supplied = sidecars[a]['inputs'][input_id]
        root = sidecars[a]['nodes'][supplied['root']]
        if root['key'] is None:
            continue
        for b in donors[_digest(root['constructor'])]:
            if a == b or (a, b) in endpoints:
                continue
            endpoints.add((a, b))
            extended.append({'a': a, 'b': b, 'common': [],
                             'bytes': len(programs[a]['text'].encode())
                                      + len(programs[b]['text'].encode())})

    frames, counts = context_frame_offers(sidecars, bound_hosts, extended)
    admitted = [{'pair_index': index, 'a': pair['a'], 'b': pair['b'],
                 'frame_receipts': [frame['receipt'] for frame in frames[index]]}
                for index, pair in enumerate(extended[len(pairs):], len(pairs))]
    return extended, frames, {**counts, 'original_pairs': len(pairs),
        'new_pairs': len(admitted), 'admitted_pairs': admitted}
