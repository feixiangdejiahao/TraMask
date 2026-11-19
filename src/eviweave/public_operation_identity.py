"""Remove public-operation credit only for a proved different Go method.

This adapter does not admit, remove, or extend material programs. API metadata
contains declaration sources only; it must never become a donor or a part.
Unresolved receivers, aliases, interfaces, and promoted methods retain credit.
"""

from collections import defaultdict
from copy import deepcopy
import hashlib

from .program_ranking import public_guidance
from .source_declaration_links import _File, _Index
from .source_parameter_relations import _nodes, _patch_sources


class _MethodIndex(_Index):
    def __init__(self, sources, submitted_sha, api_metadata):
        self.metadata_packages = {}
        self.test_package = None
        self.test_declarations = defaultdict(list)
        self.test_source_ids = set()
        super().__init__(sources, submitted_sha)
        # Test declarations can identify a receiver without becoming material
        # or production dependencies. Keep their exact package namespace and
        # snapshot. Append competing declarations so the shared unique lookup
        # remains unknown instead of overwriting a production declaration.
        self.test_declaration_sources, seen = [], set()
        for sid, entry in sorted(sources.items()):
            version = entry['path'], entry['sha256']
            if (not entry['path'].endswith('_test.go') or version in seen
                    or submitted_sha.get(entry['path']) != entry['sha256']):
                continue
            seen.add(version)
            source = self.file(sid)
            if source.root.has_error:
                continue
            # A no-result callable cannot supply a receiver, but its name must
            # still keep a competing declaration from appearing unique.
            declarations = [declaration for declaration in source.declarations
                            if declaration['kind'] in {'type', 'callable'}]
            for declaration in declarations:
                self.test_declarations[source.package, declaration['owner'], declaration['name']].append(declaration)
            if declarations:
                self.test_source_ids.add(sid)
                self.test_declaration_sources.append({'source': sid, 'path': source.path,
                    'sha256': source.sha, 'package': source.package, 'declarations': len(declarations),
                    'basis': 'submitted_test_declaration_identity_metadata'})
        for entry in api_metadata:
            sid = 'api_metadata:' + entry['sha256']
            source = _File(sid, entry)
            if source.root.has_error:
                self.unresolved.append({'reason': 'api_metadata_parse_error', 'source': sid})
                continue
            source.package = ('api_metadata:' + entry['import_path'], source.package[1])
            self.metadata_packages[entry['import_path']] = (source.package, {
                'basis': 'explicit_api_metadata', 'import_path': entry['import_path'],
                'source': sid, 'path': entry['path'], 'sha256': entry['sha256'],
                'image_id': entry['image_id']})
            for declaration in source.declarations:
                self.declarations[source.package, declaration['owner'], declaration['name']].append(declaration)

    def declaration(self, package, owner, name):
        tests = self.test_declarations[package, owner, name] if package == self.test_package else ()
        if not tests:
            return super().declaration(package, owner, name)
        choices = [*self.declarations[package, owner, name], *tests]
        if len(choices) == 1:
            return choices[0]
        row = {'reason': 'ambiguous_named_declaration', 'package': package, 'owner': owner, 'name': name,
               'candidates': [self.receipt(declaration) for declaration in choices]}
        if row not in self.unresolved:
            self.unresolved.append(row)
        return None

    def import_path(self, path):
        if path in self.metadata_packages:
            return self.metadata_packages[path]
        return super().import_path(path)

    def type_name(self, source, node):
        result = super().type_name(source, node)
        if result is None:
            return None
        declaration = self.declaration(result[0], '', result[1])
        if declaration is None:
            return None
        if declaration['spec'].type == 'type_alias':
            self.unresolved.append({'reason': 'type_alias_owner_unresolved',
                                    **self.receipt(declaration)})
            return None
        if declaration['file'].sid in self.test_source_ids:
            return (result[0], result[1], [*result[2], {
                'basis': 'submitted_test_type_declaration', **self.receipt(declaration)}])
        return result

    def call(self, source, node, seen=frozenset()):
        result = super().call(source, node, seen)
        if result is None:
            return None
        declaration, trace = result
        if declaration['file'].sid in self.test_source_ids:
            return declaration, [*trace, {
                'basis': 'submitted_test_callable_declaration', **self.receipt(declaration)}]
        return result

    def receiver(self, source, node, seen=frozenset(), output=0):
        if node.type == 'type_assertion_expression':
            # If this assertion succeeds, its first result has the explicitly
            # named type. The comma-ok result is a separate boolean slot.
            # This proves neither assertion success nor method execution.
            if output != 0:
                return None
            kind = node.child_by_field_name('type')
            spelling = source.text(kind)
            result = self.type_name(source, kind)
            return None if result is None else (result[0], result[1], result[2] + [{
                'basis': 'explicit_type_assertion_result_type', 'asserted_type': spelling,
                'output': output, **source.receipt(node)}])
        if node.type == 'call_expression':
            function = node.child_by_field_name('function')
            if function.type == 'identifier' and source.unbound_function_name(function):
                name = source.text(function)
                arguments = node.child_by_field_name('arguments').named_children
                if (name == 'new' and name not in source.functions and len(arguments) == 1
                        and self.declaration(source.package, '', name) is None):
                    result = self.type_name(source, arguments[0])
                    return None if result is None else (result[0], result[1], result[2] + [{
                        'basis': 'unshadowed_language_builtin_new', **source.receipt(node)}])
                # A test-local helper's explicit result type is usable metadata.
                # Its body and arguments are not interpreted as a runtime value.
                results = source.functions.get(name, ())
                if output < len(results):
                    declarations = [declaration for declaration in source.declarations
                        if declaration['kind'] == 'callable' and not declaration['owner']
                        and declaration['name'] == name]
                    if len(declarations) != 1:
                        self.unresolved.append({'reason': 'ambiguous_program_function_signature',
                            'function': name, **source.receipt(node)})
                        return None
                    candidates = self.declarations[source.package, '', name]
                    if source.package == self.test_package:
                        candidates = [*candidates, *self.test_declarations[source.package, '', name]]
                    if len(candidates) > 1:
                        self.declaration(source.package, '', name)
                        return None
                    result = self.type_name(source, source.result_nodes(declarations[0]['node'])[output])
                    return None if result is None else (result[0], result[1], result[2] + [{
                        'basis': 'same_program_function_result_type', 'function': name,
                        'output': output, **source.receipt(node)}])
        return super().receiver(source, node, seen, output)


def bind_public_method_identities(programs, projection, issue, patch, sources,
                                  submitted_sha, *, api_metadata=()):
    """Return a copied projection with proved foreign root/binding credit removed.

``api_metadata`` entries have path, text, sha256, import_path, and image_id.
The caller owns capture/version validation. Patch declarations must additionally
match exact captured postimages before they can constrain a public method name.
Each program's ``source`` names its existing captured origin. Test declaration
metadata is visible only when that origin matches the submitted file version,
and only within this material's exact package, never through dependency imports.
"""
    guidance = public_guidance(issue, patch)
    index = _MethodIndex(sources, submitted_sha, api_metadata)
    postimages, patch_issues = _patch_sources(patch, sources)
    postimage_sha = {path: hashlib.sha256(text.encode()).hexdigest()
                     for path, text, _ in postimages}
    candidates = defaultdict(set)
    for declaration in guidance['operation_contract']['patch_declarations']:
        if declaration['name'] in guidance['api_names'] and declaration['basis'] != 'removed':
            candidates[declaration['name']].add((declaration['path'], declaration['owner']))
    expected, target_issues = {}, []
    for name, owners in candidates.items():
        resolved = []
        for path, owner in sorted(owners, key=repr):
            matches = [declaration for values in index.declarations.values() for declaration in values
                       if owner is not None and declaration['owner'] == owner and declaration['name'] == name
                       and (declaration['file'].path == path or declaration['file'].path.endswith('/' + path))
                       and declaration['file'].sha == postimage_sha.get(path)]
            if len(matches) != 1:
                target_issues.append({'name': name, 'path': path, 'owner': owner,
                                      'reason': 'patch_method_postimage_unresolved'})
                break
            resolved.append(matches[0])
        else:
            expected[name] = resolved

    answer = deepcopy(projection)
    receipts, removed_roots, removed_bindings = [], [], []
    for program, operations in zip(programs, answer['programs']):
        index.test_package = None
        if not program['path'].endswith('.go'):
            continue
        root_rows = [row for rows in operations.values() for row in rows
                     if row['api'] in row['targets'] and 'return_provenance' not in row['receipt']
                     and row['api'].rsplit('.', 1)[-1] in expected]
        if not root_rows:
            continue
        source = _File('program:' + program['id'], {
            'path': program['path'], 'text': program['text'],
            'sha256': hashlib.sha256(program['text'].encode()).hexdigest()})
        if source.root.has_error:
            receipts.append({'program': program['id'], 'status': 'unknown',
                             'reason': 'program_source_parse_error'})
            continue
        origin = sources[program['source']]
        index.test_package = (source.package if origin['path'] == program['path']
            and program['sha256'] == origin['sha256'] == submitted_sha.get(origin['path']) else None)
        if index.test_package is None:
            index.unresolved.append({'reason': 'material_origin_not_submitted_for_test_identity',
                'program': program['id'], 'source': program['source'],
                'path': origin['path'], 'sha256': origin['sha256']})
        calls = {(n.start_byte, n.end_byte): n for n in _nodes(source.root) if n.type == 'call_expression'}
        foreign = set()
        original_direct = {(row['api'], row['profile'], id(row)) for row in root_rows}
        for row in root_rows:
            target, profile = row['api'], row['profile']
            allowed = expected[target.rsplit('.', 1)[-1]]
            allowed_ids = {declaration['id'] for declaration in allowed}
            statuses = []
            for span in row['receipt']['operation_ranges']:
                span = tuple(span)
                node = calls.get(span)
                resolved = None if node is None else index.call(source, node)
                record = {'program': program['id'], 'api': target, 'profile': profile,
                          'range': span, 'expected': [index.receipt(d) for d in allowed]}
                if resolved is None or not resolved[0]['owner']:
                    record.update(status='unknown', reason='direct_method_declaration_unresolved')
                else:
                    declaration, trace = resolved
                    record.update(status='match' if declaration['id'] in allowed_ids else 'foreign',
                                  declaration=index.receipt(declaration), trace=trace)
                    if record['status'] == 'foreign':
                        foreign.add((target, profile, span))
                statuses.append(record['status'])
                receipts.append(record)
            row['receipt']['public_method_identity'] = statuses
            if statuses and all(status == 'foreign' for status in statuses):
                row['targets'] = tuple(t for t in row['targets'] if t != target)
                removed_roots.append({'program': program['id'], 'api': target, 'profile': profile,
                                      'ranges': row['receipt']['operation_ranges']})

        for rows in operations.values():
            for row in rows:
                retained = {}
                for target, bindings in row['target_bindings'].items():
                    kept = []
                    for binding in bindings:
                        if binding['basis'] not in {'target_input_recipe', 'local_return_provenance'}:
                            kept.append(binding)
                            continue
                        spans = [span for span in binding['target_ranges']
                                 if (target, binding['target_profile'], tuple(span)) not in foreign]
                        if len(spans) != len(binding['target_ranges']):
                            removed_bindings.append({'program': program['id'], 'api': row['api'],
                                'profile': row['profile'], 'binding': binding,
                                'retained_target_ranges': spans})
                        if spans:
                            kept.append({**binding, 'target_ranges': tuple(spans)})
                    if kept:
                        retained[target] = kept
                    elif (row['api'], row['profile'], id(row)) not in original_direct or target != row['api']:
                        row['targets'] = tuple(t for t in row['targets'] if t != target)
                row['target_bindings'] = retained
                row['receipt']['target_port_bindings'] = [binding
                    for bindings in retained.values() for binding in bindings]
    answer['public_method_identity'] = {'occurrences': receipts, 'removed_roots': removed_roots,
        'removed_bindings': removed_bindings, 'issues': [*patch_issues, *target_issues, *index.unresolved],
        'test_declaration_sources': index.test_declaration_sources,
        'api_metadata_sources': [{k: entry[k] for k in ('path', 'sha256', 'import_path', 'image_id')}
                                 for entry in api_metadata]}
    return answer
