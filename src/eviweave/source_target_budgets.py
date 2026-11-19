"""Optional source-backed parent budgets for unchanged operation targets.

These groups alter only the selection objective. API, port, cell, source and
candidate identities remain distinct. Shared budgets are not behavior
equivalence, and bound-call footprints are not complete dynamic reachability.
"""
import json
from collections import defaultdict, deque

from .anchors import _parser
from .directed_index import _grammar
from .js_public_identity import ModuleIndex, SUFFIXES, _imports, _reference
from .program_bindings import JavaScriptBindings
from .source_task_entries import (
    _GoTaskIndex, _conditional_exports, _go_direct_calls, _test_conditions,
)


def _freeze(value):
    return tuple(map(_freeze, value)) if isinstance(value, (list, tuple)) else value


def _nodes(node):
    yield node
    for child in node.named_children:
        yield from _nodes(child)


def _terminal(receipt):
    return (receipt['path'], receipt['sha256'], _freeze(receipt.get('package')),
            receipt.get('owner', ''), receipt['name'], tuple(receipt['range']))


def _go_footprints(programs, task_entries, wanted, sources, submitted_sha):
    """Retain all bound first changed terminals, including alternative calls."""
    index = _GoTaskIndex(sources, submitted_sha)
    index.helper_calls, index.material_ranges = {}, defaultdict(list)
    changed_ranges = {(path, tuple(span)) for path, _, span in task_entries['changed_callables']}
    declarations = {d['id']: d for source in index.production for d in source.declarations
                    if d['kind'] == 'callable'}
    changed = {key: d for key, d in declarations.items()
               if (d['file'].path, (d['node'].start_byte, d['node'].end_byte)) in changed_ranges}
    callers, unbound = defaultdict(set), []
    for key, declaration in declarations.items():
        if key in changed:
            continue
        for call in _go_direct_calls(declaration):
            target = index.call(declaration['file'], call)
            if target is None:
                unbound.append(declaration['file'].receipt(call))
            else:
                callers[target[0]['id']].add(key)
    reachable = {key: {key} if key in changed else set() for key in declarations}
    pending = deque(changed)
    while pending:
        target = pending.popleft()
        for caller in sorted(callers[target]):
            added = reachable[target] - reachable[caller]
            if added:
                reachable[caller].update(added)
                pending.append(caller)
    identities = {p['id']: p for p in programs}
    footprints, witnesses, unknown = defaultdict(set), [], []
    for program_id, entries in task_entries['entries'].items():
        entries = [entry for entry in entries if entry['api'] in wanted
                   and identities[program_id]['path'].endswith('.go')]
        if not entries:
            continue
        program = identities[program_id]
        index.material(program)
        for entry in entries:
            for receipt in entry['receipts']:
                first = receipt['source_path'][0]
                source = index.file(first['source'])
                roots = [d for d in source.declarations if d['kind'] == 'callable'
                         and [d['node'].start_byte, d['node'].end_byte] == first['range']]
                root, = roots
                pending, seen, terminals = deque([root]), set(), set()
                local_unknown = []
                while pending:
                    declaration = pending.popleft()
                    key = declaration['id']
                    if key in seen:
                        continue
                    seen.add(key)
                    if key in declarations:
                        terminals.update(reachable[key])
                        continue
                    if not index.in_material(key[0], key[1:3]):
                        local_unknown.append({'reason': 'declaration_outside_actual_material',
                                              'declaration': index.receipt(declaration)})
                        continue
                    for call in _go_direct_calls(declaration):
                        bound = index.call(declaration['file'], call)
                        if bound is None:
                            local_unknown.append({'reason': 'call_not_statically_bound',
                                                  **declaration['file'].receipt(call)})
                        else:
                            pending.append(bound[0])
                found = tuple(sorted(_terminal(index.receipt(changed[key])) for key in terminals))
                footprints[entry['api']].update(found)
                witnesses.append({'target': entry['api'], 'program': program_id,
                    'profile': entry['profile'], 'operation_range': receipt['operation_range'],
                    'root': index.receipt(root), 'first_changed_terminals': found,
                    'recorded_single_terminal': _terminal(receipt['source_path'][-1])})
                if local_unknown:
                    unknown.append({'target': entry['api'], 'program': program_id,
                                    'operation_range': receipt['operation_range'], 'calls': local_unknown})
    return footprints, witnesses, {'local_calls': unknown, 'production_calls': unbound,
                                   'source_binding': index.unresolved}


class _JavaScriptExports:
    def __init__(self, sources, submitted_sha):
        self.sources, self.submitted_sha = sources, submitted_sha
        packages = {entry['path']: entry for entry in sources.values()
                    if entry['path'].endswith('/package.json')
                    and submitted_sha.get(entry['path']) == entry['sha256']}
        self.packages = [(entry, json.loads(entry['text'])) for entry in packages.values()]
        self.indices, self.parsed, self.export_names, self.unknown = {}, {}, {}, []

    def index(self, program, *, conditions=None):
        if conditions is None:
            conditions, _ = _test_conditions(program, self.packages)
        if conditions not in self.indices:
            metadata = [{**entry, 'text': json.dumps({**package, 'exports': _conditional_exports(
                package['exports'], {'import', 'node', *conditions})})}
                for entry, package in self.packages if 'exports' in package]
            self.indices[conditions] = ModuleIndex(self.sources, self.submitted_sha, metadata)
        return self.indices[conditions]

    def parse(self, path, text):
        key = path, text
        if key not in self.parsed:
            raw = text.encode()
            root = _parser(_grammar(path)).parse(raw).root_node
            imports = _imports(raw, root)
            # A default import denotes an actual default export, independent
            # of the local spelling. Existing named/namespace imports stay.
            for node in root.named_children:
                if node.type != 'import_statement':
                    continue
                module = node.child_by_field_name('source')
                for clause in node.named_children:
                    if clause.type == 'import_clause':
                        for child in clause.named_children:
                            if child.type == 'identifier':
                                imports[raw[child.start_byte:child.end_byte].decode()] = (
                                    raw[module.start_byte:module.end_byte].decode()[1:-1], ['default'])
            self.parsed[key] = raw, root, JavaScriptBindings(raw, root), imports
        return self.parsed[key]

    def exported(self, index, path):
        if path not in self.export_names:
            raw, root, _, _ = self.parse(path, index.sources[path]['text'])
            if root.has_error:
                self.export_names[path] = None
                self.unknown.append({'path': path, 'sha256': index.sources[path]['sha256'],
                                     'reason': 'public_export_source_parse_error'})
                return None
            names = set(index.exports(path))
            for node in root.named_children:
                if node.type != 'export_statement':
                    continue
                if any(child.type == 'default' for child in node.children):
                    names.add('default')
                for clause in node.named_children:
                    if clause.type == 'export_clause':
                        for spec in clause.named_children:
                            if spec.type == 'export_specifier':
                                name = spec.child_by_field_name('alias') or spec.child_by_field_name('name')
                                names.add(raw[name.start_byte:name.end_byte].decode())
            self.export_names[path] = names
        return self.export_names[path]

    def reference(self, program, node, *, conditions=None):
        raw, root, bindings, imports = self.parse(program['path'], program['text'])
        if root.has_error:
            return None, 'source_parse_error'
        function = node.child_by_field_name('constructor' if node.type == 'new_expression' else 'function')
        head, members = _reference(raw, function)
        if head is None or head.type != 'identifier':
            return None, 'callable_not_imported_identifier'
        spelling = raw[head.start_byte:head.end_byte].decode()
        if spelling not in imports or bindings.bound(spelling, head):
            return None, 'callable_not_bound_to_import'
        module, prefix = imports[spelling]
        index = self.index(program, conditions=conditions)
        path = index.module(program['path'], module)
        members = tuple(prefix + members)
        if path is None or len(members) != 1:
            return None, 'public_export_module_or_member_unresolved'
        exported = self.exported(index, path)
        if exported is None:
            return None, 'public_export_source_parse_error'
        if members[0] not in exported:
            return None, 'public_export_not_in_named_module'
        return ('public_export', path, index.sources[path]['sha256'], members), None


def _js_inheritance(programs, projection, direct_targets, task_entries, wanted, sources, submitted_sha):
    exports = _JavaScriptExports(sources, submitted_sha)
    identities = {p['id']: p for p in programs}
    owners, witnesses, unknown = defaultdict(set), [], []
    for program, operations in zip(programs, projection['programs'], strict=True):
        if not program['path'].endswith(SUFFIXES):
            continue
        _, root, _, _ = exports.parse(program['path'], program['text'])
        calls = {(node.start_byte, node.end_byte): node for node in _nodes(root)
                 if node.type in {'call_expression', 'new_expression'}}
        for api, rows in operations.items():
            if api not in direct_targets:
                continue
            for row in rows:
                if api not in row['targets']:
                    continue
                for span in row['receipt']['operation_ranges']:
                    node = calls.get(tuple(span))
                    if node is not None:
                        anchor, reason = exports.reference(program, node)
                        if anchor is not None:
                            owners[anchor].add(api)
    submitted = {entry['path']: entry for entry in sources.values()
                 if submitted_sha.get(entry['path']) == entry['sha256']}
    inherited = defaultdict(set)
    seen_stations = set()
    for program_id, entries in task_entries['entries'].items():
        origin = identities[program_id]
        if not origin['path'].endswith(SUFFIXES):
            continue
        for entry in entries:
            if entry['api'] not in wanted:
                continue
            for receipt in entry['receipts']:
                environment = receipt['module_conditions']
                conditions = () if environment is None else tuple(environment['conditions'])
                for station in receipt['source_path']:
                    identity = (entry['api'], station['path'], station['sha256'], tuple(station['range']), conditions)
                    if identity in seen_stations:
                        continue
                    seen_stations.add(identity)
                    source = submitted[station['path']]
                    assert source['sha256'] == station['sha256']
                    material = {**origin, 'path': station['path'], 'text': source['text']}
                    raw, root, _, _ = exports.parse(material['path'], material['text'])
                    node, = [n for n in _nodes(root)
                             if (n.start_byte, n.end_byte) == tuple(station['range'])]
                    function = node.child_by_field_name('value') if node.type == 'variable_declarator' else node
                    body = function.child_by_field_name('body')
                    pending = [] if body is None else [body]
                    while pending:
                        call = pending.pop()
                        if call.type in JavaScriptBindings.FUNCTIONS:
                            continue
                        if call.type in {'call_expression', 'new_expression'}:
                            anchor, reason = exports.reference(material, call, conditions=conditions)
                            if anchor in owners:
                                inherited[entry['api']].update(owners[anchor])
                                witnesses.append({'target': entry['api'], 'direct_targets': sorted(owners[anchor]),
                                    'public_export': anchor, 'source': {'path': station['path'],
                                        'sha256': station['sha256'], 'range': [call.start_byte, call.end_byte]},
                                    'module_conditions': environment,
                                    'basis': 'actual_imported_call_or_constructor_to_existing_public_export'})
                        pending.extend(reversed(call.named_children))
    for target in sorted(wanted):
        if target not in inherited:
            unknown.append({'target': target, 'reason': 'no_bound_existing_public_export_on_source_path'})
        elif len(inherited[target]) != 1:
            unknown.append({'target': target, 'reason': 'multiple_existing_direct_budget_owners',
                            'direct_targets': sorted(inherited[target])})
    return inherited, witnesses, [*unknown, *exports.unknown]


def source_target_budget_groups(programs, projection, direct_projection, task_entries, sources, submitted_sha):
    """Group helper budgets using source identities, without changing targets.

    ``direct_projection`` is projected from this task's ordinary guidance with
    source entries omitted; no baseline, labels or old root list is an input.
    Go helpers share only an identical full bound-first-terminal set. JS
    helpers inherit an unambiguous existing direct public-export budget.
    Unrepresented and ambiguous roots keep individual budgets with receipts.
    """
    targets = {_freeze(t) for operations in projection['programs'] for rows in operations.values()
               for row in rows for t in row['targets']}
    direct = {_freeze(t) for operations in direct_projection['programs'] for rows in operations.values()
              for row in rows for t in row['targets']}
    direct &= targets
    groups = {target: ('target', target) for target in targets}
    entry_apis = {entry['api'] for rows in task_entries['entries'].values() for entry in rows}
    helpers = targets - direct
    wanted = helpers & entry_apis
    go = {entry['api'] for p in programs if p['path'].endswith('.go')
          for entry in task_entries['entries'].get(p['id'], ()) if entry['api'] in wanted}
    js = {entry['api'] for p in programs if p['path'].endswith(SUFFIXES)
          for entry in task_entries['entries'].get(p['id'], ()) if entry['api'] in wanted}
    witnesses, unknown = [], []
    go_unknown = {'local_calls': [], 'production_calls': [], 'source_binding': []}
    if go:
        footprints, receipts, go_unknown = _go_footprints(programs, task_entries, go, sources, submitted_sha)
        witnesses.extend(receipts)
        for target in sorted(go):
            terminals = tuple(sorted(footprints[target]))
            if terminals:
                groups[target] = ('bound_first_changed_terminals', terminals)
            else:
                unknown.append({'target': target, 'reason': 'no_bound_first_changed_terminal'})
    if js:
        inherited, receipts, unresolved = _js_inheritance(
            programs, projection, direct, task_entries, js, sources, submitted_sha)
        witnesses.extend(receipts)
        unknown.extend(unresolved)
        for target, owners in inherited.items():
            if len(owners) == 1:
                owner, = owners
                groups[target] = groups[owner]
    unknown.extend({'target': target, 'reason': 'target_has_no_supported_source_entry'}
                   for target in sorted(helpers - wanted, key=repr))
    members = defaultdict(list)
    for target, group in groups.items():
        members[group].append(target)
    return {'groups': groups, 'members': [{'budget_group': group, 'targets': sorted(values, key=repr)}
                                         for group, values in sorted(members.items(), key=lambda item: repr(item[0]))],
        'direct_targets': sorted(direct, key=repr), 'helper_targets': sorted(helpers, key=repr),
        'witnesses': witnesses, 'unknown': unknown, 'go_unresolved': go_unknown,
        'summary': {'projected_targets': len(targets), 'direct_targets': len(direct),
                    'helper_targets': len(helpers), 'projected_budget_groups': len(members),
                    'grouped_targets': sum(len(values) for values in members.values() if len(values) > 1)},
        'policy': 'unchanged_target_cells_with_exact_source_parent_budgets'}
