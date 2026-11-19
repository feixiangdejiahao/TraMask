"""Replace one supported Go fixture loop's aggregate rows with source instances.

The program text and every operation coordinate stay original. Unsupported
fixtures retain the ordinary profile and a concrete expansion diagnosis.
"""
from collections import defaultdict

from .anchors import _parser
from .go_fixture_bindings import fixture_bindings
from .program_search import program_profile


def _freeze(value):
    if isinstance(value, dict):
        return tuple((key, _freeze(item)) for key, item in sorted(value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _merge_loop_profiles(baseline, variants, instances, loop_range):
    groups = defaultdict(dict)
    offered = {}
    begin, end = loop_range
    for instance_index, analysis in [(None, baseline), *enumerate(variants)]:
        for occurrence in analysis['occurrences']:
            start, stop = occurrence['range']
            inside = begin <= start < stop <= end
            if inside == (instance_index is None):
                continue
            api, previous = occurrence['api'], occurrence['profile']
            key = _freeze(analysis['operations'][api][previous])
            source = analysis['operation_sources'][api][previous]
            owned = {kind: tuple(_freeze(values[index]) for index in occurrence['source_indices'].get(kind, ()))
                     for kind, values in source.items()}
            aggregate = groups[api].setdefault(key, {kind: set() for kind in source})
            for kind, values in owned.items():
                aggregate[kind].update(values)
            concrete = {name: value for name, value in occurrence.items()
                        if name not in {'profile', 'source_indices'}}
            identity = _freeze((api, key, concrete, owned))
            if identity not in offered:
                offered[identity] = {'api': api, 'key': key, 'occurrence': concrete,
                                     'owned': owned, 'instances': []}
            if instance_index is not None:
                offered[identity]['instances'].append(instance_index)

    operations, operation_sources, profile_indices, source_indices = {}, {}, {}, {}
    for api, rows in groups.items():
        operations[api] = sorted(rows, key=repr)
        operation_sources[api] = [{kind: sorted(values, key=repr) for kind, values in rows[key].items()}
                                  for key in operations[api]]
        for index, key in enumerate(operations[api]):
            profile_indices[api, key] = index
            source_indices[api, key] = {kind: {value: position for position, value in enumerate(values)}
                                       for kind, values in operation_sources[api][index].items()}
    occurrences = []
    for offer in offered.values():
        api, key = offer['api'], offer['key']
        indices = source_indices[api, key]
        occurrence = {**offer['occurrence'], 'profile': profile_indices[api, key],
            'source_indices': {kind: sorted(indices[kind][value] for value in values)
                               for kind, values in offer['owned'].items() if values}}
        if offer['instances']:
            occurrence['fixture_instances'] = offer['instances']
        occurrences.append(occurrence)
    issues, seen = [], set()
    for analysis in [baseline, *variants]:
        for issue in analysis['issues']:
            key = _freeze(issue)
            if key not in seen:
                issues.append(issue)
                seen.add(key)
    return {**baseline, 'operations': operations, 'operation_sources': operation_sources,
            'occurrences': sorted(occurrences, key=lambda row: (row['range'], row['api'], row['profile'])),
            'issues': issues,
            'fixture_expansion': {'applied': True, 'unknown': [], 'loop_range': tuple(loop_range),
                'instances': [instance['receipt'] for instance in instances]}}


def fixture_program_profile(program, *, collect_material_facts=False,
                            relation_projections=None, baseline=None):
    """Return the ordinary profile layout, with optional Go row expansion.

    ``baseline`` may reuse this program's ordinary profile from the same code.
    One table, one direct loop and every row must qualify. Local-return helper
    instances are deliberately unsupported here; their original indexed data
    stays in the unexpanded baseline. Other languages only forward the call.
    """
    if baseline is None:
        baseline = program_profile(program, collect_material_facts=collect_material_facts,
                                   relation_projections=relation_projections)
    if not program['path'].endswith('.go'):
        return baseline
    raw = program['text'].encode()
    extracted = fixture_bindings(raw, _parser('.go').parse(raw).root_node)
    tables, instances = extracted['tables'], extracted['instances']
    diagnosis = {'applied': False, 'tables': tables, 'unknown': list(extracted['unknown']),
                 'instances': [instance['receipt'] for instance in instances]}

    def unsupported(reason, **details):
        diagnosis['unknown'].append({'reason': reason, **details})
        return {**baseline, 'fixture_expansion': diagnosis}

    if not tables:
        return {**baseline, 'fixture_expansion': diagnosis}
    if len(tables) != 1:
        return unsupported('fixture_requires_single_table', table_count=len(tables))
    loops = {tuple(instance['receipt']['loop_range']) for instance in instances}
    if len(loops) > 1:
        return unsupported('fixture_requires_single_loop', loop_count=len(loops))
    table, = tables
    if (extracted['unknown'] or not instances or len(instances) != table['row_count']
            or {instance['receipt']['row_index'] for instance in instances} != set(range(table['row_count']))):
        return unsupported('fixture_rows_not_all_supported', row_count=table['row_count'],
                           supported_instances=len(instances))
    if baseline['local_return_instances']:
        return unsupported('unsupported_local_returns', instances=len(baseline['local_return_instances']))
    variants = [program_profile(program, relation_projections=relation_projections,
        field_bindings=instance['field_bindings'], fixture_context=instance['receipt'])
        for instance in instances]
    if any(variant['local_return_instances'] for variant in variants):
        return unsupported('unsupported_local_returns_after_binding')
    loop_range, = loops
    result = _merge_loop_profiles(baseline, variants, instances, loop_range)
    result['fixture_expansion']['tables'] = tables
    return result
