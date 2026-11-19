"""Project supported input trees and parent-hole edits into existing port frames."""
from collections import defaultdict

from .input_contexts import make_input_context_grafts


def project_context_inputs(projection, sidecars):
    """Replace one owned JSX input port by its complete closed tree identity.

    The remaining ports stay unchanged. Finite table rows can supply a closed
    donor parent, but are not host frames here: the existing projection has not
    instantiated their other arguments in the same row environment. Unsupported
    hosts keep their original projection and source material.
    """
    programs, hosts, unresolved = [], {}, []
    for index, operations in enumerate(projection['programs']):
        if index not in sidecars:
            programs.append(operations)
            continue
        sidecar = sidecars[index]
        by_profile = defaultdict(list)
        for item in sidecar['inputs']:
            if item['key'] is not None:
                operation = item['operation']
                by_profile[operation['api'], operation['profile']].append(item)
        updated = {}
        for api, rows in operations.items():
            result = []
            for row in rows:
                inputs = by_profile[api, row['profile']]
                if not inputs:
                    result.append(row)
                    continue
                # Other ports still come from the existing row. A grouped row
                # cannot be split by changing just its JSX port: its remaining
                # arguments may also combine several source occurrences.
                spans = {tuple(item['operation']['range']) for item in inputs}
                supported = (len(row['receipt']['operation_ranges']) == 1
                    and spans == {tuple(span) for span in row['receipt']['operation_ranges']}
                    and len({item['port'] for item in inputs}) == 1
                    and all(item['instance']['basis'] == 'exact_expression_or_const_initializer'
                            for item in inputs))
                if not supported:
                    result.append(row)
                    unresolved.append({'program': sidecar['program'], 'api': api,
                        'profile': row['profile'], 'reason': 'host_requires_complete_occurrence_or_row_binding'})
                    continue
                for item in inputs:
                    ports = tuple((slot, (('owned_jsx_tree', item['key']),) if slot == item['port'] else atoms)
                                  for slot, atoms in row['ports'])
                    receipt = {**row['receipt'], 'operation_ranges': (tuple(item['operation']['range']),),
                        'owned_jsx_input': {'input': item['id'], 'port': item['port'],
                            'source': item['input_expression'], 'instance': item['instance']}}
                    copied = {**row, 'ports': ports, 'signature': ('owned_jsx_frame', ports), 'receipt': receipt}
                    result.append(copied)
                    hosts[index, item['id']] = copied
            updated[api] = result
        programs.append(updated)
    return {**projection, 'programs': programs}, hosts, unresolved


def context_frame_offers(sidecars, hosts, pairs):
    """Add explicit A-root-in-B-parent proposals only to existing A+B pairs."""
    offers, count = {}, 0
    for pair_index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        if a not in sidecars or b not in sidecars:
            continue
        frames = []
        for proposal in make_input_context_grafts(sidecars[a], sidecars[b], {'pair_index': pair_index}):
            key = a, proposal['host_input']
            if key not in hosts:
                continue
            host = hosts[key]
            if not host['targets']:
                continue
            supplied = sidecars[a]['inputs'][proposal['host_input']]
            ports = tuple((slot, (('owned_jsx_tree', proposal['after_key']),) if slot == supplied['port'] else atoms)
                          for slot, atoms in host['ports'])
            frames.append({**host, 'ports': ports, 'receipt': {'kind': 'input_context_graft',
                'host': host['receipt'], 'proposal': proposal}})
        if frames:
            offers[pair_index] = frames
            count += len(frames)
    return offers, {'frame_offers': count, 'pairs_with_frame_offers': len(offers)}


def whole_input_frame_offers(sidecars, hosts, pairs):
    """Transfer one closed B input to the same A API/slot, keeping other ports.

    A table row may provide this single input without providing a complete host
    call. These offers are shared by the control and parent-graft experiment so
    a graft equal to an existing donor root receives no extra identity.
    """
    by_program = defaultdict(list)
    for (program, input_id), host in hosts.items():
        by_program[program].append((sidecars[program]['inputs'][input_id], host))
    offers = {}
    for pair_index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        if a not in by_program or b not in sidecars:
            continue
        frames = []
        for supplied, host in by_program[a]:
            if not host['targets']:
                continue
            for donor in sidecars[b]['inputs']:
                if (donor['key'] is None or donor['port'] != supplied['port']
                        or donor['operation']['api'] != supplied['operation']['api']):
                    continue
                ports = tuple((slot, (('owned_jsx_tree', donor['key']),) if slot == supplied['port'] else atoms)
                              for slot, atoms in host['ports'])
                frames.append({**host, 'ports': ports, 'receipt': {
                    'kind': 'whole_input_transfer', 'pair_index': pair_index,
                    'host': host['receipt'], 'donor_program': sidecars[b]['program'],
                    'donor_input': donor['id'], 'donor_expression': donor['input_expression'],
                    'donor_instance': donor['instance'], 'donor_root': donor['root']}})
        if frames:
            offers[pair_index] = frames
    return offers
