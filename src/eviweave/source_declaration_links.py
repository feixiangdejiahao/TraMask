"""Source-backed Go declaration/caller candidates with submitted-state closures.

A shared declaration is retrieval evidence, never proof that two calls execute
on the same object. Submitted go.mod sources bind import paths to module roots.
Packages without module metadata may use a unique multi-component directory
suffix; receipts retain that weaker basis. Closures follow named references,
not neighboring files or all functions returning a parameter type.
"""
from collections import defaultdict, deque
import hashlib
from pathlib import PurePosixPath
import re

from .source_parameter_relations import _GoFile, _go_type_base, _nodes, _span
from .validation_programs import _closure, _go_build_headers, _merge_ranges, _source_index


class _File(_GoFile):
    def __init__(self, sid, entry):
        super().__init__(entry['path'], entry['text'])
        self.sid, self.sha = sid, entry['sha256']
        self.imports, self.unnamed_imports, self.declarations = defaultdict(list), [], []
        self.package = None
        if self.root.has_error:
            return
        package = next((n for n in self.root.named_children if n.type == 'package_clause'), None)
        if package is None:
            return
        self.package = (str(PurePosixPath(self.path).parent), self.text(package.named_children[0]))
        for node in _nodes(self.root):
            if node.type == 'import_spec':
                path = self.text(node.child_by_field_name('path'))[1:-1]
                name = node.child_by_field_name('name')
                if name is None:
                    self.unnamed_imports.append(path)
                else:
                    self.imports[self.text(name)].append(path)
        for node in self.root.named_children:
            if node.type in {'function_declaration', 'method_declaration'}:
                receiver = node.child_by_field_name('receiver')
                owner = '' if receiver is None else self.text(_go_type_base(receiver.named_children[0].child_by_field_name('type')))
                self._add(node, self.text(node.child_by_field_name('name')), owner, 'callable')
            elif node.type in {'type_declaration', 'var_declaration', 'const_declaration'}:
                for spec in _nodes(node):
                    if spec.type in {'type_spec', 'type_alias', 'var_spec', 'const_spec'}:
                        for name in spec.children_by_field_name('name'):
                            self._add(node, self.text(name), '', 'type' if spec.type.startswith('type_') else 'value', spec)

    def _add(self, node, name, owner, kind, spec=None):
        self.declarations.append({'file': self, 'node': node, 'spec': spec or node,
                                  'name': name, 'owner': owner, 'kind': kind,
                                  'id': (self.sid, *_span(node), name)})

    def receipt(self, node):
        return {'source': self.sid, 'path': self.path, 'sha256': self.sha, 'range': list(_span(node))}


class _Index:
    def __init__(self, sources, submitted_sha):
        self.sources, self.files, self.unresolved = sources, {}, []
        self.declarations, self.packages = defaultdict(list), set()
        self.module_roots = {str(PurePosixPath(path).parent): None for path in submitted_sha
                             if PurePosixPath(path).name == 'go.mod'}
        captured_modules = set()
        for sid, entry in sorted(sources.items()):
            if PurePosixPath(entry['path']).name != 'go.mod' or submitted_sha.get(entry['path']) != entry['sha256']:
                continue
            captured_modules.add(entry['path'])
            # Module paths are normally bare tokens. Quoted paths without
            # escapes have the same spelling; other forms remain explicit
            # unresolved metadata, never an inferred module identity.
            directives = re.findall(r'(?m)^[ \t]*module\b[^\n]*', entry['text'])
            match = (re.fullmatch(r'module[ \t]+(?:"([^"\\]+)"|([^\s"\'`]+))[ \t\r]*(?://[^\n]*)?',
                                 directives[0].strip()) if len(directives) == 1 else None)
            if match is None:
                self.unresolved.append({'reason': 'unresolved_go_module_directive', 'source': sid,
                                        'path': entry['path'], 'sha256': entry['sha256']})
                continue
            root = str(PurePosixPath(entry['path']).parent)
            self.module_roots[root] = {'module_path': match[1] or match[2], 'module_root': root,
                                      'source': sid, 'path': entry['path'], 'sha256': entry['sha256']}
        self.unresolved.extend({'reason': 'submitted_go_module_source_missing', 'path': path,
                                'sha256': submitted_sha[path]}
                               for path in sorted(submitted_sha) if PurePosixPath(path).name == 'go.mod'
                               and path not in captured_modules)
        self.production, seen = [], set()
        for sid, entry in sorted(sources.items()):
            path = entry['path']
            if not path.endswith('.go') or path.endswith('_test.go') or submitted_sha.get(path) != entry['sha256']:
                continue
            version = path, entry['sha256']
            if version in seen:
                continue
            seen.add(version)
            source = self.file(sid)
            if source.package is None:
                continue
            self.production.append(source)
            self.packages.add(source.package)
            for declaration in source.declarations:
                self.declarations[source.package, declaration['owner'], declaration['name']].append(declaration)
        self.module_packages, self.unowned_packages = defaultdict(list), set()
        for package in sorted(self.packages):
            directory = PurePosixPath(package[0])
            roots = [root for root in self.module_roots if directory.is_relative_to(root)]
            if not roots:
                self.unowned_packages.add(package)
                continue
            root = max(roots, key=lambda p: len(PurePosixPath(p).parts))
            module = self.module_roots[root]
            if module is not None:
                relative = directory.relative_to(root)
                path = module['module_path'] + ('' if str(relative) == '.' else '/' + str(relative))
                self.module_packages[path].append((package, module))
        self.import_cache = {}
        self.direct_dependencies = {}

    def file(self, sid):
        if sid not in self.files:
            source = _File(sid, self.sources[sid])
            self.files[sid] = source
            if source.root.has_error:
                self.unresolved.append({'reason': 'source_parse_error', 'source': sid, 'path': source.path,
                    'sha256': source.sha, 'ranges': [list(_span(n)) for n in _nodes(source.root) if n.type == 'ERROR' or n.is_missing]})
            elif source.package is None:
                self.unresolved.append({'reason': 'source_package_clause_missing', 'source': sid,
                                        'path': source.path, 'sha256': source.sha})
        return self.files[sid]

    def imported(self, source, alias):
        options = list(source.imports.get(alias, ()))
        for path in source.unnamed_imports:
            bound = self.import_path(path)
            if bound is not None and bound[0][1] == alias:
                options.append(path)
        options = sorted(set(options))
        if not options:
            return None
        if len(options) != 1:
            row = {'reason': 'ambiguous_import_alias', 'source': source.sid, 'alias': alias, 'import_paths': options}
            if row not in self.unresolved:
                self.unresolved.append(row)
            return None
        return self.import_path(options[0])

    def import_path(self, path):
        if path not in self.import_cache:
            modules = [module for module in self.module_roots.values() if module is not None
                       and (path == module['module_path'] or path.startswith(module['module_path'] + '/'))]
            longest = max((len(module['module_path']) for module in modules), default=0)
            modules = [module for module in modules if len(module['module_path']) == longest]
            if len(modules) > 1:
                self.import_cache[path] = None
                self.unresolved.append({'reason': 'ambiguous_go_module_identity', 'import_path': path,
                                        'candidates': modules})
                return None
            candidates = self.module_packages[path]
            if candidates:
                self.import_cache[path] = None
                if len(candidates) == 1:
                    package, module = candidates[0]
                    self.import_cache[path] = (package, {
                        'basis': 'submitted_go_module_path', 'import_path': path,
                        'source_directory': package[0], 'module': module})
                else:
                    self.unresolved.append({'reason': 'ambiguous_go_module_package', 'import_path': path,
                                            'candidates': [{'package': package, 'module': module}
                                                           for package, module in candidates]})
                return self.import_cache[path]
            if modules:
                self.import_cache[path] = None
                return None
            parts, matches = PurePosixPath(path).parts, []
            for package in self.unowned_packages:
                directory = PurePosixPath(package[0]).parts
                size = 0
                for a, b in zip(reversed(parts), reversed(directory)):
                    if a != b:
                        break
                    size += 1
                if size >= 2:
                    matches.append((size, package))
            best = max((size for size, _ in matches), default=0)
            options = [package for size, package in matches if size == best]
            self.import_cache[path] = ((options[0], {'basis': 'unique_multicomponent_import_directory_suffix',
                                                   'import_path': path, 'source_directory': options[0][0]})
                                       if len(options) == 1 else None)
            if len(options) > 1:
                self.unresolved.append({'reason': 'ambiguous_import_directory_suffix', 'import_path': path,
                                        'candidates': sorted(options)})
        return self.import_cache[path]

    def declaration(self, package, owner, name):
        choices = self.declarations[package, owner, name]
        if len(choices) == 1:
            return choices[0]
        if len(choices) > 1:
            row = {'reason': 'ambiguous_named_declaration', 'package': package, 'owner': owner, 'name': name,
                   'candidates': [self.receipt(d) for d in choices]}
            if row not in self.unresolved:
                self.unresolved.append(row)
        return None

    @staticmethod
    def receipt(declaration):
        return {**declaration['file'].receipt(declaration['node']),
                'package': declaration['file'].package, 'owner': declaration['owner'], 'name': declaration['name']}

    def type_name(self, source, node):
        node = _go_type_base(node)
        spelling = source.text(node)
        # Resolve the name where this type is declared, not where its eventual
        # value is consumed. Local aliases and type parameters stay unknown.
        name = spelling.split('.', 1)[0]
        if source.bindings.key(name, node)[:-1] != source.bindings.file:
            self.unresolved.append({'reason': 'lexical_type_name_shadowed',
                                    'name': name, 'type': spelling, **source.receipt(node)})
            return None
        if '.' in spelling:
            alias, name = spelling.split('.', 1)
            imported = self.imported(source, alias)
            return None if imported is None else (imported[0], name, [imported[1]])
        declaration = self.declaration(source.package, '', spelling)
        return None if declaration is None or declaration['kind'] != 'type' else (source.package, spelling, [])

    def generic_call(self, source, function):
        """Go's parser may represent an instantiated call as a conversion.

        Only a lexically unshadowed, source-bound generic callable makes that
        AST node a call. An indexed value or ordinary type conversion does not.
        """
        function = _go_type_base(function) if function.type == 'generic_type' else function
        if function.type in {'qualified_type', 'selector_expression'}:
            operand = function.child_by_field_name('package') or function.child_by_field_name('operand')
            name = function.child_by_field_name('name') or function.child_by_field_name('field')
            if operand.type not in {'identifier', 'package_identifier'} or not source.unbound_function_name(operand):
                return None
            imported = self.imported(source, source.text(operand))
            if imported is None:
                return None
            declaration = self.declaration(imported[0], '', source.text(name))
            trace = [imported[1]]
        else:
            if function.type not in {'identifier', 'type_identifier'} or not source.unbound_function_name(function):
                return None
            name = source.text(function)
            if source not in self.production and any(d['kind'] == 'callable' and not d['owner']
                    and d['name'] == name for d in source.declarations):
                return None
            declaration, trace = self.declaration(source.package, '', name), []
        if declaration is None or declaration['kind'] != 'callable' or declaration['node'].child_by_field_name('type_parameters') is None:
            return None
        return declaration, trace

    def call(self, source, node, seen=frozenset()):
        if node.type == 'type_conversion_expression':
            return self.generic_call(source, node.child_by_field_name('type'))
        function = node.child_by_field_name('function')
        if function.type in {'generic_type', 'index_expression'}:
            return self.generic_call(source, function.child_by_field_name('operand') or function)
        if function.type == 'identifier':
            if not source.unbound_function_name(function):
                return None
            name = source.text(function)
            local = [d for d in source.declarations if d['kind'] == 'callable' and not d['owner'] and d['name'] == name]
            if local and source not in self.production:
                # A test-local provider is not the production declaration with
                # the same spelling. Its calls are visited independently.
                return None
            declaration = self.declaration(source.package, '', name)
            return None if declaration is None or declaration['kind'] != 'callable' else (declaration, [])
        if function.type != 'selector_expression':
            return None
        operand, name = function.child_by_field_name('operand'), source.text(function.child_by_field_name('field'))
        if operand.type == 'identifier' and source.unbound_function_name(operand):
            imported = self.imported(source, source.text(operand))
            if imported is not None:
                declaration = self.declaration(imported[0], '', name)
                return None if declaration is None or declaration['kind'] != 'callable' else (declaration, [imported[1]])
        receiver = self.receiver(source, operand, seen)
        if receiver is None:
            return None
        declaration = self.declaration(receiver[0], receiver[1], name)
        return None if declaration is None else (declaration, receiver[2])

    def receiver(self, source, node, seen=frozenset(), output=0):
        if node.type == 'identifier':
            key = source.sid, source.key(node)
            if key in seen:
                return None
            if source.key(node) in source.types:
                return self.type_name(source, source.types[source.key(node)])
            definition = source.definition(node)
            return None if definition is None else self.receiver(source, definition[0], seen | {key}, definition[1])
        if node.type in {'call_expression', 'type_conversion_expression'}:
            target = self.call(source, node, seen)
            if target is None:
                return None
            declaration, trace = target
            results = declaration['file'].result_nodes(declaration['node'])
            result = None if output >= len(results) else self.type_name(declaration['file'], results[output])
            return None if result is None else (result[0], result[1], trace + result[2])
        if node.type in {'parenthesized_expression', 'unary_expression'} and len(node.named_children) == 1:
            return self.receiver(source, node.named_children[0], seen, output)
        if node.type == 'composite_literal':
            return self.type_name(source, node.child_by_field_name('type'))
        if node.type == 'selector_expression':
            owner = self.receiver(source, node.child_by_field_name('operand'), seen)
            if owner is None:
                return None
            declaration = self.declaration(owner[0], '', owner[1])
            if declaration is None:
                return None
            field = source.text(node.child_by_field_name('field'))
            entries = [n for n in _nodes(declaration['spec']) if n.type == 'field_declaration'
                       and field in [declaration['file'].text(name) for name in n.children_by_field_name('name')]]
            if len(entries) != 1:
                return None
            result = self.type_name(declaration['file'], entries[0].child_by_field_name('type'))
            return None if result is None else (result[0], result[1], owner[2] + result[2])
        return None

    def dependencies(self, declaration):
        source = declaration['file']
        found = {}
        for node in _nodes(declaration['node']):
            if node.type in {'call_expression', 'type_conversion_expression'}:
                target = self.call(source, node)
                if target is not None and target[0]['file'].package == source.package and target[0]['id'] != declaration['id']:
                    found[target[0]['id']] = target[0]
            if node.type not in {'identifier', 'type_identifier'}:
                continue
            parent = node.parent
            if parent.type in {'qualified_type', 'package_clause', 'import_spec'}:
                continue
            if node in parent.children_by_field_name('name'):
                continue
            binding = parent
            while binding.type in {'expression_list', 'parenthesized_expression'}:
                binding = binding.parent
            if binding.type in {'short_var_declaration', 'range_clause', 'receive_statement'}:
                left = binding.child_by_field_name('left')
                if (left is not None and left.start_byte <= node.start_byte < node.end_byte <= left.end_byte
                        and any(c.type == ':=' for c in binding.children)):
                    continue
            if parent.type == 'selector_expression' and parent.child_by_field_name('field') == node:
                continue
            name = source.text(node)
            if source.key(node)[:-1] != source.bindings.file or name in source.imports:
                continue
            provider = self.declaration(source.package, '', name)
            if provider is not None and provider['id'] != declaration['id']:
                found[provider['id']] = provider
        return list(found.values())

    def donor(self, declaration):
        pending, depths, declarations = deque([(declaration, 0)]), {}, {}
        while pending:
            provider, depth = pending.popleft()
            if provider['id'] in depths:
                continue
            depths[provider['id']], declarations[provider['id']] = depth, provider
            key = provider['id']
            if key not in self.direct_dependencies:
                self.direct_dependencies[key] = self.dependencies(provider)
            pending.extend((child, depth + 1) for child in self.direct_dependencies[key])
        spans = defaultdict(list)
        for provider in declarations.values():
            source = provider['file']
            spans[source.sid].append(_span(provider['node']))
        for sid, rows in spans.items():
            source = self.file(sid)
            rows.extend(_span(n) for n in source.root.named_children if n.type in {'package_clause', 'import_declaration'})
            rows.extend(_go_build_headers(source.raw, source.root))
        ranges = {sid: _merge_ranges(rows) for sid, rows in spans.items()}
        for sid, rows in ranges.items():
            # Keep the original Go statement terminator when the last selected
            # declaration ends before its newline (for example a struct type).
            end = rows[-1][1]
            if self.file(sid).raw[end:end + 1] == b'\n':
                rows[-1][1] += 1
        source, node = declaration['file'], declaration['node']
        start, end = _span(node)
        identity = hashlib.sha256((source.sid + '\0' + str(start) + ':' + str(end)).encode()).hexdigest()
        return {'id': identity, 'source': source.sid, 'path': source.path, 'sha256': source.sha,
                'name': declaration['name'], 'kind': 'production_declaration_caller', 'agent_eligible': False,
                'ranges': ranges[source.sid], 'body_range': [start, end],
                'text': '\n'.join(source.raw[a:b].decode() for a, b in ranges[source.sid]),
                'carrier_ids': [], 'execution_actions': [],
                'support_sources': [source.sid] + sorted(sid for sid in ranges if sid != source.sid),
                'parts': [{'source': sid, 'ranges': ranges[sid]} for sid in sorted(ranges) if sid != source.sid],
                'basis': 'submitted_caller_declaration_and_referenced_same_package_declarations',
                'closure': {'max_depth': max(depths.values()), 'declarations': len(declarations),
                            'source_files': len(ranges), 'selected_bytes': sum(b-a for rows in ranges.values() for a,b in rows),
                            'declaration_receipts': [{**self.receipt(d), 'depth': depths[key]} for key,d in declarations.items()]}}


def recover_declaration_donors(agent_programs, sources, submitted_sha, *, include_called_definitions=False):
    """Return production caller ancestors of a statically bound A declaration.

    Inputs use the existing recovery source/program schemas. Only submitted
    non-test Go sources supply B declarations and closure parts. Agent source
    versions retain their own scopes and are never replaced by a later file.
    ``include_called_definitions`` also exposes the directly bound callee as
    one concrete B. Its call range belongs to the closed A text, while source
    receipts retain original coordinates. This is a static dependency edge,
    not evidence that the callee or all of its closure executed.
    """
    if not any(p['path'].endswith('.go') for p in agent_programs):
        return {'programs': [], 'connections': [], 'unresolved': []}
    index = _Index(sources, submitted_sha)
    callers = defaultdict(list)
    for source in index.production:
        for declaration in source.declarations:
            if declaration['kind'] != 'callable':
                continue
            for node in _nodes(declaration['node']):
                if node.type in {'call_expression', 'type_conversion_expression'}:
                    target = index.call(source, node)
                    if target is not None:
                        callers[target[0]['id']].append((declaration, node, target[1]))
    paths = {}

    def ancestors(target):
        if target['id'] not in paths:
            pending, seen, rows = deque([(target, [])]), {target['id']}, []
            while pending:
                child, path = pending.popleft()
                for caller, call, trace in callers[child['id']]:
                    if caller['id'] in seen:
                        continue
                    seen.add(caller['id'])
                    edge = {'caller': index.receipt(caller), 'call': caller['file'].receipt(call),
                            'callee': index.receipt(child), 'import_binding': trace}
                    route = path + [edge]
                    rows.append((caller, route))
                    pending.append((caller, route))
            paths[target['id']] = rows
        return paths[target['id']]

    donors, connections = {}, []
    for program in agent_programs:
        if not program['path'].endswith('.go'):
            continue
        source = index.file(program['source'])
        if source.package is None:
            continue
        evidence = defaultdict(list)
        for node in _nodes(source.root):
            if node.type not in {'call_expression', 'type_conversion_expression'} or not any(a <= node.start_byte < node.end_byte <= b for a,b in program['ranges']):
                continue
            target = index.call(source, node)
            if target is None:
                continue
            if include_called_definitions:
                declaration, trace = target
                if declaration['id'] not in donors:
                    donors[declaration['id']] = index.donor(declaration)
                donor = donors[declaration['id']]
                offset = 0
                for start, end in program['ranges']:
                    if start <= node.start_byte < node.end_byte <= end:
                        call_range = [offset + node.start_byte - start,
                                      offset + node.end_byte - start]
                        break
                    offset += end - start + 1
                connections.append({'A': program['id'], 'B': donor['id'],
                    'kind': 'imported_operation_definition',
                    'certainty': 'static_bound_call_to_submitted_definition',
                    'call_range': call_range, 'definition_range': donor['body_range'],
                    'definition_path': [{'B': donor['id'], 'call_source': {'program': program['id']},
                        'call_range': call_range, 'definition_range': donor['body_range'],
                        'resolution': [index.receipt(declaration)]}],
                    'source_receipts': [{'A_call': source.receipt(node),
                        'definition': index.receipt(declaration), 'import_binding': trace}]})
            for caller, path in ancestors(target[0]):
                evidence[caller['id']].append({'A_call': source.receipt(node), 'shared_definition': index.receipt(target[0]),
                    'B_call': path[-1]['call'], 'caller_path': path, 'reverse_call_hops': len(path),
                    'import_binding': target[1] + [binding for edge in path for binding in edge['import_binding']]})
                if caller['id'] not in donors:
                    donors[caller['id']] = index.donor(caller)
        for caller_id, receipts in evidence.items():
            donor = donors[caller_id]
            connections.append({'A': program['id'], 'B': donor['id'], 'kind': 'shared_definition_caller_path',
                                'certainty': 'source_candidate_not_execution_or_dynamic_target',
                                'relation_key': ('shared_definition_caller_path', donor['path'], tuple(donor['body_range'])),
                                'source_receipts': receipts})
    return {'programs': list(donors.values()), 'connections': connections, 'unresolved': index.unresolved}


def link_go_imported_constants(programs, sources, submitted_sha):
    """Attach referenced imported const declarations without adding programs.

    The only cross-file version view supplied here is the submitted snapshot.
    Consequently both the entry and every scanned attachment must match it;
    historical entries remain unchanged with an explicit unresolved receipt.
    A reference selects its complete const declaration (including grouped/iota
    members), then the existing same-source lexical closure. Further imported
    const references in those ranges are followed, never unrelated constants.
    Import receipts retain the existing resolver's basis; a directory-suffix
    candidate is not promoted to an exact module-path resolution.
    Primary text, body ranges, identities and validation eligibility are kept.
    """
    eligible, unresolved = [], []
    for program in programs:
        if not program['path'].endswith('.go'):
            continue
        if submitted_sha.get(program['path']) != program['sha256']:
            unresolved.append({'program': program['id'], 'source': program['source'],
                               'path': program['path'], 'sha256': program['sha256'],
                               'submitted_sha256': submitted_sha.get(program['path']),
                               'reason': 'program_source_not_in_submitted_dependency_view'})
        else:
            eligible.append(program)
    if not eligible:
        return {'programs': programs, 'connections': [], 'unresolved': unresolved,
                'index_stats': {'parsed_file_versions': 0, 'const_closures': 0}}

    index = _Index(sources, submitted_sha)
    selectors, lexical, closures = {}, {}, {}

    def references(sid):
        if sid not in selectors:
            source = index.file(sid)
            found = []
            if not source.root.has_error:
                for node in _nodes(source.root):
                    if node.type != 'selector_expression':
                        continue
                    operand = node.child_by_field_name('operand')
                    if operand.type != 'identifier' or not source.unbound_function_name(operand):
                        continue
                    imported = index.imported(source, source.text(operand))
                    if imported is None:
                        continue
                    target = index.declaration(imported[0], '', source.text(node.child_by_field_name('field')))
                    if target is not None and target['node'].type == 'const_declaration':
                        found.append((node, target, imported[1]))
            selectors[sid] = found
        return selectors[sid]

    replacements, connections = {}, []
    for program in eligible:
        sections = [{'source': program['source'], 'ranges': program['ranges']}, *program['parts']]
        pending = deque((part['source'], part['ranges']) for part in sections)
        seen_references, seen_declarations, bad_versions = set(), set(), set()
        additions, edges = defaultdict(list), []
        while pending:
            sid, ranges = pending.popleft()
            entry = sources[sid]
            if not entry['path'].endswith('.go'):
                continue
            if submitted_sha.get(entry['path']) != entry['sha256']:
                if sid not in bad_versions:
                    unresolved.append({'program': program['id'], 'source': sid, 'path': entry['path'],
                                       'sha256': entry['sha256'], 'submitted_sha256': submitted_sha.get(entry['path']),
                                       'reason': 'attachment_source_not_in_submitted_dependency_view'})
                    bad_versions.add(sid)
                continue
            for node, target, binding in references(sid):
                if not any(a <= node.start_byte < node.end_byte <= b for a, b in ranges):
                    continue
                key = sid, *_span(node)
                if key in seen_references:
                    continue
                seen_references.add(key)
                source, declaration = target['file'], target['node']
                edges.append({'reference': index.file(sid).receipt(node),
                              'declaration': index.receipt(target), 'import_binding': binding})
                key = source.sid, *_span(declaration)
                if key in seen_declarations:
                    continue
                seen_declarations.add(key)
                if key not in closures:
                    if source.sid not in lexical:
                        lexical[source.sid] = _source_index(source.path, source.raw, source.root)
                    spans = _closure(lexical[source.sid], *_span(declaration))
                    # Preserve the source's implicit statement terminator at
                    # the end of a standalone Go declaration fragment.
                    end = spans[-1][1]
                    if source.raw[end:end + 1] == b'\n':
                        spans[-1][1] += 1
                    closures[key] = spans
                spans = closures[key]
                additions[source.sid].extend(spans)
                pending.append((source.sid, spans))
        if not additions:
            continue
        # Keep existing attachment metadata/order. Only merge ranges belonging
        # to the same named source; new providers become explicit parts.
        parts = [dict(part) for part in program['parts']]
        positions = {part['source']: i for i, part in enumerate(parts)}
        for sid, spans in sorted(additions.items()):
            if sid in positions:
                part = parts[positions[sid]]
                part['ranges'] = _merge_ranges([*part['ranges'], *spans])
            else:
                parts.append({'source': sid, 'ranges': _merge_ranges(spans)})
        replacements[program['id']] = {
            **program, 'parts': parts,
            'support_sources': list(dict.fromkeys([*program['support_sources'], *(p['source'] for p in parts)])),
        }
        connections.append({'program': program['id'], 'kind': 'go_imported_constant_declaration_closure',
                            'certainty': 'source_material_not_execution_or_sufficiency',
                            'source_version_basis': 'entry_and_dependencies_match_submitted_snapshot',
                            'references': edges,
                            'parts': [{'source': sid, 'ranges': _merge_ranges(spans)}
                                      for sid, spans in sorted(additions.items())]})
    return {'programs': [replacements.get(p['id'], p) for p in programs],
            'connections': connections, 'unresolved': unresolved + index.unresolved,
            'index_stats': {'parsed_file_versions': len(index.files), 'const_closures': len(closures)}}
