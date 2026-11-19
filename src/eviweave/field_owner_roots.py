"""Selection roots from source-owned field coincidence, without value erasure."""
from collections import defaultdict


def coalesce_field_roots(projection, *, coalescence='owner'):
    """Retain full port conditions and source aliases, quotient only root labels.

    The projection's public_field_sources own the field-to-slot association.
    In the default owner view, different slots/APIs remain distinct, while
    unknown/multiple owners and explicit target mappings keep the old target.
    This is a selection view, not field or program semantic equivalence.

    ``field_component`` instead shares the old field budgets across APIs:
    labels co-owned by one API/slot in a row are connected, and each task-local
    connected component is one target. API identity stays in complete cells.
    Every old field label shares its component, including unresolved owners;
    only proved owners create links. Aliases retain unresolved reasons without
    inventing input owners. Components do not describe equivalent fields.
    """
    if coalescence not in {'owner', 'field_component'}:
        raise ValueError(coalescence)
    programs, unresolved, roots = [], [], set()
    changed = []
    fields = coalesced = input_roots = changed_rows = 0
    for operations in projection['programs']:
        updated = {}
        for api, rows in operations.items():
            copied = []
            for row in rows:
                targets, aliases, component_aliases = set(row['targets']), [], []
                for target in row['targets']:
                    if not isinstance(target, tuple) or target[0] != 'public_field':
                        continue
                    fields += 1
                    sources = [source for source in row['receipt'].get('public_field_sources', ())
                               if source['field'] == target[1]]
                    ports = sorted({source['port'] for source in sources})
                    reason = ('explicit_target_mapping' if row['target_bindings'].get(target) else
                              'field_source_has_no_owner' if not ports else
                              'field_source_has_multiple_owners' if len(ports) != 1 else
                              'field_source_owner_unresolved' if ports[0] == 'input_unresolved' else None)
                    if reason is not None:
                        unresolved.append({'program': row['receipt']['program'], 'api': api,
                            'profile': row['profile'], 'target': target, 'owner_ports': ports,
                            'reason': reason})
                        if coalescence == 'field_component':
                            component_aliases.append({'target': target, 'sources': sources,
                                                      'owner_unresolved': reason})
                        continue
                    root = ('public_input', api, ports[0])
                    targets.remove(target)
                    targets.add(root)
                    roots.add(root)
                    alias = {'target': target, 'root': root, 'sources': sources}
                    aliases.append(alias)
                    if coalescence == 'field_component':
                        component_aliases.append(alias)
                    coalesced += 1
                if aliases:
                    changed_rows += 1
                    input_roots += len({alias['root'] for alias in aliases})
                    row = {**row, 'targets': tuple(sorted(targets, key=repr)),
                           'receipt': {**row['receipt'], 'field_root_aliases': aliases}}
                if component_aliases:
                    row = {**row, 'receipt': {**row['receipt'], 'field_root_aliases': component_aliases}}
                    changed.append(row)
                elif aliases:
                    changed.append(row)
                copied.append(row)
            updated[api] = copied
        programs.append(updated)
    census = {
        'public_field_targets': fields, 'coalesced_field_targets': coalesced,
        'selection_input_roots': input_roots, 'distinct_api_slot_roots': len(roots),
        'merged_field_targets': coalesced - input_roots, 'changed_rows': changed_rows,
        'unchanged_field_targets': len(unresolved), 'unresolved': unresolved}
    if coalescence == 'field_component':
        parents, edges = {}, set()

        def find(field):
            while parents[field] != field:
                field = parents[field]
            return field

        for row in changed:
            owners = {}
            for alias in row['receipt']['field_root_aliases']:
                field = alias['target'][1]
                parents.setdefault(field, field)
                if 'owner_unresolved' in alias:
                    continue
                if alias['root'] in owners:
                    other = owners[alias['root']]
                    parents[find(field)] = find(other)
                    edges.add(tuple(sorted((field, other))))
                owners[alias['root']] = field
        members = defaultdict(list)
        for field in sorted(parents):
            members[find(field)].append(field)
        components = {field: ('public_fields', tuple(group))
                      for group in members.values() for field in group}
        component_rows = 0
        for row in changed:
            aliases = row['receipt']['field_root_aliases']
            targets = (set(row['targets']) - {alias['target'] for alias in aliases}
                       - {alias['root'] for alias in aliases if 'owner_unresolved' not in alias})
            aliases = [{**alias, 'root': components[alias['target'][1]]} for alias in aliases]
            component_roots = {alias['root'] for alias in aliases}
            row['targets'] = tuple(sorted(targets | component_roots, key=repr))
            row['receipt'] = {**row['receipt'], 'field_root_aliases': aliases}
            component_rows += len(component_roots)
        census.update(coalescence=coalescence, coalesced_field_targets=fields,
            selection_input_roots=component_rows, merged_field_targets=fields - component_rows,
            changed_rows=len(changed), unchanged_field_targets=0,
            field_components=sorted(set(components.values())), co_owner_edges=sorted(edges))
    return {**projection, 'programs': programs}, census
