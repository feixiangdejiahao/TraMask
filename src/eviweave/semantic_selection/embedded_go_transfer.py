"""Nominate verified Go guest file observations through the ordinary transfer fusion."""

from collections import defaultdict
from eviweave.material_io import material_bytes, pair_identity, validation_pool


ORIGIN = 'embedded_go_file_observation'


def _with_parts(program, receipts):
    parts = defaultdict(set)
    for part in program['parts']:
        parts[part['source']].update(tuple(span) for span in part['ranges'])
    for receipt in receipts:
        parts[receipt['source']].add(tuple(receipt['range']))
    return {**program, 'parts': [{'source': source, 'ranges': sorted(spans)} for source, spans in sorted(parts.items())],
            'support_sources': sorted(set(program['support_sources']) | parts.keys())}


def transfer_options(rooted, native_programs, authored, repository):
    """Prepare ordinary selector rows and exact source-backed package payloads."""
    original = validation_pool(authored, repository)
    authored_ids = {p['id'] for p in authored}
    packages, matches, added = {}, {}, []
    for (a_id, b_id), confirmed in rooted.items():
        left, right = native_programs[a_id], original[b_id]
        implementation = [receipt for link in confirmed for receipt in
                          (*link['guest']['loader_sources'], link['guest']['stdout_binding'])]
        a = {**_with_parts(left, (link['file_source'] for link in confirmed)),
             'agent_eligible': True, 'agent_carrier_ids': left['carrier_ids']}
        b = {**_with_parts(right, implementation), 'agent_eligible': b_id in authored_ids,
             'agent_carrier_ids': right['carrier_ids'] if b_id in authored_ids else []}
        ident = pair_identity(a, b)
        packages[ident] = [a, b]
        matches[ident] = [{'origin': ORIGIN, 'relation': {'A': a['id'], 'B': b['id'], 'links': confirmed}}]
        host = [a['path'], a['name']] if a['kind'] in {'formal_test', 'repository_test'} else [a_id]
        added.append({'A': a_id, 'B': b_id, 'complete_identity': ident,
                      'origin': ORIGIN, 'host': host, 'bytes': material_bytes(a) + material_bytes(b)})
    return added, packages, matches
