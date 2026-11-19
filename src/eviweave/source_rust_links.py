"""Attach source-backed Rust helper declarations to explicit program entries.

Module declarations, imported nominal types and parsed calls justify candidates.
The closure follows calls inside each imported helper's module; calls into other
modules are recorded leaves. No execution, macro expansion or API equivalence is
inferred. All attached text consists of original source ranges.
"""
from collections import defaultdict, deque
import hashlib
from pathlib import PurePosixPath

from .rust_footprints import RustFootprints, imports, rust_syntax, walk
from .validation_programs import _closure, _merge_ranges, _source_index


def _module_graph(sources, syntax_cache=None):
    """Read file-module declarations once for one exact source-version view."""
    by_path = {s['path']: sid for sid, s in sources.items()}
    syntax_cache = {} if syntax_cache is None else syntax_cache
    children, parents, receipts, unresolved = defaultdict(list), defaultdict(list), [], []
    for path, sid in by_path.items():
        root = rust_syntax(sources[sid], syntax_cache)['root']
        for node in root.named_children:
            if node.type != 'mod_item' or node.has_error:
                continue
            name = node.child_by_field_name('name').text.decode()
            if node.child_by_field_name('body') is not None:
                unresolved.append({'source': sid, 'range': [node.start_byte, node.end_byte],
                                   'reason': 'inline_module_context_not_expanded'})
                continue
            parent = PurePosixPath(path).parent
            stem = PurePosixPath(path).stem
            directories = {parent, parent / stem} if stem not in {'lib', 'main', 'mod'} else {parent}
            candidates = sorted({str(directory / suffix) for directory in directories
                                 for suffix in (name + '.rs', name + '/mod.rs')} & by_path.keys())
            previous = node.prev_named_sibling
            custom_path = False
            while previous is not None and previous.type in {'attribute_item', 'line_comment', 'block_comment'}:
                if previous.type == 'attribute_item' and 'path' in previous.text.decode():
                    custom_path = True
                previous = previous.prev_named_sibling
            if custom_path or len(candidates) != 1:
                unresolved.append({'source': sid, 'range': [node.start_byte, node.end_byte],
                                   'reason': 'module_file_not_uniquely_bound', 'candidates': candidates,
                                   'custom_path_attribute': custom_path})
                continue
            target = candidates[0]
            children[path].append((name, target))
            parents[target].append(path)
            receipts.append({'source': sid, 'range': [node.start_byte, node.end_byte],
                             'module_name': name, 'target_source': by_path[target],
                             'basis': 'unique_declared_module_file_candidate'})
    return by_path, children, parents, receipts, unresolved


def _module_context(graph, origin):
    """Bind one source entry to its uniquely declared file-module tree."""
    by_path, children, parents, receipts, original_issues = graph
    unresolved = list(original_issues)
    ancestors, pending = set(), [origin]
    while pending:
        path = pending.pop()
        if path not in ancestors:
            ancestors.add(path)
            pending.extend(parents[path])
    roots = sorted(path for path in ancestors if not parents[path])
    modules = {path: 'unbound_' + hashlib.sha256(path.encode()).hexdigest()[:16] for path in by_path}
    if len(roots) != 1:
        unresolved.append({'path': origin, 'reason': 'compilation_unit_root_not_unique', 'roots': roots})
        return modules, receipts, unresolved
    root = roots[0]
    unit = 'unit_' + hashlib.sha256(root.encode()).hexdigest()[:16]
    pending, assigned = [(root, unit)], defaultdict(set)
    while pending:
        path, name = pending.pop()
        if name in assigned[path]:
            continue
        assigned[path].add(name)
        if len(assigned[path]) > 1:
            unresolved.append({'path': path, 'reason': 'multiple_module_contexts', 'modules': sorted(assigned[path])})
            continue
        pending.extend((target, name + '.' + child) for child, target in children[path])
    for path, choices in assigned.items():
        if len(choices) == 1:
            modules[path] = next(iter(choices))
    return modules, receipts, unresolved


def _lexical_scope(node):
    parent = node.parent
    while parent is not None and parent.type not in {'block', 'source_file', 'declaration_list'}:
        parent = parent.parent
    return parent


class _Index(RustFootprints):
    def _import_tables(self):
        scopes = {}

        def scope(sid, module, node):
            scopes[module] = sid, node
            for child in node.named_children:
                if child.type == 'mod_item' and child.child_by_field_name('body') is not None:
                    scope(sid, module + '.' + child.child_by_field_name('name').text.decode(),
                          child.child_by_field_name('body'))

        for sid, file in self.files.items():
            scope(sid, file['module'], file['root'])

        def absolute(module, target):
            head, sep, tail = target.partition('.')
            if head == 'crate':
                return module.split('.')[0] + sep + tail
            if head == 'self':
                return module + sep + tail
            if head == 'super':
                parent = module.rsplit('.', 1)[0]
                return absolute(parent, tail) if tail.startswith('super.') else parent + '.' + tail
            if module + '.' + head in scopes:
                return module + '.' + target
            return target

        def wildcard_paths(node, prefix=()):
            if node.type == 'scoped_use_list':
                path = tuple(node.child_by_field_name('path').text.decode().split('::'))
                yield from wildcard_paths(node.child_by_field_name('list'), (*prefix, *path))
            elif node.type == 'use_list':
                for child in node.named_children:
                    yield from wildcard_paths(child, prefix)
            elif node.type == 'use_wildcard':
                path = tuple(node.named_children[0].text.decode().split('::')) if node.named_children else ()
                yield '.'.join((*prefix, *path))

        aliases, exports, evidence, globs = defaultdict(set), defaultdict(dict), defaultdict(list), []
        for module, (sid, body) in scopes.items():
            raw = self.files[sid]['raw']
            for declaration in body.named_children:
                public = any(n.type == 'visibility_modifier' for n in declaration.named_children)
                if declaration.type == 'use_declaration':
                    receipt = self.receipt(sid, declaration, kind='source_import_binding')
                    for alias, target in imports(raw, declaration).items():
                        symbol, target = module + '.' + alias, absolute(module, target)
                        aliases[symbol].add(target)
                        evidence[symbol].append(receipt)
                        if public:
                            exports[module].setdefault(alias, set()).add(target)
                    for prefix in wildcard_paths(declaration.child_by_field_name('argument')):
                        globs.append((module, absolute(module, prefix), public, receipt))
                elif public and declaration.type in {'struct_item', 'enum_item', 'trait_item', 'type_item', 'function_item'}:
                    name = declaration.child_by_field_name('name').text.decode()
                    exports[module].setdefault(name, set()).add(module + '.' + name)
        changed = True
        while changed:
            changed = False
            for module, target, public, receipt in globs:
                for name, choices in list(exports[target].items()):
                    symbol = module + '.' + name
                    before = len(aliases[symbol])
                    aliases[symbol].update(choices)
                    if receipt not in evidence[symbol]:
                        evidence[symbol].append(receipt)
                    for inherited in evidence[target + '.' + name]:
                        if inherited not in evidence[symbol]:
                            evidence[symbol].append(inherited)
                    if public:
                        exports[module].setdefault(name, set()).update(choices)
                    changed |= len(aliases[symbol]) != before
        self._source_aliases, self._alias_evidence = aliases, evidence
        self._binding_evidence = defaultdict(list)
        for symbol, targets in aliases.items():
            if len(targets) > 1:
                self.issues.append({'reason': 'ambiguous_import_alias', 'symbol': symbol, 'targets': sorted(targets)})

    def canonical(self, sid, name):
        if not hasattr(self, '_source_aliases'):
            self._import_tables()
        spelling = name.replace('::', '.')
        local = self.files[sid]['module'] + '.' + spelling.partition('.')[0]
        if len(self._source_aliases[local]) > 1:
            return '?'
        result = super().canonical(sid, name)
        receipts = list(self._alias_evidence[local])
        seen = set()
        while result not in seen:
            seen.add(result)
            targets = self._source_aliases[result]
            if not targets or targets == {result}:
                for receipt in receipts:
                    if receipt not in self._binding_evidence[sid, result]:
                        self._binding_evidence[sid, result].append(receipt)
                return result
            if len(targets) > 1:
                return '?'
            receipts.extend(self._alias_evidence[result])
            result = next(iter(targets))
        self.issues.append({'source': sid, 'reason': 'cross_module_alias_cycle', 'symbol': name})
        return '?'

    def type_evidence(self, typ, include_deref=False):
        return [*super().type_evidence(typ, include_deref),
                *self._binding_evidence[self._effect_source, typ[0]]]

    def free_function(self, sid, name, call, bindings):
        if name in bindings:
            return []
        # Nested function declarations belong to their actual lexical block.
        visible = []
        for key in self.free.get((self.files[sid]['module'], name), []):
            entry = self.functions[key]
            if entry['source'] != sid:
                continue
            scope = _lexical_scope(entry['node'])
            if scope.start_byte <= call.start_byte < call.end_byte <= scope.end_byte:
                visible.append((scope.end_byte - scope.start_byte, key))
        if visible:
            nearest = min(size for size, _ in visible)
            return [key for size, key in visible if size == nearest]
        symbol = self.canonical(sid, name)
        module, _, leaf = symbol.rpartition('.')
        return [key for key in self.free.get((module, leaf), [])
                if _lexical_scope(self.functions[key]['node']).type == 'source_file']

    def function_effects(self, key):
        if key in self.memo:
            return self.memo[key]
        entry = self.functions[key]
        sid, node = entry['source'], entry['node']
        self._effect_source = sid
        # A local import that changes an existing nominal binding is not a
        # file-level alias. Preserve this unsupported scope instead of guessing.
        outer = self.files[sid]['imports']
        for child in walk(node):
            if child.type != 'use_declaration':
                continue
            local = imports(self.files[sid]['raw'], child.parent)
            changed = sorted(name for name in local if name in outer and local[name] != outer[name])
            if changed:
                return {'definition': self.definition(key), 'events': [], 'bindings': {}, 'control': None,
                        'reads': {}, 'writes': {}, 'edges': [], 'unresolved': [
                    self.receipt(sid, child, reason='local_import_shadows_file_alias', names=changed)]}
        result = super().function_effects(key)
        result['unresolved'].extend(self.receipt(sid, child, reason='macro_body_not_analyzed_for_calls')
                                    for child in walk(node) if child.type == 'macro_invocation')
        return result


def _with_attributes(node):
    start = node.start_byte
    previous = node.prev_named_sibling
    while previous is not None and previous.type in {'attribute_item', 'line_comment', 'block_comment'}:
        start = previous.start_byte
        previous = previous.prev_named_sibling
    return [start, node.end_byte]


def _edge_receipt(edge):
    """Export the shared resolver's edge without its internal lookup key."""
    return {key: value for key, value in edge.items() if key != 'target'}


def _entry_contexts(by_source, sources, submitted, syntax_cache, stats):
    """Group entries first, then retain only one typed compilation unit."""
    graphs, contexts = {}, {}
    for origin, entries in by_source.items():
        selected = dict(submitted)
        selected[sources[origin]['path']] = origin
        view = {sid: sources[sid] for sid in selected.values()}
        version = tuple(sorted(view))
        if version not in graphs:
            graphs[version] = _module_graph(view, syntax_cache)
        modules, receipts, issues = _module_context(graphs[version], sources[origin]['path'])
        unit = modules[sources[origin]['path']].split('.')[0]
        context = version, unit
        if context not in contexts:
            bound = {sid: source for sid, source in view.items()
                     if modules[source['path']] == unit or modules[source['path']].startswith(unit + '.')}
            contexts[context] = bound, modules, receipts, issues, []
        contexts[context][-1].append((origin, entries))
    stats['source_views'] = len(graphs)
    stats['index_contexts'] = len(contexts)
    stats['typed_file_visits'] = sum(len(context[0]) for context in contexts.values())
    lexical = {}
    for view, modules, receipts, issues, entries in contexts.values():
        index = _Index(view, '', module_context=modules, include_tests=True, syntax_cache=syntax_cache)
        for key, entry in list(index.functions.items()):
            parent = entry['node'].parent
            while parent is not None and parent.type != 'mod_item':
                parent = parent.parent
            if parent is not None:
                del index.functions[key]
                container = index.methods[entry['owner'], entry['name']] if entry['owner'] else index.free[index.files[entry['source']]['module'], entry['name']]
                container.remove(key)
        for origin, programs in entries:
            yield origin, programs, view, index, receipts, issues, lexical
        del index


def link_rust_program_sources(programs, sources, submitted_sha):
    """Return programs with imported helper parts and auditable call candidates.

    Existing entries retain their identities and original body spans. A view is
    made from submitted source versions with the entry's own source substituted
    at its path. This is a candidate attachment, never a claim of a historical
    common execution. No new carrier, donor program or ranking is created.
    Typed lookup is limited to the uniquely source-declared module unit.
    Other units and unresolved external dependencies are unknown, not absent.
    """
    submitted = {}
    for sid, source in sorted(sources.items()):
        if source['path'].endswith('.rs') and submitted_sha.get(source['path']) == source['sha256']:
            submitted.setdefault(source['path'], sid)
    by_source = defaultdict(list)
    for program in programs:
        if program['path'].endswith('.rs'):
            by_source[program['source']].append(program)
    replacements, connections, unresolved = {}, [], []
    summaries, events, contexts = {}, {}, {}

    def summarize(index, key):
        local = index.function_effects(key)
        identity = local['definition']['id']
        if identity not in summaries:
            summaries[identity] = {'definition': local['definition'], 'control': local['control'],
                                   'bindings': local['bindings'],
                                   'events': [event['id'] for event in local['events']],
                                   'edges': [_edge_receipt(edge) for edge in local['edges']],
                                   'unresolved': local['unresolved']}
            events.update((event['id'], event) for event in local['events'])
        return local
    syntax_cache, stats = {}, {}
    for origin, entries, view, index, module_receipts, issues, lexical in _entry_contexts(
            by_source, sources, submitted, syntax_cache, stats):
        contexts[index.resolution_context] = index.resolution_context_evidence
        for program in entries:
            start, end = program['body_range']
            roots = [key for key, entry in index.functions.items()
                     if entry['source'] == origin and start <= entry['node'].start_byte < entry['node'].end_byte <= end]
            entry_edges = []
            for root in roots:
                local = summarize(index, root)
                unresolved.extend({'program': program['id'], **row} for row in local['unresolved'])
                entry_edges.extend(edge for edge in local['edges'] if edge['definition']['source'] != origin)
            seeds = {edge['target'] for edge in entry_edges}
            if not seeds:
                continue
            pending = deque((key, index.files[key[0]]['module'], 0) for key in seeds)
            depths, edges, leaves = {}, [], []
            while pending:
                key, module, depth = pending.popleft()
                if key in depths:
                    continue
                depths[key] = depth
                local = summarize(index, key)
                unresolved.extend({'program': program['id'], **row} for row in local['unresolved'])
                for edge in local['edges']:
                    receipt = _edge_receipt(edge)
                    if index.files[edge['target'][0]]['module'] == module:
                        edges.append(receipt)
                        pending.append((edge['target'], module, depth + 1))
                    else:
                        leaves.append(receipt)
            # Inspect each public leaf's immediate declared calls, once. This
            # is an interface summary, not recursive material closure or taint.
            leaf_calls, leaf_definitions = [], {}
            for edge in leaves:
                definition = edge['definition']
                leaf_definitions[definition['id']] = definition
            for definition in leaf_definitions.values():
                local = summarize(index, (definition['source'], definition['start']))
                unresolved.extend({'program': program['id'], 'basis': 'public_leaf_declaration', **row}
                                  for row in local['unresolved'])
                leaf_calls.extend({'caller_definition': definition, **_edge_receipt(edge)}
                                  for edge in local['edges'])
            ranges = defaultdict(list)
            for key in depths:
                entry = index.functions[key]
                sid, node = entry['source'], entry['node']
                file = index.files[sid]
                if sid not in lexical:
                    lexical[sid] = _source_index(view[sid]['path'], file['raw'], file['root'])
                ranges[sid].extend(_closure(lexical[sid], *_with_attributes(node)))
                if entry['owner']:
                    for owner_sid, owner_node in index.symbols[entry['owner']]:
                        if owner_sid == sid:
                            ranges[sid].extend(_closure(lexical[sid], *_with_attributes(owner_node)))
            for edge in [*entry_edges, *edges, *leaves]:
                for binding in edge['receiver_type_evidence']:
                    if binding.get('kind') == 'source_import_binding':
                        ranges[binding['source']].append([binding['start'], binding['end']])
            for sid, spans in ranges.items():
                file = index.files[sid]
                for node in walk(file['root']):
                    if node.type == 'use_declaration' and node.parent == file['root']:
                        spans.append(_with_attributes(node))
                    elif node.type in {'impl_item', 'mod_item'}:
                        body = node.child_by_field_name('body')
                        if body is not None and any(body.start_byte < a < b < body.end_byte for a, b in spans):
                            spans.extend([[_with_attributes(node)[0], body.start_byte + 1],
                                          [body.end_byte - 1, node.end_byte]])
                ranges[sid] = _merge_ranges(spans)
            merged = {part['source']: part['ranges'] for part in program['parts']}
            merged[origin] = program['ranges']
            for sid, spans in ranges.items():
                merged[sid] = _merge_ranges([*merged.get(sid, []), *spans])
            updated = dict(program)
            updated['ranges'] = merged[origin]
            updated['text'] = '\n'.join(sources[origin]['text'].encode()[a:b].decode() for a, b in merged[origin])
            updated['parts'] = [{'source': sid, 'ranges': merged[sid]} for sid in sorted(merged) if sid != origin]
            updated['support_sources'] = [origin, *sorted(sid for sid in merged if sid != origin)]
            replacements[program['id']] = updated
            connections.append({'program': program['id'], 'kind': 'rust_imported_declaration_closure',
                                'certainty': 'source_candidate_not_common_execution',
                                'entry_calls': [_edge_receipt(edge) for edge in entry_edges],
                                'internal_edges': edges, 'public_leaf_calls': leaves,
                                'public_leaf_declared_calls': leaf_calls,
                                'definitions': [index.definition(key) for key in depths],
                                'module_bindings': module_receipts,
                                'import_bindings': [index.receipt(origin, node)
                                                    for node in index.files[origin]['root'].named_children
                                                    if node.type == 'use_declaration'],
                                'parts': [{'source': sid, 'ranges': spans} for sid, spans in sorted(ranges.items())],
                                'closure_bytes': sum(b - a for spans in ranges.values() for a, b in spans),
                                'max_internal_call_depth': max(depths.values()),
                                'source_version_basis': 'submitted_dependencies_with_exact_entry_source'})
        unresolved.extend({'origin_source': origin, **row} for row in [*issues, *index.issues])
        # The generator's remaining reference is released before building the
        # next context. Immutable syntax and lexical ranges remain shared.
        del index
    stats['parsed_file_versions'] = len(syntax_cache)
    return {'programs': [replacements.get(p['id'], p) for p in programs],
            'connections': connections, 'unresolved': unresolved, 'index_stats': stats,
            'definition_summaries': summaries, 'events': events, 'resolution_contexts': contexts}
