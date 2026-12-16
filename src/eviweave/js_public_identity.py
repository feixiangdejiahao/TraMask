"""Bind direct ES module calls to exported patch declarations.

Package maps and source files must be captured at the submitted state. They
are lookup metadata, never extra material in A+B. Only proven different
declarations lose target credit; unresolved calls retain the original rows.
"""
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import PurePosixPath
import posixpath

from .anchors import _parser, test_path
from .directed_index import _grammar
from .program_bindings import JavaScriptBindings
from .program_ranking import public_guidance
from .source_parameter_relations import _nodes, _patch_sources

SUFFIXES = ('.js', '.jsx', '.ts', '.tsx', '.mjs', '.mts', '.cjs', '.cts')


def _imports(raw, root, *, values_only=False):
    text = lambda node: raw[node.start_byte:node.end_byte].decode()
    imports = {}
    for node in root.named_children:
        if node.type != 'import_statement' or node.has_error:
            continue
        if values_only and any(c.type == 'type' for c in node.children):
            continue
        source = node.child_by_field_name('source')
        if source is None:
            continue
        module = text(source)[1:-1]
        for child in _nodes(node):
            if child.type == 'namespace_import':
                alias = next(n for n in child.named_children if n.type == 'identifier')
                imports[text(alias)] = (module, [])
            elif child.type == 'import_specifier':
                if values_only and any(c.type == 'type' for c in child.children):
                    continue
                name, alias = child.child_by_field_name('name'), child.child_by_field_name('alias')
                imports[text(alias or name)] = (module, [text(name)])
    return imports


def _reference(raw, expression):
    members = []
    while expression is not None and expression.type == 'member_expression':
        field = expression.child_by_field_name('property')
        members.insert(0, raw[field.start_byte:field.end_byte].decode())
        expression = expression.child_by_field_name('object')
    return expression, members


def imported_value_calls(raw, suffix):
    """Yield (module, export path) for observed calls on a file's value imports."""
    root = _parser(suffix).parse(raw).root_node
    imports = _imports(raw, root, values_only=True)
    if not imports:
        return
    bindings = JavaScriptBindings(raw, root)
    clipped = root.has_error and b'... [middle omitted] ...' in raw
    if clipped:
        # Broken scopes may flatten a parameter or local declaration into the file.
        # Only use an imported name with exactly the declaration and the observed use.
        visible = Counter(n.text for n in _nodes(root) if n.type in {
            'identifier', 'shorthand_property_identifier_pattern', 'shorthand_property_identifier'})

    def resolve(callee):
        base, members = _reference(raw, callee)
        if base is None or base.type != 'identifier':
            return None
        local = base.text.decode()
        if clipped and visible[base.text] != 2:
            return None
        if local in imports and bindings.key(local, base)[:-1] == bindings.file:
            module, exported = imports[local]
            return module, (*exported, *members)
        return None

    for node in _nodes(root):
        if node.type == 'call_expression':
            callee = node.child_by_field_name('function')
        elif node.type == 'ERROR' and clipped:
            # A clipped historical excerpt can end midway through an awaited call.
            # Require the actual syntax tokens around the callee, including its opening paren.
            children = [child for child in node.children if not child.is_extra]
            for before, expr, after in zip(children, children[1:], children[2:]):
                if before.type == 'await' and after.type == '(':
                    bound = resolve(expr)
                    if bound:
                        yield bound
            continue
        else:
            continue
        bound = resolve(callee)
        if bound:
            yield bound


class ModuleIndex:
    def __init__(self, sources, submitted_sha, metadata):
        self.sources = {entry['path']: entry for entry in sources.values()
                        if submitted_sha.get(entry['path']) == entry['sha256']}
        self.packages, self.parsed, self.issues = defaultdict(list), {}, []
        for entry in metadata:
            package = json.loads(entry['text'])
            if 'name' in package and 'exports' in package:
                self.packages[package['name']].append((entry, package['exports']))

    def relative(self, path, module):
        candidate = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
        # TypeScript source imports may use the emitted .js extension.
        alternatives = [candidate]
        if candidate.endswith(('.js', '.mjs', '.cjs')):
            alternatives += [str(PurePosixPath(candidate).with_suffix(suffix))
                             for suffix in ('.ts', '.tsx', '.mts', '.cts')]
        found = [p for p in alternatives if p in self.sources]
        return found[0] if len(found) == 1 else None

    def module(self, path, spelling):
        if spelling.startswith('/'):
            return self.relative(path, spelling)
        if spelling.startswith('.'):
            return self.relative(path, spelling)
        parts = spelling.split('/')
        name = '/'.join(parts[:2]) if spelling.startswith('@') else parts[0]
        candidates = self.packages[name]
        if len(candidates) != 1:
            return None
        metadata, exports = candidates[0]
        query = '.' + spelling[len(name):]
        if isinstance(exports, str):
            value = exports if query == '.' else None
        elif isinstance(exports, dict):
            value = exports.get(query)
            if query not in exports:
                patterns = [(key, target) for key, target in exports.items() if key.count('*') == 1
                            and query.startswith(key.split('*')[0]) and query.endswith(key.split('*')[1])]
                if patterns:
                    # Node's longest static prefix, then longest pattern wins.
                    key, target = max(patterns, key=lambda item: (len(item[0].split('*')[0]), len(item[0])))
                    before, after = key.split('*')
                    middle = query[len(before):len(query)-len(after) if after else None]
                    value = target.replace('*', middle) if isinstance(target, str) else None
        else:
            value = None
        if not isinstance(value, str):
            return None  # Conditional/blocked export needs a resolved environment.
        return self.relative(metadata['path'], value)

    def exports(self, path):
        if path in self.parsed:
            return self.parsed[path]
        entry = self.sources[path]
        raw = entry['text'].encode()
        root = _parser(_grammar(path)).parse(raw).root_node
        result = {}
        self.parsed[path] = result
        if root.has_error:
            self.issues.append({'path': path, 'reason': 'module_source_parse_error'})
        text = lambda node: raw[node.start_byte:node.end_byte].decode()
        imports = _imports(raw, root)
        bindings = JavaScriptBindings(raw, root)
        written = set()
        for node in _nodes(root):
            if node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                left = node.child_by_field_name('left') or node.child_by_field_name('argument')
                if left is not None:
                    written.update(key[-1] for key in bindings.written_keys(left) if key[:-1] == bindings.file)
            elif node.type == 'for_in_statement':
                written.update(key[-1] for key in bindings.written_keys(node.child_by_field_name('left'))
                               if key[:-1] == bindings.file)
        for node in root.named_children:
            if node.type != 'export_statement' or node.has_error:
                continue
            source = node.child_by_field_name('source')
            declaration = node.child_by_field_name('declaration')
            if declaration is not None:
                declared = (declaration.named_children if declaration.type in
                            {'lexical_declaration', 'variable_declaration'} else [declaration])
                for item in declared:
                    name = item.child_by_field_name('name')
                    if name is not None and name.type in {'identifier', 'type_identifier'}:
                        value = item.child_by_field_name('value')
                        if item.type in {'function_declaration', 'generator_function_declaration', 'class_declaration'}:
                            if text(name) not in written:
                                result[text(name)] = ('declaration', item.start_byte, item.end_byte)
                        elif (item.type == 'variable_declarator' and value is not None
                              and text(declaration).startswith('const ')):
                            if value.type in {'arrow_function', 'function_expression', 'generator_function', 'class'}:
                                result[text(name)] = ('declaration', item.start_byte, item.end_byte)
                            else:
                                head, members = _reference(raw, value)
                                if head is not None and head.type == 'identifier' and text(head) in imports:
                                    module, prefix = imports[text(head)]
                                    result[text(name)] = ('forward_alias', module, prefix + members)
            if source is None:
                continue
            module = text(source)[1:-1]
            for child in node.named_children:
                if child.type == 'namespace_export':
                    result[text(child.named_children[0])] = ('namespace', module)
                elif child.type == 'export_clause':
                    for spec in child.named_children:
                        if spec.type != 'export_specifier':
                            continue
                        name = spec.child_by_field_name('name')
                        alias = spec.child_by_field_name('alias')
                        result[text(alias or name)] = ('reexport', module, text(name))
        return result

    def declaration(self, path, members, seen=frozenset()):
        key = path, tuple(members)
        if path is None or not members or key in seen:
            return None
        exported = self.exports(path).get(members[0])
        if exported is None:
            return None
        if exported[0] == 'declaration':
            return (path, members[0], exported[1:]) if len(members) == 1 else None
        target = self.module(path, exported[1])
        rest = (members[1:] if exported[0] == 'namespace' else
                [*exported[2], *members[1:]] if exported[0] == 'forward_alias' else
                [exported[2], *members[1:]])
        return self.declaration(target, rest, seen | {key})


def bind_js_public_identities(programs, projection, issue, patch, sources, submitted_sha, metadata):
    index = ModuleIndex(sources, submitted_sha, metadata)
    guidance = public_guidance(issue, patch)
    names = guidance['api_names'] | set(guidance['operation_contract']['operation_names'])
    postimages, issues = _patch_sources(patch, sources, suffixes=SUFFIXES)
    expected = defaultdict(set)
    for relative, text, _ in postimages:
        if test_path(relative):
            continue
        sha = hashlib.sha256(text.encode()).hexdigest()
        paths = [path for path, entry in index.sources.items()
                 if (path == relative or path.endswith('/' + relative)) and entry['sha256'] == sha]
        if len(paths) != 1:
            issues.append({'path': relative, 'reason': 'submitted_patch_module_unresolved'})
            continue
        path = paths[0]
        for name in names & index.exports(path).keys():
            declaration = index.declaration(path, [name])
            if declaration is not None:
                expected[name].add(declaration)
    answer = {**projection, 'programs': list(projection['programs'])}
    receipts, removed_roots, removed_bindings = [], [], []
    for program_id, (program, operations) in enumerate(zip(programs, projection['programs'], strict=True)):
        if not program['path'].endswith(SUFFIXES):
            continue
        root_rows = [row for rows in operations.values() for row in rows
                     if row['api'] in row['targets'] and 'return_provenance' not in row['receipt']
                     and row['api'].rsplit('.', 1)[-1] in expected]
        if not root_rows:
            continue
        raw = program['text'].encode()
        root = _parser(_grammar(program['path'])).parse(raw).root_node
        if root.has_error:
            issues.append({'program': program['id'], 'reason': 'program_source_parse_error'})
            continue
        bindings, imports = JavaScriptBindings(raw, root), _imports(raw, root)
        text = lambda node: raw[node.start_byte:node.end_byte].decode()
        calls = {(n.start_byte, n.end_byte): n for n in _nodes(root) if n.type == 'call_expression'}
        foreign = set()
        for row in root_rows:
            for span in row['receipt']['operation_ranges']:
                node = calls.get(tuple(span))
                function = None if node is None else node.child_by_field_name('function')
                function, members = _reference(raw, function)
                declaration = None
                if (function is not None and function.type == 'identifier'
                        and text(function) in imports and not bindings.bound(text(function), function)):
                    module, prefix = imports[text(function)]
                    path = index.module(program['path'], module)
                    declaration = index.declaration(path, prefix + members)
                target, profile = row['api'], row['profile']
                allowed = expected[target.rsplit('.', 1)[-1]]
                status = 'unknown' if declaration is None else 'match' if declaration in allowed else 'foreign'
                receipts.append({'program': program['id'], 'api': target, 'profile': profile,
                    'range': span, 'status': status, 'declaration': declaration, 'expected': sorted(allowed)})
                if status == 'foreign':
                    foreign.add((target, profile, tuple(span)))
        if not foreign:
            continue
        adapted = deepcopy(operations)
        answer['programs'][program_id] = adapted
        for rows in adapted.values():
            for row in rows:
                direct = row['api'] in row['targets'] and 'return_provenance' not in row['receipt']
                spans = row['receipt']['operation_ranges']
                if direct and spans and all((row['api'], row['profile'], tuple(s)) in foreign for s in spans):
                    row['targets'] = tuple(t for t in row['targets'] if t != row['api'])
                    removed_roots.append({'program': program['id'], 'api': row['api'], 'profile': row['profile']})
                retained = {}
                for target, links in row['target_bindings'].items():
                    kept = []
                    for link in links:
                        if link['basis'] not in {'target_input_recipe', 'local_return_provenance', 'typed_result_path'}:
                            kept.append(link)
                            continue
                        rest = tuple(s for s in link['target_ranges']
                                     if (target, link['target_profile'], tuple(s)) not in foreign)
                        if len(rest) != len(link['target_ranges']):
                            removed_bindings.append({'program': program['id'], 'api': row['api'],
                                                    'target': target, 'removed': len(link['target_ranges'])-len(rest)})
                        if rest:
                            kept.append({**link, 'target_ranges': rest})
                    if kept:
                        retained[target] = kept
                    elif not direct or target != row['api']:
                        row['targets'] = tuple(t for t in row['targets'] if t != target)
                row['target_bindings'] = retained
                row['receipt']['target_port_bindings'] = [link for links in retained.values() for link in links]
    return {'projection': answer, 'receipts': {'occurrences': receipts,
        'removed_roots': removed_roots, 'removed_bindings': removed_bindings,
        'issues': [*issues, *index.issues], 'expected_declarations': {k: sorted(v) for k,v in expected.items()}}}
