"""Bind validation calls to changed bodies through modules and test helpers.

This optional retrieval experiment uses patch postimages, lexical bindings and
declared package exports, Go receivers and original helper source versions. It
does not turn a matching leaf name into an entry, or claim a reachable body ran.
Unsupported fixture/harness and dynamic paths remain unresolved research data.
"""
import json
import posixpath
import re
from collections import ChainMap, defaultdict, deque

from .anchors import _parser, test_path
from .directed_index import _grammar
from .js_public_identity import SUFFIXES, ModuleIndex, _imports, _reference
from .program_bindings import JavaScriptBindings
from .source_declaration_links import _Index
from .source_parameter_relations import _nodes, _patch_sources


def _changed_lines(patch):
    changed = defaultdict(set)
    path, line = None, None
    for text in patch.splitlines():
        if text.startswith('+++ '):
            path, line = text[6:] if text.startswith('+++ b/') else None, None
        elif text.startswith('@@ '):
            line = int(re.search(r'\+(\d+)', text).group(1)) - 1
        elif path is not None and line is not None:
            if text.startswith('+'):
                changed[path].add((line, 'added'))
                line += 1
            elif text.startswith('-'):
                changed[path].add((line, 'deleted_boundary'))
            elif text.startswith(' '):
                line += 1
    return changed


def _conditional_exports(value, conditions):
    unmatched = object()

    def select(target):
        if not isinstance(target, dict):
            return target
        for key, child in target.items():
            if key in conditions or key == 'default':
                result = select(child)
                if result is not unmatched:
                    return result
        return unmatched

    def resolved(target):
        result = select(target)
        return None if result is unmatched else result

    # A nested unmatched condition continues at the enclosing condition map;
    # an explicit null blocks resolution. Subpaths are resolved independently.
    if isinstance(value, dict) and any(key.startswith('.') for key in value):
        return {key: resolved(target) for key, target in value.items()}
    return resolved(value)


def _test_conditions(program, metadata):
    """Read custom Node conditions from the containing Mocha configuration."""
    if program['kind'] not in {'formal_test', 'repository_test', 'registration_unknown'}:
        return (), None
    configurations = []
    for entry, package in metadata:
        directory = posixpath.dirname(entry['path'])
        if program['path'].startswith(directory + '/') and 'mocha' in package:
            configurations.append((len(directory), entry, package['mocha']))
    if not configurations:
        return (), None
    _, entry, config = max(configurations, key=lambda row: row[0])
    options = config.get('node-option', ())
    options = [options] if isinstance(options, str) else options
    conditions = tuple(option.split('=', 1)[1] for option in options
                       if option.startswith('conditions='))
    return conditions, {'path': entry['path'], 'sha256': entry['sha256'],
                        'field': 'mocha.node-option', 'conditions': conditions}


class _CallableFile:
    def __init__(self, path, source):
        self.path, self.source = path, source
        self.raw = source['text'].encode()
        self.root = _parser(_grammar(path)).parse(self.raw).root_node
        self.bindings = JavaScriptBindings(self.raw, self.root)
        self.imports = _imports(self.raw, self.root)
        self.callables, self.by_key = {}, defaultdict(list)
        written = set()
        for node in _nodes(self.root):
            if node.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                target = node.child_by_field_name('left') or node.child_by_field_name('argument')
                written.update(self.bindings.written_keys(target))
            elif node.type == 'for_in_statement':
                written.update(self.bindings.written_keys(node.child_by_field_name('left')))
        for node in _nodes(self.root):
            name, function = node.child_by_field_name('name'), node
            if name is None or name.type != 'identifier':
                continue
            if node.type == 'variable_declarator':
                function = node.child_by_field_name('value')
                if (function is None or function.type not in JavaScriptBindings.FUNCTIONS
                        or not self.text(node.parent).startswith('const ')):
                    continue
                key = self.bindings.key(self.text(name), node, declaration=True)
            elif node.type in {'function_declaration', 'generator_function_declaration'}:
                key = self.bindings.key(self.text(name), node.parent, declaration=True)
            else:
                continue
            if key in written:
                continue
            identity = path, self.text(name), (node.start_byte, node.end_byte)
            self.callables[identity] = (node, function)
            self.by_key[key].append(identity)
        self.written = written

    def text(self, node):
        return self.raw[node.start_byte:node.end_byte].decode()

    def reference(self, function, index):
        head, members = _reference(self.raw, function)
        if head is None or head.type != 'identifier':
            return None
        name = self.text(head)
        key = self.bindings.key(name, head)
        if (key[:-1] == self.bindings.file and name in self.imports
                and key not in self.written and not self.bindings.bound(name, head)):
            module, prefix = self.imports[name]
            return index.declaration(index.module(self.path, module), prefix + members)
        candidates = self.by_key[key] if not members else ()
        return candidates[0] if len(candidates) == 1 else None

    def direct_calls(self, function):
        body = function.child_by_field_name('body')
        pending = [] if body is None else [body]
        while pending:
            node = pending.pop()
            if node.type in JavaScriptBindings.FUNCTIONS:
                continue  # Defining a closure does not establish its invocation.
            if node.type == 'call_expression':
                yield node
            pending.extend(reversed(node.named_children))


def _go_direct_calls(declaration):
    body = declaration['node'].child_by_field_name('body')
    pending = [] if body is None else [body]
    while pending:
        node = pending.pop()
        if node.type == 'func_literal':
            continue
        if node.type == 'call_expression':
            yield node
        pending.extend(reversed(node.named_children))


def _go_arguments(source, call, declaration, trace):
    """Reuse recovered helper bindings; bind remaining local/production calls."""
    if trace and 'arguments' in trace[0]:
        return trace[0]['arguments']
    target, slots = declaration['file'], []
    for parameter in declaration['node'].child_by_field_name('parameters').named_children:
        if parameter.type == 'comment':
            continue
        slots.extend((name, parameter) for name in parameter.children_by_field_name('name'))
    actuals = [node for node in call.child_by_field_name('arguments').named_children
               if node.type != 'comment']
    arguments, position = [], 0
    for name, parameter in slots:
        variadic = parameter.type == 'variadic_parameter_declaration'
        values = actuals[position:] if variadic else actuals[position:position + 1]
        arguments.append({'formal': {**target.receipt(name), 'text': target.text(name)},
            'parameter': {**target.receipt(parameter), 'text': target.text(parameter)},
            'actuals': [{**source.receipt(value), 'text': source.text(value)} for value in values],
            'kind': 'variadic' if variadic else 'positional'})
        position += len(values)
    return arguments


class _GoTaskIndex(_Index):
    """Add only this material's explicitly bound test-helper declarations."""
    def material(self, program):
        self.material_ranges = defaultdict(list)
        for part in [{'source': program['source'], 'ranges': program['ranges']}, *program['parts']]:
            self.material_ranges[part['source']].extend(part['ranges'])
        self.helper_calls = {}
        for edge in program.get('helper_dependencies', ()):
            if 'invocation' not in edge or not edge['declaration']['path'].endswith('.go'):
                continue
            invocation, target = edge['invocation'], edge['declaration']
            source = self.file(target['source'])
            declarations = [d for d in source.declarations if d['kind'] == 'callable'
                            and [d['node'].start_byte, d['node'].end_byte] == target['range']]
            if len(declarations) != 1 or not self.in_material(target['source'], target['range']):
                self.unresolved.append({'reason': 'bound_helper_declaration_not_in_material',
                                        'program': program['id'], 'declaration': target})
                continue
            self.helper_calls[invocation['source'], tuple(invocation['range'])] = declarations[0], {
                'basis': edge['basis'], 'reference': edge['reference'],
                'declaration': self.receipt(declarations[0]), 'arguments': edge['arguments']}

    def in_material(self, sid, span):
        return any(start <= span[0] < span[1] <= end for start, end in self.material_ranges[sid])

    def call(self, source, node, seen=frozenset()):
        key = source.sid, (node.start_byte, node.end_byte)
        if key in self.helper_calls:
            declaration, receipt = self.helper_calls[key]
            return declaration, [receipt]
        resolved = super().call(source, node, seen)
        if resolved is not None:
            return resolved
        if node.type != 'call_expression':
            return None
        function = node.child_by_field_name('function')
        if (source in self.production or function.type != 'identifier'
                or not source.unbound_function_name(function)):
            return None
        # This is a lexical edge within the original helper file, whose
        # declaration must already be supplied by this concrete material.
        local = [d for d in source.declarations if d['kind'] == 'callable' and not d['owner']
                 and d['name'] == source.text(function)
                 and self.in_material(source.sid, (d['node'].start_byte, d['node'].end_byte))]
        if len(local) == 1:
            return local[0], [{'basis': 'same_source_bound_test_helper',
                               'declaration': self.receipt(local[0])}]
        return None


def _reverse_source_routes(callers, routes):
    """Store one successor edge per callable that can reach a known terminal."""
    pending = deque(routes)
    while pending:
        target = pending.popleft()
        for identity, edge in callers[target]:
            if identity not in routes:
                routes[identity] = target, edge
                pending.append(identity)
    return routes


def _source_path(identity, routes, station):
    """Expand receipts only for an actual bound root, following finite links."""
    result = []
    while True:
        target, edge = routes[identity]
        result.append(edge if target is None else station(*edge))
        if target is None:
            return result
        identity = target


def _go_material_routes(index, roots, production_routes):
    """Find one witnessed route per reachable material callable, including cycles."""
    callers, visited, routes = defaultdict(list), set(), {}
    pending = deque(roots)
    while pending:
        declaration = pending.popleft()
        identity = declaration['id']
        if identity in visited:
            continue
        visited.add(identity)
        if identity in production_routes:
            routes[identity] = production_routes[identity]
            continue
        if not index.in_material(identity[0], identity[1:3]):
            continue
        for call in _go_direct_calls(declaration):
            target = index.call(declaration['file'], call)
            if target is not None:
                child, trace = target
                callers[child['id']].append((identity, (declaration, call, child, trace)))
                pending.append(child)
    # A failed branch says nothing about another route through a cycle. Reverse
    # reachability proves both the reachable set and a finite material witness.
    return ChainMap(_reverse_source_routes(callers, routes), production_routes)


def _js_source_routes(roots, changed, submitted, parsed, index):
    """Resolve this conditions-specific submitted graph once per callable."""
    callers, visited, routes = defaultdict(list), set(), {}
    pending = deque(identity for identity in roots if identity is not None)
    while pending:
        identity = pending.popleft()
        if identity in visited:
            continue
        visited.add(identity)
        path = identity[0]
        if identity in changed:
            routes[identity] = None, {'path': path, 'name': identity[1], 'range': identity[2],
                'sha256': submitted[path]['sha256'], 'basis': 'changed_callable_body'}
            continue
        if path not in submitted:
            continue
        file = parsed(path)
        if file.root.has_error or identity not in file.callables:
            continue
        _, function = file.callables[identity]
        for call in file.direct_calls(function):
            target = file.reference(call.child_by_field_name('function'), index)
            if target is not None:
                callers[target].append((identity, (identity, call)))
                pending.append(target)

    return _reverse_source_routes(callers, routes)


def _go_source_entries(programs, analyses, patch, sources, submitted_sha):
    if not any(program['path'].endswith('.go') for program in programs):
        return {'entries': {}, 'changed_callables': [], 'unresolved': []}
    index = _GoTaskIndex(sources, submitted_sha)
    index.helper_calls, index.material_ranges = {}, defaultdict(list)
    postimages, unresolved = _patch_sources(patch, sources)
    changed_lines, changed = _changed_lines(patch), {}
    for relative, text, _ in postimages:
        files = [source for source in index.production
                 if (source.path == relative or source.path.endswith('/' + relative))
                 and source.raw.decode() == text]
        if len(files) != 1:
            unresolved.append({'path': relative, 'reason': 'submitted_patch_source_unresolved'})
            continue
        for declaration in files[0].declarations:
            node = declaration['node']
            if declaration['kind'] == 'callable' and any(
                    (node.start_point.row <= line <= node.end_point.row if basis == 'added'
                     else node.start_point.row < line <= node.end_point.row)
                    for line, basis in changed_lines[relative]):
                changed[declaration['id']] = declaration

    def terminal(declaration):
        return {**index.receipt(declaration), 'basis': 'changed_callable_body'}

    def station(declaration, call, target, trace):
        source = declaration['file']
        return {**index.receipt(declaration), 'basis': 'bound_direct_call',
            'call': source.receipt(call), 'callee': index.receipt(target),
            'import_binding': trace, 'arguments': _go_arguments(source, call, target, trace)}

    # One submitted production graph serves every historical validation/helper
    # version. Reverse traversal finds a shortest witnessed path to the patch.
    callers = defaultdict(list)
    for source in index.production:
        for declaration in source.declarations:
            if declaration['kind'] != 'callable':
                continue
            for call in _go_direct_calls(declaration):
                target = index.call(source, call)
                if target is not None:
                    callers[target[0]['id']].append((declaration['id'],
                        (declaration, call, target[0], target[1])))
    production_routes = _reverse_source_routes(callers, {
        identity: (None, terminal(changed[identity])) for identity in sorted(changed)})

    entries = {}
    for program, analysis in zip(programs, analyses, strict=True):
        if not program['path'].endswith('.go'):
            continue
        index.material(program)
        source = index.file(program['source'])
        if source.root.has_error or source.package is None:
            continue
        calls = {(node.start_byte, node.end_byte): node for node in _nodes(source.root)
                 if node.type == 'call_expression'}
        bindings, offset = [], 0
        originals = []
        for start, end in program['ranges']:
            originals.append((offset, offset + end - start, start))
            offset += end - start + 1
        for occurrence in analysis['occurrences']:
            begin, end = occurrence['range']
            spans = [(start + begin - a, start + end - a) for a, b, start in originals
                     if a <= begin < end <= b]
            if not spans or not program['body_range'][0] <= spans[0][0] < spans[0][1] <= program['body_range'][1]:
                continue
            call = calls.get(spans[0])
            if call is None:
                continue
            target = index.call(source, call)
            if target is None:
                continue
            bindings.append((occurrence, call, target))
        routes = _go_material_routes(index, [target[0] for _, _, target in bindings], production_routes)
        reachable_roots = dict.fromkeys(target[0]['id'] for _, _, target in bindings
                                        if target[0]['id'] in routes)
        paths = {identity: _source_path(identity, routes, station) for identity in reachable_roots}
        matched = defaultdict(list)
        for occurrence, call, target in bindings:
            result = paths.get(target[0]['id'])
            if result is not None:
                matched[occurrence['api'], occurrence['profile']].append({
                    'operation_range': tuple(occurrence['range']), 'source_call': source.receipt(call),
                    'arguments': _go_arguments(source, call, target[0], target[1]),
                    'import_binding': target[1], 'source_path': result,
                    'production_dependency_view': 'submitted',
                    'basis': 'historical_material_helper_to_submitted_changed_callable'})
        own = []
        for (api, profile), receipts in sorted(matched.items()):
            spans = {tuple(o['range']) for o in analysis['occurrences']
                     if o['api'] == api and o['profile'] == profile}
            if spans != {receipt['operation_range'] for receipt in receipts}:
                unresolved.append({'program': program['id'], 'api': api, 'profile': profile,
                    'reason': 'partially_bound_operation_profile', 'matches': receipts})
                continue
            own.append({'api': api, 'profile': profile, 'receipts': receipts})
        if own:
            entries[program['id']] = own
    return {'entries': entries, 'changed_callables': [
                (d['file'].path, (d['owner'] + '.' if d['owner'] else '') + d['name'],
                 (d['node'].start_byte, d['node'].end_byte)) for d in changed.values()],
            'unresolved': [*unresolved, *index.unresolved]}


def source_task_entries(programs, analyses, patch, sources, submitted_sha, *, metadata=()):
    """Return exact-profile task entries and their source-call-path receipts.

    Production sources and package metadata name the submitted state; explicit
    test-helper attachments retain their original historical versions. A callable is
    changed when an added/deleted patch line intersects its actual AST range;
    issue words and declaration-name overlap are not admission inputs. A public
    wrapper may reach that body only through bound, directly invoked functions.
    The old projection remains available by omitting the returned ``entries``.
    """
    input_templates = [program for program in programs if program['kind'] == 'validation_input']
    native = [(program, analysis) for program, analysis in zip(programs, analyses, strict=True)
              if program['kind'] != 'validation_input']
    programs = [program for program, _ in native]
    analyses = [analysis for _, analysis in native]
    submitted = {entry['path']: entry for entry in sources.values()
                 if submitted_sha.get(entry['path']) == entry['sha256']}
    packages = {entry['path']: entry for entry in [*sources.values(), *metadata]
                if entry['path'].endswith('/package.json')
                and submitted_sha.get(entry['path']) == entry['sha256']}
    package_rows = [(entry, json.loads(entry['text'])) for entry in packages.values()]
    changed_lines = _changed_lines(patch)
    postimages, unresolved = _patch_sources(patch, sources, suffixes=SUFFIXES)
    unresolved.extend({'program': program['id'],
        'reason': 'input_source_requires_its_consumer_task_entry'} for program in input_templates)
    changed, files = set(), {}

    def parsed(path):
        if path not in files:
            files[path] = _CallableFile(path, submitted[path])
            if files[path].root.has_error:
                unresolved.append({'path': path, 'reason': 'source_task_entry_parse_error'})
        return files[path]

    for relative, text, _ in postimages:
        if test_path(relative):
            continue
        paths = [path for path, entry in submitted.items()
                 if (path == relative or path.endswith('/' + relative)) and entry['text'] == text]
        if len(paths) != 1:
            unresolved.append({'path': relative, 'reason': 'submitted_patch_source_unresolved'})
            continue
        file = parsed(paths[0])
        if file.root.has_error:
            continue
        for identity, (node, _) in file.callables.items():
            # A removed declaration leaves a boundary immediately before the
            # next declaration. That next, unchanged function does not own it.
            if any((node.start_point.row <= line <= node.end_point.row if basis == 'added'
                    else node.start_point.row < line <= node.end_point.row)
                   for line, basis in changed_lines[relative]):
                changed.add(identity)

    indices, entries = {}, {}

    def station(identity, call):
        return {'path': identity[0], 'name': identity[1], 'range': identity[2],
            'sha256': submitted[identity[0]]['sha256'],
            'call_range': (call.start_byte, call.end_byte), 'basis': 'bound_direct_call'}

    for program, analysis in zip(programs, analyses, strict=True):
        if not program['path'].endswith(SUFFIXES):
            continue
        conditions, condition_receipt = _test_conditions(program, package_rows)
        if conditions not in indices:
            resolved_metadata = [{**entry, 'text': json.dumps({**package, 'exports': _conditional_exports(
                package['exports'], {'import', 'node', *conditions})})}
                for entry, package in package_rows if 'exports' in package]
            indices[conditions] = ModuleIndex(sources, submitted_sha, resolved_metadata)
        index = indices[conditions]
        material = _CallableFile(program['path'], program)
        if material.root.has_error:
            unresolved.append({'program': program['id'], 'reason': 'validation_source_parse_error'})
            continue
        calls = {(node.start_byte, node.end_byte): node for node in _nodes(material.root)
                 if node.type == 'call_expression'}
        bindings = []
        for occurrence in analysis['occurrences']:
            call = calls.get(tuple(occurrence['range']))
            if call is None:
                continue
            function = call.child_by_field_name('function')
            identity = material.reference(function, index)
            head, members = _reference(material.raw, function)
            if (identity is None and head is not None and head.type == 'identifier'
                    and material.text(head) in material.imports
                    and not material.bindings.bound(material.text(head), head)):
                module, prefix = material.imports[material.text(head)]
                unresolved.append({'program': program['id'], 'api': occurrence['api'],
                    'range': tuple(occurrence['range']), 'module': module, 'members': prefix + members,
                    'reason': ('validation_import_module_unresolved'
                        if index.module(program['path'], module) is None else 'validation_import_declaration_unresolved')})
            bindings.append((occurrence, identity))
        routes = _js_source_routes([identity for _, identity in bindings], changed, submitted, parsed, index)
        reachable_roots = dict.fromkeys(identity for _, identity in bindings if identity in routes)
        paths = {identity: _source_path(identity, routes, station) for identity in reachable_roots}
        matched = defaultdict(list)
        for occurrence, identity in bindings:
            result = paths.get(identity)
            if result is not None:
                matched[occurrence['api'], occurrence['profile']].append({
                    'operation_range': tuple(occurrence['range']), 'source_path': result,
                    'module_conditions': condition_receipt})
        program_entries = []
        for (api, profile), receipts in sorted(matched.items()):
            spans = {tuple(o['range']) for o in analysis['occurrences']
                     if o['api'] == api and o['profile'] == profile}
            if spans != {r['operation_range'] for r in receipts}:
                unresolved.append({'program': program['id'], 'api': api, 'profile': profile,
                                   'reason': 'partially_bound_operation_profile', 'matches': receipts})
                continue
            program_entries.append({'api': api, 'profile': profile, 'receipts': receipts})
        if program_entries:
            entries[program['id']] = program_entries
    unresolved.extend(issue for index in indices.values() for issue in index.issues)
    go = _go_source_entries(programs, analyses, patch, sources, submitted_sha)
    return {'entries': {**entries, **go['entries']},
            'changed_callables': sorted([*changed, *go['changed_callables']]),
            'unresolved': [*unresolved, *go['unresolved']],
            'policy': 'submitted_patch_callable_and_bound_source_call_path'}
