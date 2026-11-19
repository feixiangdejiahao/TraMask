"""Recover archived versions connected to actual file consumption.

An argv path is a locator, not evidence that a file was consumed.  A recorded
read or mapping of that exact version supplies the consumption evidence.  A
source reader can supply B material without becoming a validation program.
"""
import hashlib
import posixpath
from collections import defaultdict


def _argument_paths(argv, cwd):
    paths = defaultdict(list)
    for index, argument in enumerate(argv[1:], 1):
        value = argument.partition('=')[2] if argument.startswith('-') and '=' in argument else argument
        if not value or value.startswith('-') or '\0' in value or '\n' in value:
            continue
        path = posixpath.normpath(value if value.startswith('/') else posixpath.join(cwd, value))
        paths[path].append({'argv_index': index, 'argument': argument,
                            'value': value, 'path': path})
    return paths


def observed_source_uses(catalog, source_versions, trajectory, repo_root):
    """Return exact-version argv/read links and repository-built consumers.

    ``source_versions`` maps catalog IDs to their recorded path and SHA256.
    The trajectory is the original replay graph.  Generated executables gain
    a project relation only when their producing process tree actually read a
    repository source; merely invoking an installed viewer does not establish
    validation ownership.  No source language or task name enters this rule.
    """
    by_version = defaultdict(list)
    rows = {row['id']: row for row in catalog}
    for sid, version in source_versions.items():
        assert version['path'] == rows[sid]['path'], 'Catalog source path belongs to its recorded version'
        by_version[version['path'], version['sha256']].append(sid)
    materials, events = trajectory['materials'], trajectory['events']
    content_producers, content_origins, content_transfers = {}, {}, {}
    copy_sources = {target: source for source, target, kind in trajectory['edges'] if kind == 'copies_bytes'}
    move_sources = {(target, events[target]['destination'] + materials[source]['path'][len(events[target]['path']):]): source
                    for source, target, kind in trajectory['edges'] if kind == 'moves_bytes'}

    def content_producer(material_id):
        pending, origin, transfers, tail_transfers = [], None, [], []
        while material_id not in content_producers:
            material = materials[material_id]
            pending.append((material_id, len(transfers)))
            if (material['producer'] is not None
                    and events[material['producer']]['kind'] == 'rename'):
                source_id = move_sources.get((material['producer'], material['path']))
                transfer = {'kind': 'rename', 'event': material['producer'],
                            'source_material': source_id, 'target_material': material_id}
                if source_id is None:
                    producer = None
                    origin = {'reason': 'rename_source_version_not_recorded', **transfer}
                    break
                if materials[source_id]['sha256'] != material['sha256']:
                    producer = None
                    origin = {'reason': 'rename_source_content_mismatch', **transfer}
                    break
                transfers.append(transfer)
                material_id = source_id
                continue
            if (material['producer'] is not None
                    and events[material['producer']]['kind'] == 'file_copy'):
                event = events[material['producer']]
                if (event.get('bytes') == 0 and 'previous' in material
                        and materials[material['previous']]['sha256'] == material['sha256']):
                    material_id = material['previous']
                    continue
                source_id = copy_sources[material['producer']]
                source = materials[source_id]
                transfer = {'kind': 'file_copy', 'event': material['producer'], 'source_material': source_id,
                            'target_material': material_id,
                            'source_size': event.get('source_size'),
                            'source_range': event.get('source_range'), 'target_range': event.get('target_range')}
                if (transfer['source_range'] == [0, transfer['source_size']]
                        and transfer['target_range'] == [0, material['bytes']]
                        and source['sha256'] == material['sha256']):
                    transfers.append(transfer)
                    material_id = source_id
                    continue
                producer = None
                origin = {'reason': ('file_copy_ranges_not_recorded' if transfer['source_range'] is None
                                     else 'partial_or_nonidentity_file_copy'),
                          **transfer, 'previous_target_material': material.get('previous')}
                break
            if (material['producer'] is not None
                    and events[material['producer']]['kind'] in {'file_open', 'file_change'}):
                if 'previous' not in material:
                    # An open can first reveal an existing symlink target.
                    # Without a pre-open version or creation flags, it does
                    # not establish who produced these executable bytes.
                    producer = None
                    origin = {'reason': events[material['producer']]['kind'] + '_without_previous_content_version',
                              'material': material_id, 'event': material['producer']}
                    break
                if materials[material['previous']]['sha256'] == material['sha256']:
                    material_id = material['previous']
                    continue
                producer = material['producer']
                break
            else:
                producer = material['producer']
                break
        else:
            producer = content_producers[material_id]
            origin = content_origins.get(material_id)
            tail_transfers = content_transfers.get(material_id, [])
        for identity, start in pending:
            content_producers[identity] = producer
            if origin is not None:
                content_origins[identity] = origin
            chain = transfers[start:] + tail_transfers
            if chain:
                content_transfers[identity] = chain
                if producer is None and origin is None:
                    content_origins[identity] = {'reason': 'source_content_producer_not_observed',
                                                 'material': chain[-1]['source_material']}
        return producer

    arguments = {identity: _argument_paths(event['argv'], event['cwd'])
                 for identity, event in events.items() if event['kind'] == 'exec'}
    repository_reads = []
    uses = defaultdict(dict)
    unresolved_reads = []
    prefix = repo_root.rstrip('/') + '/'
    for identity, event in events.items():
        if event['kind'] not in {'read', 'mapped'}:
            continue
        material = materials[event['material']]
        if material['kind'] != 'file':
            continue
        sources = by_version.get((material['path'], material['sha256']), ())
        if not sources:
            continue
        if event['kind'] == 'read' and event['binding'] != 'matches_read_bytes':
            unresolved_reads.append({
                'event': identity, 'execution': event['execution'], 'action': event['action'],
                'material': event['material'], 'sources': sources, 'path': material['path'],
                'sha256': material['sha256'], 'offset': event['offset'], 'bytes': event['bytes'],
                'observed_data_sha256': event['data'], 'reason': event['binding']})
            continue
        if (material['path'].startswith(prefix)
                and not {'.git', 'node_modules', '.venv'} & set(material['path'].split('/'))):
            repository_reads.append((event['execution'], event['ordinal'], sources))
        execution = event['execution']
        argument_bindings = arguments[execution].get(material['path'], [])
        if not argument_bindings and not any(rows[sid]['authored'] for sid in sources):
            continue
        for sid in sources:
            if not argument_bindings and not rows[sid]['authored']:
                continue
            use = uses[sid].setdefault(execution, {
                'execution': execution, 'action': event['action'],
                'material_ids': set(), 'read_events': [], 'read_ranges': [],
                'argument_bindings': argument_bindings,
                'basis': ('explicit_argv_path_and_observed_version_read' if argument_bindings
                          else 'authored_file_observed_version_read')})
            use['material_ids'].add(event['material'])
            use['read_events'].append(identity)
            if event['kind'] == 'read':
                use['read_ranges'].append([event['offset'], event['offset'] + event['bytes']])
    parents = {target: events[source]['execution']
               for source, target, kind in trajectory['edges'] if kind == 'starts'}
    ancestry = {}
    for execution in arguments:
        ancestors, ancestor = [], execution
        while ancestor is not None:
            ancestors.append(ancestor)
            ancestor = parents.get(ancestor)
        ancestry[execution] = ancestors
    reads_by_root = defaultdict(list)
    for execution, ordinal, sources in repository_reads:
        for ancestor in ancestry[execution]:
            reads_by_root[ancestor].append((ordinal, sources))

    producer_roots = {}

    def root_for_producer(producer):
        if producer is None or events[producer]['kind'] == 'action':
            return None
        execution = events[producer]['execution']
        root = execution
        pending = []
        while root in parents and parents[root] in parents:
            if root in producer_roots:
                root = producer_roots[root]
                break
            pending.append(root)
            root = parents[root]
        producer_roots[execution] = root
        for identity in pending:
            producer_roots[identity] = root
        return root

    producer_scopes = {}

    def producer_scope(producer):
        if producer not in producer_scopes:
            root = root_for_producer(producer)
            sources = ({source for ordinal, sources in reads_by_root.get(root, ())
                        if ordinal <= events[producer]['ordinal'] for source in sources}
                       if root is not None else set())
            producer_scopes[producer] = root, sorted(sources)
        return producer_scopes[producer]

    build_roots = {}
    for material_id, material in materials.items():
        if material['kind'] != 'file' or not material.get('mode', 0) & 0o111:
            continue
        producer = content_producer(material_id)
        if producer is None or events[producer]['kind'] == 'action':
            continue
        event = events[producer]
        root = root_for_producer(producer)
        build_roots[root] = max(build_roots.get(root, -1), event['ordinal'])
    build_executions = set()
    build_contexts = {}
    for execution in arguments:
        ancestor = execution
        while ancestor is not None:
            if ancestor in build_roots and events[execution]['ordinal'] <= build_roots[ancestor]:
                build_executions.add(execution)
                build_contexts[execution] = {'root': ancestor, 'artifact_ordinal': build_roots[ancestor]}
                break
            ancestor = parents.get(ancestor)
    executions = {}
    for execution in sorted({execution for source in uses.values() for execution in source}):
        event = events[execution]
        executable = materials[event['executable']] if 'executable' in event else None
        producer = None if executable is None else content_producer(event['executable'])
        # Resolved content producers retain their creating event or inline action.
        producer_action = None if producer is None else (
            producer if events[producer]['kind'] == 'action' else events[producer]['action'])
        producer_root, repository_sources = producer_scope(producer)
        executions[execution] = {
            'action': event['action'], 'argv': event['argv'], 'cwd': event['cwd'],
            'executable_material': event.get('executable'),
            'executable_version': (None if executable is None else {
                'material': event['executable'], 'path': executable['path'],
                'sha256': executable['sha256']}),
            'executable_producer': producer, 'executable_producer_action': producer_action,
            'executable_producer_root': producer_root,
            'producer_repository_sources': repository_sources,
            'repository_linked': bool(repository_sources),
            'build_execution': execution in build_executions,
            'build_context': build_contexts.get(execution), 'input_bindings': []}
        if event.get('executable') in content_origins:
            executions[execution]['unresolved_executable_content_origin'] = content_origins[event['executable']]
        if event.get('executable') in content_transfers:
            executions[execution]['executable_content_transfers'] = content_transfers[event['executable']]
    result = {}
    excluded = {}
    for sid, consumers in uses.items():
        result[sid] = [{**use, 'material_ids': sorted(use['material_ids'])}
                       for _, use in sorted(consumers.items())]
        for use in result[sid]:
            executions[use['execution']]['input_bindings'].append({
                'source': sid, 'path': rows[sid]['path'], 'sha256': source_versions[sid]['sha256'],
                'material_ids': use['material_ids'], 'read_events': use['read_events'],
                'argument_bindings': use['argument_bindings'], 'basis': use['basis']})
        material_ids = {material for use in consumers.values() for material in use['material_ids']}
        generated_in_build = all(
            content_producer(material) is not None
            and events[content_producer(material)]['kind'] != 'action'
            and events[content_producer(material)]['execution'] in build_executions
            for material in material_ids)
        only_build = all(execution in build_executions for execution in consumers)
        if only_build and (generated_in_build or not rows[sid]['path'].startswith(prefix)):
            reason = ('build_generated_material_consumed_only_by_build_executions' if generated_in_build
                      else 'external_source_observed_only_as_build_input')
            excluded[sid] = {'reason': reason,
                             'execution_refs': sorted(consumers), 'material_ids': sorted(material_ids)}
    return {'sources': result, 'executions': executions, 'excluded_sources': excluded,
            'unresolved_reads': unresolved_reads}


def interpreter_entry_sources(catalog, source_versions, executions, *, launch_requests=()):
    """Locate captured script entries distinct from the executing interpreter.

    A basename is a static locator only when the archive has one matching path.
    All captured versions at that path remain candidates; neither PATH nor an
    implementation version is inferred. Compiled images and their aliases do
    not become source entries merely because their bytes were archived.
    """
    by_path, by_name = defaultdict(list), defaultdict(set)
    for source in catalog:
        if source['id'] in source_versions:
            by_path[source['path']].append(source['id'])
            by_name[posixpath.basename(source['path'])].add(source['path'])
    selected, entries, unresolved = set(), [], []
    def locate(identity, argv, cwd, executable, request):
        command = argv[0]
        if '/' in command:
            if not command.startswith('/') and cwd is None:
                unresolved.append({'execution': identity, 'request': request, 'argv0': command,
                                   'reason': 'static_launch_working_directory_unresolved'})
                return
            path = posixpath.normpath(command if command.startswith('/') else
                                      posixpath.join(cwd, command))
            if executable is not None and path == executable['path']:
                return
            candidates = [path] if path in by_path else []
            basis = 'exact_argv_entry_path'
        else:
            if executable is not None and command == posixpath.basename(executable['path']):
                return
            candidates = sorted(by_name[command])
            basis = 'unique_captured_entry_basename_PATH_unproven'
        if len(candidates) != 1:
            unresolved.append({'execution': identity, 'request': request, 'argv0': command,
                'reason': 'captured_script_entry_missing' if not candidates else
                          'captured_script_entry_path_ambiguous', 'paths': candidates})
            return
        path = candidates[0]
        versions = [source for source in by_path[path]
                    if executable is None or source_versions[source]['sha256'] != executable['sha256']]
        if not versions:
            return
        selected.update(versions)
        entries.append({'execution': identity, 'request': request, 'path': path, 'sources': sorted(versions),
            'basis': basis, 'historical_implementation_version': 'unresolved',
            'dynamic_execution_claim': False})
    for identity, execution in executions.items():
        if not execution['build_execution'] and execution['executable_version'] is not None:
            locate(identity, execution['argv'], execution['cwd'], execution['executable_version'], None)
    for request in launch_requests:
        locate(None, request['argv'], None, None, request['argv_call'])
    return {'sources': sorted(selected), 'entries': entries, 'unresolved': unresolved}


def consumed_input_carriers(catalog, source_versions, usage, existing_carriers):
    """Add authored inputs consumed by an observed repository-built program."""
    covered = {carrier['source'] for carrier in existing_carriers}
    result = []
    for source in catalog:
        sid = source['id']
        if sid in covered or not source['authored'] or sid not in usage['sources']:
            continue
        consumers = [use for use in usage['sources'][sid]
                     if usage['executions'][use['execution']]['repository_linked']
                     and not usage['executions'][use['execution']]['build_execution']]
        if not consumers:
            continue
        version = source_versions[sid]
        result.append({
            'id': 'consumed-' + hashlib.sha256(sid.encode()).hexdigest()[:24],
            'source': sid, 'name': '<validation-input>', 'kind': 'validation_input',
            'execution_actions': sorted({use['action'] for use in consumers}),
            'execution_refs': sorted({use['execution'] for use in consumers}),
            'basis': 'authored_input_read_by_repository_built_executable',
            'sha256': version['sha256']})
    return result


def unparsed_input_programs(carriers, sources):
    """Keep original unsupported-format inputs without inventing a parse."""
    programs, unresolved = [], []
    for carrier in carriers:
        sid = carrier['source']
        source = sources[sid]
        start, end = carrier['start'], carrier['end']
        assert 0 <= start < end <= len(source['raw']), 'Carrier coordinates belong to its named source'
        identity = hashlib.sha256((sid + '\0' + str(start) + ':' + str(end)).encode()).hexdigest()
        programs.append({
            'id': identity, 'source': sid, 'path': source['path'],
            'sha256': hashlib.sha256(source['raw']).hexdigest(),
            'name': carrier['name'], 'kind': carrier['kind'],
            'ranges': [[start, end]], 'body_range': [start, end],
            'text': source['raw'][start:end].decode(),
            'carrier_ids': [carrier['id']], 'execution_actions': carrier['execution_actions'],
            'execution_refs': carrier.get('execution_refs', []),
            'support_sources': [sid], 'parts': [],
            'basis': carrier['basis'], 'parse_status': 'unresolved',
            'parse_reason': 'unsupported_source_format'})
        unresolved.append({'carrier': carrier['id'], 'source': sid,
                           'reason': 'unsupported_source_format',
                           'execution_refs': carrier.get('execution_refs', [])})
    return {'programs': programs, 'unresolved': unresolved, 'excluded': []}
