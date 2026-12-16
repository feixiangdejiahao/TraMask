"""Potential Go source context of an already observed named test consumer.

The source universe is the executable producer's captured snapshot. These are
static declaration dependencies, including inline callback bodies, not claims
that a branch, callback, registration or interface implementation executed.
The public search attaches this context; the low-level execution-input adapter
also supports an explicit receipt-only material ablation.
"""
from collections import defaultdict, deque
import json

from .source_parameter_relations import _nodes, _span
from .source_task_entries import _GoTaskIndex, _go_arguments
from .validation_programs import _merge_ranges


def _producer_binding(trace):
    """Keep the reused resolver's identity evidence, naming this historical view."""
    return [{**row, 'basis': 'executable_producer_go_module_path',
             'raw_index_basis': row['basis']}
            if row.get('basis') == 'submitted_go_module_path' else row for row in trace]


def _callback_scope(source, node, declaration):
    callbacks, parent = [], node.parent
    while parent is not None and parent != declaration['node']:
        if parent.type == 'func_literal':
            callbacks.append(source.receipt(parent))
        parent = parent.parent
    return {'location_context': 'inline_callback_body' if callbacks else 'declaration_body',
            'enclosing_function_literals': callbacks}


def consumer_source_closure(unit, execution, sources, *, cache=None):
    """Close named source dependencies within one exact producer source view.

    ``unit`` is a real Go test already selected by ``_consumer_test_unit``.
    Source/program/execution objects use the existing recovered-material schema.
    A caller-owned cache reuses the closure for the same consumer and producer
    snapshot, independently of the number of file inputs that execution read.
    Missing source text and conflicting versions remain explicit unknowns.
    """
    producer_ids = tuple(sorted(set(execution['producer_repository_sources'])))
    key = (unit['id'], unit['source'], unit['sha256'], tuple(unit['body_range']),
           json.dumps([unit['ranges'], unit['parts'], unit.get('helper_dependencies', ())], sort_keys=True),
           tuple(sorted(execution['executable_version'].items())),
           tuple((sid, sources[sid]['sha256'] if sid in sources else None) for sid in producer_ids))
    if cache is not None and key in cache:
        return {**cache[key], 'cache_hit': True}
    unresolved, versions = [], defaultdict(lambda: defaultdict(list))
    for sid in producer_ids:
        if sid not in sources:
            unresolved.append({'reason': 'producer_source_text_not_recovered', 'source': sid})
            continue
        entry = sources[sid]
        versions[entry['path']][entry['sha256']].append(sid)
    conflicts = {path for path, rows in versions.items() if len(rows) > 1}
    unresolved.extend({'reason': 'producer_source_version_conflict', 'path': path,
                       'source_ids_by_sha256': dict(versions[path])}
                      for path in sorted(conflicts))
    root = {'program': unit['id'], 'source': unit['source'], 'path': unit['path'],
            'sha256': unit['sha256'], 'range': unit['body_range'], 'name': unit['name']}
    result = {'root': root, 'source_view': 'observed_executable_producer_snapshot',
              'producer_repository_sources': list(producer_ids),
              'executable_version': execution['executable_version'],
              'context_only': True, 'dynamic_execution_claim': False,
              'parts': [], 'declarations': [], 'edges': [], 'unresolved': unresolved}

    def finish():
        # Index ambiguity and parse receipts are data about this source view.
        seen, issues = set(), []
        for issue in result['unresolved']:
            identity = repr(issue)
            if identity not in seen:
                seen.add(identity)
                issues.append(issue)
        result['unresolved'] = issues
        result['binding_status'] = 'unknown' if issues else 'resolved'
        if cache is not None:
            cache[key] = result
        return {**result, 'cache_hit': False}

    if unit['source'] not in producer_ids:
        unresolved.append({'reason': 'consumer_unit_not_in_executable_producer', **root})
        return finish()
    if unit['path'] in conflicts:
        return finish()

    snapshot = {sid: sources[sid] for sid in producer_ids if sid in sources
                and sources[sid]['path'] not in conflicts}
    snapshot_sha = {path: next(iter(rows)) for path, rows in versions.items() if path not in conflicts}
    index = _GoTaskIndex(snapshot, snapshot_sha)
    # The ordinary source index excludes test declarations from production
    # retrieval. This consumer context additionally indexes captured test files;
    # only a referenced declaration is copied into the closure below.
    test_versions = set()
    ordered = [unit['source'], *(sid for sid in snapshot if sid != unit['source'])]
    for sid in ordered:
        entry = snapshot[sid]
        version = entry['path'], entry['sha256']
        if not entry['path'].endswith('_test.go') or version in test_versions:
            continue
        test_versions.add(version)
        source = index.file(sid)
        if source.package is None:
            continue
        index.production.append(source)
        for declaration in source.declarations:
            index.declarations[source.package, declaration['owner'], declaration['name']].append(declaration)

    # Keep actual helper argument receipts only when their exact source belongs
    # to this executable; submitted or other historical helpers cannot enter.
    helper_edges = []
    for edge in unit.get('helper_dependencies', ()):
        bound = [edge['reference'], edge['declaration']]
        if 'invocation' in edge:
            bound.append(edge['invocation'])
        if all(receipt['source'] in snapshot for receipt in bound):
            helper_edges.append(edge)
        else:
            unresolved.append({'reason': 'bound_helper_not_in_executable_producer',
                               'helper_dependency': edge})
    material_parts = [part for part in unit['parts'] if part['source'] in snapshot]
    index.material({**unit, 'parts': material_parts, 'helper_dependencies': helper_edges})
    source = index.file(unit['source'])
    roots = [d for d in source.declarations if d['kind'] == 'callable'
             and d['name'] == unit['name'] and list(_span(d['node'])) == unit['body_range']]
    if len(roots) != 1:
        unresolved.append({'reason': 'consumer_named_declaration_not_recovered', **root})
        unresolved.extend(index.unresolved)
        return finish()

    selected, pending = {}, deque([(roots[0], 0)])
    spans = defaultdict(list)
    for part in [unit, *unit['parts']]:
        if part['source'] in snapshot:
            spans[part['source']].extend(map(tuple, part['ranges']))
        else:
            unresolved.append({'reason': 'consumer_unit_part_not_in_executable_producer',
                               'source': part['source'], 'ranges': part['ranges']})

    def add(parent, provider, depth, relation, **context):
        result['edges'].append({'relation': relation, 'from': index.receipt(parent),
                                'to': index.receipt(provider), 'dynamic_execution_claim': False,
                                **context})
        pending.append((provider, depth + 1))

    def module_context(trace):
        for step in trace:
            if 'module' in step:
                sid = step['module']['source']
                spans[sid].append((0, len(snapshot[sid]['text'].encode())))

    while pending:
        declaration, depth = pending.popleft()
        if declaration['id'] in selected:
            continue
        selected[declaration['id']] = declaration, depth
        source, node = declaration['file'], declaration['node']
        spans[source.sid].append(_span(node))
        spans[source.sid].extend(_span(n) for n in source.root.named_children
                                 if n.type in {'package_clause', 'import_declaration'})
        called = set()
        for child in _nodes(node):
            if child.type != 'call_expression':
                continue
            scope = _callback_scope(source, child, declaration)
            bound = index.call(source, child)
            if bound is None:
                unresolved.append({'reason': 'consumer_call_binding_unresolved',
                    'call': {**source.receipt(child), 'text': source.text(child)},
                    'function': source.text(child.child_by_field_name('function')),
                    'dynamic_execution_claim': False, **scope})
                continue
            provider, trace = bound
            trace = _producer_binding(trace)
            module_context(trace)
            called.add(provider['id'])
            add(declaration, provider, depth, 'named_call_source_context',
                call={**source.receipt(child), 'text': source.text(child)}, binding_trace=trace,
                arguments=_go_arguments(source, child, provider, trace), **scope)
        for provider in index.dependencies(declaration):
            if provider['id'] not in called:
                add(declaration, provider, depth, 'referenced_declaration_source_context',
                    basis='existing_binding_aware_index_dependencies')
        # Import-qualified values/types/functions referenced without a direct
        # call also carry source context (constants, config types, callbacks).
        for child in _nodes(node):
            if child.type == 'qualified_type':
                alias, name = source.text(child).split('.', 1)
                alias_node = child.named_children[0]
            elif child.type == 'selector_expression':
                alias_node = child.child_by_field_name('operand')
                if alias_node.type != 'identifier':
                    continue
                alias = source.text(alias_node)
                name = source.text(child.child_by_field_name('field'))
            else:
                continue
            if not source.unbound_function_name(alias_node):
                continue
            imported = index.imported(source, alias)
            if imported is None:
                unresolved.append({'reason': 'qualified_consumer_reference_unresolved',
                    'reference': {**source.receipt(child), 'text': source.text(child)},
                    'qualifier': alias})
                continue
            package, trace = imported[0], _producer_binding([imported[1]])
            provider = index.declaration(package, '', name)
            if provider is None:
                unresolved.append({'reason': 'imported_consumer_declaration_unresolved',
                    'reference': {**source.receipt(child), 'text': source.text(child)},
                    'binding_trace': trace})
                continue
            if provider['id'] in called:
                continue
            module_context(trace)
            add(declaration, provider, depth, 'imported_declaration_source_context',
                reference={**source.receipt(child), 'text': source.text(child)}, binding_trace=trace,
                **_callback_scope(source, child, declaration))

    result['declarations'] = [{**index.receipt(declaration), 'kind': declaration['kind'],
                               'node_type': declaration['node'].type, 'depth': depth}
                              for declaration, depth in selected.values()]
    for sid, ranges in sorted(spans.items()):
        ranges = _merge_ranges(ranges)
        raw = snapshot[sid]['text'].encode()
        if ranges and raw[ranges[-1][1]:ranges[-1][1] + 1] == b'\n':
            ranges[-1][1] += 1
        result['parts'].append({'source': sid, 'path': snapshot[sid]['path'],
            'sha256': snapshot[sid]['sha256'], 'ranges': ranges,
            'kind': 'potential_consumer_source_context',
            'text': b'\n'.join(raw[start:end] for start, end in ranges).decode()})
    result['closure'] = {'declarations': len(selected), 'source_files': len(spans),
        'max_depth': max(depth for _, depth in selected.values()),
        'selected_bytes': sum(len(part['text'].encode()) for part in result['parts'])}
    unresolved.extend(index.unresolved)
    return finish()
