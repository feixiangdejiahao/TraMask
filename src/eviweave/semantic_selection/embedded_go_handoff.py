"""Bind recorded package entries and literal virtual Go source to file observations."""

import fnmatch
import json
import posixpath
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from eviweave.artifacts import read_json
from eviweave.blobs import BlobStore
from eviweave.go_fixture_bindings import _children, _inside, _nodes, _unwrap
from eviweave.material_behavior import original_coordinates
from eviweave.regions import _decode_literal
from eviweave.source_declaration_links import _File


def _field(node, name):
    return node.child_by_field_name(name)


def _calls(node):
    return (n for n in _nodes(node) if n.type == 'call_expression')


def _arguments(call):
    return _children(_field(call, 'arguments'))


def _select(node):
    return (_field(node, 'operand'), _field(node, 'field')) if node.type == 'selector_expression' else None


def _member(call):
    return _select(_field(call, 'function'))


def _literal(go, node):
    if node.type not in {'raw_string_literal', 'interpreted_string_literal'}:
        return None
    decoded, mapping, content, error = _decode_literal(go.raw, node, '.go')
    return (decoded, mapping, content) if error is None else None


def _imported(go, node, path):
    if node.type not in {'identifier', 'package_identifier'} or not go.unbound_function_name(node):
        return False
    name = go.text(node)
    imports = [*go.imports.get(name, ()), *(p for p in go.unnamed_imports if p.rsplit('/', 1)[-1] == name)]
    return imports == [path]


def _named_member(go, node, path, name):
    member = _select(node) if node.type == 'selector_expression' else (
        (_field(node, 'package'), _field(node, 'name')) if node.type == 'qualified_type' else None)
    return member is not None and _imported(go, member[0], path) and go.text(member[1]) == name


def _directive(go):
    previous = None
    for node in go.root.named_children if go.bindings is not None else ():
        if previous is not None and previous.type == 'comment' and node.type == 'var_declaration':
            match = re.fullmatch(r'//go:embed[ \t]+([^\s]+)', go.text(previous))
            specs = [s for s in _children(node) if s.type == 'var_spec']
            if match and len(specs) == 1 and go.raw[previous.end_byte:node.start_byte].count(b'\n') == 1:
                kind = _field(specs[0], 'type')
                names = specs[0].children_by_field_name('name')
                if kind is not None and len(names) == 1 and _named_member(go, kind, 'embed', 'FS'):
                    yield go.key(names[0], declaration=True), match[1], previous
        previous = node


def _reads(go, owner):
    for call in _calls(go.root):
        member = _member(call)
        args = _arguments(call)
        if (member is not None and member[0].type == 'identifier' and go.key(member[0]) == owner
                and go.text(member[1]) == 'ReadFile' and len(args) == 1):
            yield call, args[0]
        elif (_named_member(go, _field(call, 'function'), 'io/fs', 'ReadFile') and len(args) == 2
              and args[0].type == 'identifier' and go.key(args[0]) == owner):
            yield call, args[1]


def _depends(go, expression, origin):
    return any(n.type == 'identifier' and (definition := go.definition(n)) is not None
               and definition[0] == origin and definition[1] == 0 for n in _nodes(expression))


def _visible_runs(path):
    """Join the main compiler's embed config and file reads to the linked runner."""
    from .go_compiler_views import output_path

    for directory in sorted(path.iterdir()):
        result_file = directory / 'result.json'
        if not result_file.is_file():
            continue
        result = read_json(result_file)
        if not re.search(r'\bgo\s+run\b', result['command']):
            continue
        trace = directory / result['trace']
        store = BlobStore(trace / 'blobs')
        with (trace / 'events.jsonl').open() as stream:
            events = [json.loads(line) for line in stream]
        parent = {e['child']: e['execution'] for e in events if e['kind'] == 'fork'}
        exits = {(e['execution'], e['pid']): e['returncode'] for e in events if e['kind'] == 'exit'}
        children, reads, writes, stdout = (defaultdict(list) for _ in range(4))
        for e in events:
            if e['kind'] == 'exec' and exits.get((e['id'], e['pid'])) == 0:
                children[parent.get(e['pid'])].append(e)
            elif e['kind'] == 'read' and e['binding'] == 'matches_read_bytes':
                reads[e['execution']].append(e)
            elif e['kind'] == 'write':
                writes[e['version']['path']].append(e)
            elif e['kind'] == 'stream_write' and e['descriptor'] == 1:
                stdout[e['execution']].append(e)
        for run in events:
            if run['kind'] != 'exec' or run['argv'][1:3] != ['run', '.'] or Path(run['argv'][0]).name != 'go':
                continue
            steps = children[run['id']]
            for cc in steps:
                argv = cc['argv']
                if Path(argv[0]).name != 'compile' or '-embedcfg' not in argv or '-o' not in argv:
                    continue
                inputs = {e['version']['path']: e for e in reads[cc['id']]}
                config_path = posixpath.normpath(posixpath.join(cc['cwd'], argv[argv.index('-embedcfg') + 1]))
                config_read = inputs.get(config_path)
                if config_read is None:
                    continue
                compiled = [inputs[p] for arg in argv if arg.endswith('.go')
                            and (p := posixpath.normpath(posixpath.join(cc['cwd'], arg))) in inputs]
                archive = output_path(cc)
                for link in steps:
                    if Path(link['argv'][0]).name != 'link' or '-o' not in link['argv'] or archive not in link['argv']:
                        continue
                    archive_read = next((e for e in reads[link['id']] if e['version']['path'] == archive), None)
                    if archive_read is None:
                        continue
                    produced = [w for w in writes[archive] if cc['id'] < w['id'] < archive_read['id']]
                    if (not produced or produced[0]['execution'] != cc['id']
                            or any(w['execution'] not in {cc['id'], run['id']} for w in produced)
                            or produced[-1]['version']['sha256'] != archive_read['version']['sha256']):
                        continue
                    for runner in steps:
                        if (not stdout[runner['id']] or runner['executable'] is None
                                or runner['executable']['path'] != output_path(link) or runner['id'] <= link['id']):
                            continue
                        binary = runner['executable']
                        # Linkers can emit through mmap. The driver reads that linked image before exec.
                        images = [e for e in [*writes[binary['path']], *reads[run['id']]]
                                  if link['id'] < e['id'] < runner['id'] and e['version']['path'] == binary['path']
                                  and e['execution'] in {link['id'], run['id']}
                                  and e['version']['sha256'] == binary['sha256']]
                        if not images:
                            continue
                        config = json.loads(store.read(config_read['version']['sha256']))
                        evidence = {'compiler': cc['id'], 'embed_config_read': config_read['id'],
                                    'linker': link['id'], 'archive_read': archive_read['id'],
                                    'linked_image_event': images[0]['id'], 'runner': runner['id']}
                        yield directory.name, compiled, config, inputs, stdout[runner['id']], store, evidence


def _local_value(go, node):
    node = _unwrap(node)
    while node.type == 'identifier':
        definition = go.definition(node)
        if definition is None or definition[1] != 0:
            break
        node = _unwrap(definition[0])
    return node


def _writer(go, node):
    receiver = _local_value(go, node)
    if _named_member(go, receiver, 'os', 'Stdout'):
        return 'stdout'
    if _named_member(go, receiver, 'os', 'Stderr') or _named_member(go, receiver, 'io', 'Discard'):
        return 'other'
    return 'unknown'


def _escapes_output(go):
    """A stream or printing function passed to unmodeled code can write the same bytes."""
    for node in _nodes(go.root):
        if node.type not in {'selector_expression', 'identifier'}:
            continue
        bound = _local_value(go, node)
        member = _select(bound)
        if member is None:
            continue
        stream = _named_member(go, bound, 'os', 'Stdout')
        printing = _imported(go, member[0], 'fmt') and go.text(member[1]) in {
            'Print', 'Println', 'Printf', 'Fprint', 'Fprintln', 'Fprintf'}
        if not (stream or printing):
            continue
        parent = node.parent
        if printing and parent.type == 'call_expression' and _field(parent, 'function') == node:
            continue
        if stream and parent.type == 'selector_expression' and parent.parent.type == 'call_expression':
            if _output_call(go, parent.parent) is not None:
                continue
        if stream and parent.type == 'argument_list' and parent.parent.type == 'call_expression':
            if _arguments(parent.parent)[0] == node and _output_call(go, parent.parent) is not None:
                continue
        # Simple local aliasing is followed at its uses. Other storage or argument passing escapes.
        if parent.type == 'expression_list' and parent.parent.type in {'short_var_declaration', 'assignment_statement'}:
            assignment = parent.parent
            if (parent == _field(assignment, 'right') and len(_children(parent)) == 1
                    and _unwrap(_field(assignment, 'left')).type == 'identifier'):
                continue
        if parent.type == 'expression_list' and parent.parent.type == 'var_spec' and len(_children(parent)) == 1:
            continue
        return True
    return False


def _output_call(go, call):
    """An unknown destination can compete for the runner's stdout event."""
    member = _select(_local_value(go, _field(call, 'function')))
    if member is None:
        return None
    receiver, field = member
    name, args = go.text(field), _arguments(call)
    if name in {'Write', 'WriteString'}:
        if _imported(go, receiver, 'io') and name == 'WriteString' and len(args) == 2:
            destination, values = _writer(go, args[0]), args[1:]
        else:
            destination, values = _writer(go, receiver), args
        if destination == 'stdout' and len(values) == 1:
            return 'Printf', '%s', values
        return ('unknown', None, []) if destination != 'other' else None
    if _imported(go, receiver, 'io') and name in {'Copy', 'CopyN', 'CopyBuffer'} and args:
        return None if _writer(go, args[0]) == 'other' else ('unknown', None, [])
    if not _imported(go, receiver, 'fmt'):
        return None
    if name in {'Fprint', 'Fprintln', 'Fprintf'}:
        if not args:
            return 'unknown', None, []
        destination = _writer(go, args[0])
        if destination == 'other':
            return None
        if destination == 'unknown':
            return 'unknown', None, []
        name, args = 'P' + name[2:], args[1:]
    if name in {'Print', 'Println'}:
        return name, None, args
    if name == 'Printf':
        template = _literal(go, args[0]) if args else None
        return name, template[0].decode() if template is not None else None, args[1:]
    return None


def _file_condition(go, node, read, filename):
    """Truth values supported by the source and the observed embedded file."""
    node = _unwrap(node)
    if node.type in {'true', 'false'}:
        return node.type == 'true'
    if node.type == 'unary_expression' and go.text(_field(node, 'operator')) == '!':
        value = _file_condition(go, _field(node, 'operand'), read, filename)
        return None if value is None else not value
    if node.type != 'call_expression' or not (member := _member(node)) or _arguments(node):
        return None
    variable, method = member
    if variable.type != 'identifier' or go.text(method) != 'IsDir' or filename.type != 'identifier':
        return None
    owner = node.parent
    while owner is not None and owner.type != 'func_literal':
        owner = owner.parent
    if owner is None or owner.parent.type != 'argument_list':
        return None
    visit = owner.parent.parent
    if (visit.type != 'call_expression' or not _named_member(go, _field(visit, 'function'), 'io/fs', 'WalkDir')
            or len(args := _arguments(visit)) != 3 or args[2] != owner):
        return None
    formal = _parameter_keys(go, owner, 'parameters')
    if len(formal) != 3 or formal[:2] != [go.key(filename), go.key(variable)]:
        return None
    read_args = _arguments(read)
    fs_object = read_args[0] if len(read_args) == 2 else _member(read)[0]
    if args[0].type == fs_object.type == 'identifier' and go.key(args[0]) == go.key(fs_object):
        # The compiler and its embed config identify the actual regular file for this path.
        return False
    return None


def _on_observed_path(go, printer, read, filename):
    """Resolve the lexical path from main/init to a proposed print statement."""
    def falls_through(statement):
        if statement.type in {'return_statement', 'goto_statement', 'break_statement', 'continue_statement'}:
            return False
        if statement.type == 'if_statement':
            value = _file_condition(go, _field(statement, 'condition'), read, filename)
            if value is None or _field(statement, 'initializer') is not None:
                return False
            arm = _field(statement, 'consequence' if value else 'alternative')
            return arm is None or falls_through(arm)
        if statement.type in {'block', 'statement_list'}:
            return all(falls_through(item) for item in _children(statement))
        if statement.type not in {'const_declaration', 'var_declaration', 'short_var_declaration', 'assignment_statement'}:
            return False
        for call in _calls(statement):
            if call == read:
                continue
            function = _field(call, 'function')
            if not (function.type == 'identifier' and go.text(function) in {'string', 'len', 'cap'}
                    and go.unbound_function_name(function) and go.text(function) not in go.functions):
                return False
        return True

    child, parent = printer, printer.parent
    while parent is not None:
        if parent.type == 'if_statement':
            condition = _file_condition(go, _field(parent, 'condition'), read, filename)
            if (condition is None or _field(parent, 'initializer') is not None
                    or condition != (child == _field(parent, 'consequence'))):
                return False
        if parent.type in {'for_statement', 'expression_switch_statement', 'type_switch_statement', 'select_statement'}:
            return False  # No branch/iteration trace in the historical stream.
        if parent.type == 'statement_list' and not all(falls_through(s) for s in _children(parent)
                                                      if s.end_byte <= child.start_byte):
            return False
        if parent.type == 'func_literal':
            owner = parent.parent
            if owner.type == 'argument_list':
                caller = owner.parent
                if (caller.type != 'call_expression' or not _named_member(go, _field(caller, 'function'), 'io/fs', 'WalkDir')
                        or _arguments(caller)[-1] != parent):
                    return False
            elif owner.type != 'call_expression' or _field(owner, 'function') != parent:
                return False
        if parent.type in {'function_declaration', 'method_declaration'}:
            return parent.type == 'function_declaration' and go.text(_field(parent, 'name')) in {'main', 'init'}
        child, parent = parent, parent.parent
    return False


def _print_operand(go, node, read, filename, *, origin_kind='bytes'):
    """Preserve read result zero, byte/string conversions and local aliases."""
    node = _unwrap(node)
    if node == read:
        return origin_kind, None
    if node.type == 'identifier':
        if filename is not None and filename.type == 'identifier' and go.key(node) == go.key(filename):
            if len(go.definitions[go.key(filename)]) <= 1:
                return 'path', None
            return None
        definition = go.definition(node)
        if definition is not None and definition[1] == 0:
            return _print_operand(go, definition[0], read, filename, origin_kind=origin_kind)
    if node.type == 'call_expression':
        function, args = _field(node, 'function'), _arguments(node)
        if (function.type == 'identifier' and go.text(function) == 'string' and go.unbound_function_name(function)
                and 'string' not in go.functions and len(args) == 1
                and _print_operand(go, args[0], read, filename, origin_kind=origin_kind) == ('bytes', None)):
            return 'text', None
    literal = _literal(go, node)
    if literal is not None:
        return 'literal', literal[0].decode()
    return None


def _render_file_values(method, template, operands, fixtures):
    """A printed row must change when only its file-content operands change."""
    from .go_fmt_output import render_outputs

    requests = []
    for name, contents in fixtures:
        for payload in (contents, '\0' + contents):
            values = {'path': name, 'bytes': payload.encode(), 'text': payload}
            requests.append((method, template, [v if role == 'literal' else values[role] for role, v in operands]))
    rows = iter(render_outputs(requests))
    return [row if row != perturbed and b'%!' not in row else None for row, perturbed in zip(rows, rows, strict=True)]


def _file_observations(go, printer, output_call, config, inputs, outputs, store):
    method, template, args = output_call
    if method == 'Printf' and template is None:
        return
    matches = defaultdict(list)
    for binding, pattern, directive in _directive(go):
        if '/' in pattern or not re.fullmatch(r'[\w.?*-]+', pattern) or not any(c in pattern for c in '*?'):
            continue
        for read, filename in _reads(go, binding):
            if read.end_byte > printer.start_byte or not _on_observed_path(go, printer, read, filename):
                continue
            operands = [_print_operand(go, a, read, filename) for a in args]
            if None in operands or not any(role in {'bytes', 'text'} for role, _ in operands):
                continue
            known_path = _literal(go, filename)
            if filename.type == 'identifier' and (definition := go.definition(filename)) is not None:
                known_path = _literal(go, definition[0])
            origins, fixtures = [], []
            for name in config['Patterns'].get(pattern, ()):
                if known_path is not None and name.encode() != known_path[0]:
                    continue
                origin = inputs.get(config['Files'][name])
                if origin is None:
                    continue
                raw = store.read(origin['version']['sha256'])
                try:
                    contents = raw.decode()
                except UnicodeDecodeError:
                    continue  # Material source excerpts contain UTF-8 text.
                fixtures.append((name, contents))
                origins.append((directive, pattern, read, origin, contents))
            rows = _render_file_values(method, template, operands, fixtures)
            for row, source in zip(rows, origins, strict=True):
                if row is not None:
                    matches[row].append(source)
    for output in outputs:
        data = store.read(output['data'])
        if len(matches[data]) == 1:
            yield *matches[data][0], output, data


def recover_native(manifest_path, manifest):
    versions = {(v['path'], v['sha256']): f'{manifest_path.resolve()}#/source_versions/{i}'
                for i, v in enumerate(manifest['source_versions'])}
    sources, programs, receipts = {}, [], {}
    for action, compiled, config, inputs, outputs, store, trace in _visible_runs(Path(manifest['replay']) / 'runtime/calls'):
        printers = []
        for entry in compiled:
            v = entry['version']
            ident = versions[v['path'], v['sha256']]
            text = store.read(v['sha256']).decode()
            go = _File(ident, {'path': v['path'], 'text': text, 'sha256': v['sha256']})
            if go.package is not None and go.package[1] == 'main':
                if _escapes_output(go):
                    printers = []
                    break
                printers.extend((go, entry, p, c) for p in _calls(go.root) if (c := _output_call(go, p)) is not None)
        # A stdout event identifies a process. Multiple possible print sites lack a site-level witness.
        if len(printers) != 1:
            continue
        go, entry, printer, call = printers[0]
        ident, raw = go.sid, go.raw
        key = sha256((ident + '\0' + f'0:{len(raw)}').encode()).hexdigest()
        for directive, pattern, read, origin, contents, output, data in _file_observations(
                go, printer, call, config, inputs, outputs, store):
            fixture = origin['version']
            fixture_source = versions[fixture['path'], fixture['sha256']]
            sources[fixture_source] = {**fixture, 'text': contents}
            if key not in receipts:
                v, text = entry['version'], raw.decode()
                sources[ident] = {'path': v['path'], 'text': text, 'sha256': v['sha256']}
                programs.append({'id': key, 'source': ident, 'name': '<program>', 'path': v['path'],
                                 'text': text, 'sha256': v['sha256'], 'ranges': [[0, len(raw)]],
                                 'body_range': [0, len(raw)], 'kind': 'direct_script', 'parts': [],
                                 'carrier_ids': [], 'support_sources': [ident], 'execution_actions': [action],
                                 'execution_refs': [f'{action}:{trace["runner"]}'],
                                 'basis': 'recorded_go_package_run_with_lexical_file_observation'})
            receipts.setdefault(key, []).append({'source': ident, 'directive': go.receipt(directive),
                'read': go.receipt(read), 'print': go.receipt(printer), 'pattern': pattern,
                'file': fixture, 'file_source': {'source': fixture_source, 'range': [0, fixture['bytes']]},
                'build_events': {kind: f'{action}:{event}' for kind, event in trace.items()},
                'source_read_event': f'{action}:{entry["id"]}', 'file_read_event': f'{action}:{origin["id"]}',
                'output_event': f'{action}:{output["id"]}', 'output': data.decode()})
    return sources, programs, receipts


def _values(go, body):
    if body is None or body.type != 'literal_value':
        return {}
    return {go.text(_unwrap(k[0])): _unwrap(k[1]) for item in _children(body) if item.type == 'keyed_element'
            and len(k := _children(item)) == 2}


def _map_entries(go, literal):
    if literal.type != 'composite_literal' or not _named_member(go, _field(literal, 'type'), 'testing/fstest', 'MapFS'):
        return {}
    entries = {}
    for item in _children(_field(literal, 'body')):
        if item.type != 'keyed_element' or len(parts := _children(item)) != 2:
            return {}
        key, entry = map(_unwrap, parts)
        spelling = _literal(go, key)
        if entry.type == 'unary_expression':
            entry = _children(entry)[0]
        if entry.type != 'composite_literal' or not _named_member(go, _field(entry, 'type'), 'testing/fstest', 'MapFile'):
            return {}
        data = _values(go, _field(entry, 'body')).get('Data')
        if spelling is None or data is None or data.type != 'type_conversion_expression' or go.text(_field(data, 'type')) != '[]byte':
            return {}
        content = _field(data, 'operand')
        value = _literal(go, content)
        name = spelling[0].decode()
        if value is None or name in entries:
            return {}
        entries[name] = (key, content, value)
    return entries


def _parameter_keys(go, function, name):
    params = _field(function, name)
    return [go.key(n, declaration=True) for p in _children(params) for n in p.children_by_field_name('name')]


def _chain(go, node):
    member = _select(node)
    if member is None:
        return (go.key(node), ()) if node.type == 'identifier' else None
    head = _chain(go, member[0])
    return (head[0], (*head[1], go.text(member[1]))) if head is not None else None


def _promoted_fields(go, owner, name):
    structures = {d['name']: _field(d['spec'], 'type') for d in go.declarations if d['kind'] == 'type'}
    structure = structures.get(owner)
    if structure is None or structure.type != 'struct_type':
        return []
    direct = [f for f in _nodes(structure) if f.type == 'field_declaration']
    if any(name in {go.text(n) for n in f.children_by_field_name('name')} for f in direct):
        return []
    routes = []
    for field in direct:
        embedded = _field(field, 'type')
        if field.children_by_field_name('name') or embedded.type != 'type_identifier':
            continue
        qualifier = go.text(embedded)
        child = structures.get(qualifier)
        if child is not None and child.type == 'struct_type' and any(
            name in {go.text(n) for n in item.children_by_field_name('name')}
            for item in _nodes(child) if item.type == 'field_declaration'
        ):
            routes.append(((qualifier, name), go.receipt(field)))
    return routes


def _input_and_output_fields(constructor, loader):
    make, use = constructor['file'], loader['file']
    fields, default_output = defaultdict(list), set()
    keys = _parameter_keys(make, constructor['node'], 'parameters')
    if len(keys) != 1:
        return []
    returned = {_chain(make, value) for statement in _nodes(constructor['node']) if statement.type == 'return_statement'
                and len(values := _children(statement)) == 1 and (unary := _unwrap(values[0])).type == 'unary_expression'
                and make.text(_field(unary, 'operator')) == '&' and (value := _field(unary, 'operand')).type == 'identifier'}
    if len(returned) != 1:
        return []
    (constructed, _), = returned
    for assignment in _nodes(constructor['node']):
        if assignment.type != 'assignment_statement':
            continue
        left, right = _unwrap(_field(assignment, 'left')), _unwrap(_field(assignment, 'right'))
        destination, source = _chain(make, left), _chain(make, right)
        if destination is None or destination[0] != constructed or not destination[1]:
            continue
        if _named_member(make, right, 'os', 'Stdout'):
            default_output.add(destination[1])
        elif source is not None and source[0] == keys[0] and len(source[1]) == 1:
            fields[destination[1]].append((source[1][0], assignment))
    stdout = [entry for slot in default_output for entry in fields[slot]]
    receivers = _parameter_keys(use, loader['node'], 'receiver')
    arguments = _parameter_keys(use, loader['node'], 'parameters')
    if len(receivers) != 1 or len(arguments) != 1:
        return []
    routes = []
    for read in _calls(loader['node']):
        if not _named_member(use, _field(read, 'function'), 'io/fs', 'ReadFile'):
            continue
        args = _arguments(read)
        if len(args) != 2 or args[1].type != 'identifier' or use.key(args[1]) != arguments[0]:
            continue
        receiver = _chain(use, args[0])
        if receiver is None or receiver[0] != receivers[0] or not receiver[1]:
            continue
        stored = receiver[1]
        promoted = []
        if len(stored) == 1 and stored not in fields:
            candidates = _promoted_fields(use, loader['owner'], stored[0])
            if len(candidates) != 1:
                continue
            (stored, declaration), = candidates
            promoted.append(declaration)
        if len(fields[stored]) != 1:
            continue
        for call in _calls(loader['node']):
            member = _member(call)
            if (call.start_byte <= read.end_byte or member is None or member[0].type != 'identifier'
                    or use.key(member[0]) != receivers[0] or not any(_depends(use, a, read) for a in _arguments(call))):
                continue
            field, assignment = fields[stored][0]
            routes.append((field, stdout, [make.receipt(assignment), *promoted, use.receipt(read), use.receipt(call)]))
    return routes


def _guest(go, filename, entries):
    if filename not in entries or not filename.endswith('.go'):
        return None
    key, literal, (raw, mapping, content) = entries[filename]
    text = raw.decode()
    digest = sha256(raw).hexdigest()
    nested = _File(f'{go.sid}#literal:{literal.start_byte}', {'path': filename, 'text': text, 'sha256': digest})
    if nested.package is None:
        return None
    return nested, {'virtual_path': filename, 'key': go.receipt(key), 'literal': go.receipt(literal),
                    'content_range': content, 'literal_mapping': mapping, 'sha256': digest}


def _string_conversion(go, call):
    fn = _field(call, 'function')
    return (fn.type == 'identifier' and go.text(fn) == 'string' and go.unbound_function_name(fn)
            and 'string' not in go.functions and len(_arguments(call)) == 1)


def _local_assignment(statement):
    if statement.type not in {'short_var_declaration', 'assignment_statement'}:
        return False
    return all(n.type == 'identifier' for n in _children(_field(statement, 'left')))


def _guest_return(go, fn, read):
    """Follow assignments and error guards for a source-backed existing MapFS file."""
    body = _field(fn, 'body')
    statements = next((n for n in _children(body) if n.type == 'statement_list'), None)
    executed_read = False
    for statement in _children(statements) if statements is not None else ():
        if _local_assignment(statement):
            calls = list(_calls(statement))
            if any(call != read and not _string_conversion(go, call) for call in calls):
                return None
            executed_read |= read in calls
        elif statement.type == 'if_statement' and _field(statement, 'initializer') is None:
            cond = _unwrap(_field(statement, 'condition'))
            if cond.type != 'binary_expression' or not executed_read:
                return None
            left, right = _field(cond, 'left'), _field(cond, 'right')
            if right.type == 'identifier' and left.type == 'nil':
                left, right = right, left
            if (left.type != 'identifier' or right.type != 'nil' or go.definition(left) != (read, 1)
                    or go.text(_field(cond, 'operator')) not in {'==', '!='}):
                return None
            arm = _field(statement, 'consequence' if go.text(_field(cond, 'operator')) == '==' else 'alternative')
            if arm is not None:
                children = _children(arm)
                if len(children) != 1 or children[0].type != 'statement_list':
                    return None
                branch = _children(children[0])
                if len(branch) != 1 or branch[0].type != 'return_statement':
                    return None
                return branch[0]
            # Only a skipped return is harmless to later lexical definitions.
            ignored = _children(_field(statement, 'consequence'))
            if (len(ignored) != 1 or ignored[0].type != 'statement_list'
                    or any(s.type != 'return_statement' for s in _children(ignored[0]))):
                return None
        elif statement.type == 'return_statement' and executed_read:
            return statement
        else:
            return None
    return None


def _guest_print_sites(go, reader_call):
    """Enumerate stdout in a straight-line main, including the reader's consumer."""
    main = [d for d in go.declarations if d['name'] == 'main' and not d['owner'] and d['kind'] == 'callable']
    if len(main) != 1 or _escapes_output(go):
        return []
    body = _field(main[0]['node'], 'body')
    if not _inside(reader_call, body):
        return []
    sites = []
    statements = next((n for n in _children(body) if n.type == 'statement_list'), None)
    for statement in _children(statements) if statements is not None else ():
        outer = None
        if statement.type == 'expression_statement':
            outer = _unwrap(_children(statement)[0])
            if outer.type != 'call_expression' or (output := _output_call(go, outer)) is None or output[0] == 'unknown':
                return []
            sites.append((outer, output))
        elif not _local_assignment(statement):
            return []
        if any(call != outer and call != reader_call and not _string_conversion(go, call) for call in _calls(statement)):
            return []
    return sites


def _guest_initializes_quietly(go):
    return (not any(d['name'] == 'init' and d['kind'] == 'callable' for d in go.declarations)
            and not any(any(_calls(n)) for n in _children(go.root) if n.type == 'var_declaration'))


def _nested_readers(go, directory, entries):
    files = [_guest(go, name, entries) for name in entries if posixpath.dirname(name) == directory
             and name.endswith('.go') and not name.endswith('_test.go')]
    if (not files or any(item is None or not _guest_initializes_quietly(item[0]) for item in files)
            or len({child.package[1] for child, _ in files}) != 1):
        return
    declarations = defaultdict(list)
    for child, source in files:
        for declaration in child.declarations:
            if declaration['kind'] == 'callable' and not declaration['owner']:
                declarations[declaration['name']].append(declaration)
    for nested, child_source in files:
        for owner, pattern, directive in _directive(nested):
            for read, file_name in _reads(nested, owner):
                for name, candidates in declarations.items():
                    if len(candidates) != 1:
                        continue
                    declaration = candidates[0]
                    fn = declaration['node']
                    if declaration['file'] is not nested or not _inside(read, fn):
                        continue
                    formal = _parameter_keys(nested, fn, 'parameters')
                    if file_name.type != 'identifier' or len(formal) != 1 or nested.key(file_name) != formal[0]:
                        continue
                    statement = _guest_return(nested, fn, read)
                    if statement is None or len(values := _children(statement)) != 1:
                        continue
                    result = _print_operand(nested, _unwrap(values[0]), read, file_name)
                    if result is not None and result[0] in {'text', 'bytes'}:
                        yield nested, child_source, name, pattern, directive, read, statement, result[0]


def _observed_guest(go, filename, entries):
    item = _guest(go, filename, entries)
    if item is None:
        return
    entry, source = item
    if entry.package[1] != 'main' or not _guest_initializes_quietly(entry):
        return
    for spec in (n for n in _nodes(entry.root) if n.type == 'import_spec'):
        imported = _literal(entry, _field(spec, 'path'))
        if imported is None or not imported[0].startswith(b'./'):
            continue
        directory = posixpath.normpath(posixpath.join(posixpath.dirname(filename), imported[0].decode()))
        if directory == '.':
            continue
        for nested, child_source, name, pattern, directive, read, returned, kind in _nested_readers(go, directory, entries):
            alias = _field(spec, 'name')
            namespace = entry.text(alias) if alias is not None else nested.package[1]
            for call in _calls(entry.root):
                member, args = _member(call), _arguments(call)
                if (member is None or len(args) != 1 or member[0].type != 'identifier'
                        or entry.text(member[0]) != namespace or not entry.unbound_function_name(member[0])
                        or entry.text(member[1]) != name):
                    continue
                literal = _literal(entry, args[0])
                if literal is None:
                    continue
                relative = literal[0].decode()
                path = posixpath.normpath(posixpath.join(directory, relative))
                if (path not in entries or not path.startswith(directory + '/')
                        or not all(part not in {'', '.', '..'} for part in relative.split('/'))
                        or not (relative == pattern or relative.startswith(pattern + '/') and not any(
                            part.startswith(('.', '_')) for part in relative[len(pattern) + 1:].split('/')))):
                    continue
                key, data, (raw, _, _) = entries[path]
                sites = _guest_print_sites(entry, call)
                for index, (printer, output) in enumerate(sites):
                    method, template, printed = output
                    if method == 'Printf' and template is None:
                        continue
                    operands = [_print_operand(entry, arg, call, None, origin_kind=kind) for arg in printed]
                    if None in operands or not any(role in {'text', 'bytes'} for role, _ in operands):
                        continue
                    row, = _render_file_values(method, template, operands, [(relative, raw.decode())])
                    if (row is None or len(row.splitlines(keepends=True)) != 1
                            or index < len(sites) - 1 and not row.endswith(b'\n')):
                        continue
                    # Other sites must each emit at least one line for ordinal alignment.
                    if any(other != printer and not (method == 'Println' or method == 'Printf'
                           and fmt is not None and fmt.endswith('\n')) for other, (method, fmt, _) in sites):
                        continue
                    yield {'entry': source, 'nested': child_source, 'directive': nested.receipt(directive),
                           'read': nested.receipt(read), 'return': nested.receipt(returned),
                           'print': entry.receipt(printer), 'file_key': go.receipt(key),
                           'file_bytes': go.receipt(data), 'virtual_file_path': path, 'contents': raw.decode(),
                           'printed': row.decode(), 'stdout_index': index, 'stdout_sites': len(sites)}


def _host_observations(go, body, loader, options, fields):
    for name, assignment in fields:
        out = options.get(name)
        if out is None or out.type != 'unary_expression' or go.text(_field(out, 'operator')) != '&':
            continue
        receiver = _field(out, 'operand')
        declared = go.types.get(go.key(receiver)) if receiver.type == 'identifier' else None
        if declared is None or not _named_member(go, declared, 'strings', 'Builder'):
            continue
        for test in _nodes(body):
            if test.type != 'binary_expression' or test.start_byte <= loader.end_byte:
                continue
            read, expected = _field(test, 'left'), _field(test, 'right')
            if read.type != 'call_expression' or go.text(_field(test, 'operator')) not in {'==', '!='}:
                continue
            member = _member(read)
            if member is None or member[0].type != 'identifier' or go.key(member[0]) != go.key(receiver) or go.text(member[1]) != 'String':
                continue
            if expected.type == 'identifier':
                definition = go.definition(expected)
                if definition is None:
                    continue
                expected = definition[0]
            assertion = _literal(go, expected)
            if assertion is not None:
                yield {'builder': go.receipt(out), 'assertion': go.receipt(test),
                       'expected': assertion[0].decode(), 'stdout_assignment': assignment}


class MaterialFile(_File):
    def __init__(self, program):
        super().__init__(program['source'], {k: program[k] for k in ('path', 'text', 'sha256')})
        self.ranges = program['ranges']

    def receipt(self, node):
        site = super().receipt(node)
        origin = original_coordinates(self.ranges, site['range'])
        return {**site, 'original': origin}


def virtual_guests(program, index):
    go = MaterialFile(program)
    if go.package is None:
        return []
    for loader in _calls(go.root):
        member = _member(loader)
        args = _arguments(loader)
        if member is None or member[0].type != 'identifier' or len(args) != 1 or (path := _literal(go, args[0])) is None:
            continue
        root = go.definition(member[0])
        if root is None or root[1] != 0 or root[0].type != 'call_expression':
            continue
        constructor = root[0]
        load, create = index.call(go, loader), index.call(go, constructor)
        if load is None or create is None:
            continue
        setup = _arguments(constructor)
        if len(setup) != 1 or setup[0].type != 'composite_literal':
            continue
        options = _values(go, _field(setup[0], 'body'))
        host = next((d['node'] for d in go.declarations if d['kind'] == 'callable' and _inside(loader, d['node'])), None)
        if host is None:
            continue
        for field, mappings, source_route in _input_and_output_fields(create[0], load[0]):
            candidate = options.get(field)
            if candidate is None:
                continue
            if candidate.type == 'identifier':
                if (definition := go.definition(candidate)) is None:
                    continue
                candidate = definition[0]
            entries = _map_entries(go, candidate)
            if not entries:
                continue
            for guest in _observed_guest(go, path[0].decode(), entries):
                for observation in _host_observations(go, host, loader, options, mappings):
                    lines = observation['expected'].splitlines(keepends=True)
                    if len(lines) != guest['stdout_sites'] or lines[guest['stdout_index']] != guest['printed']:
                        continue
                    stdout = create[0]['file'].receipt(observation.pop('stdout_assignment'))
                    yield {'guest': guest, 'observation': observation, 'host_loader': go.receipt(loader),
                           'host_constructor': go.receipt(constructor), 'stored_map': go.receipt(candidate),
                           'loader_sources': source_route, 'stdout_binding': stdout,
                           'files_in_guest_directory': [
                               {'path': name, 'sha256': sha256(raw).hexdigest(), 'key': go.receipt(key),
                                'data': go.receipt(data)} for name, (key, data, (raw, _, _)) in entries.items()
                               if posixpath.dirname(name) == posixpath.dirname(guest['nested']['virtual_path'])
                               and not name.endswith('.go')
                           ]}


def _compatible(native, virtual):
    return [file for file in virtual['files_in_guest_directory']
            if file['sha256'] == native['file']['sha256']
            and fnmatch.fnmatchcase(posixpath.basename(file['path']), native['pattern'])]


def _root(program, operations, native):
    for api, rows in operations.items():
        for row in rows:
            if api not in row['targets'] or 'result' not in {port for port, _ in row['ports']}:
                continue
            for span in row['receipt']['operation_ranges']:
                received = original_coordinates(program['ranges'], span)
                if received['status'] == 'one_original_interval' and received['source_ranges'][0] == native['read']['range']:
                    yield api, row['receipt']
