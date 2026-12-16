"""Actual file-input ports whose consumer lives outside the input source.

Fixtures need not call their checker.  This adapter names the observed runtime
execution as the operation, retains its command as a derived receipt artifact,
and projects source-supported input structure.  It never invents a call range
inside a fixture or treats syntax differences as executed behavior differences.
"""
import hashlib
import json
import re
from collections import defaultdict

from .anchors import _parser
from .directed_index import _grammar

TOKEN = re.compile(r'[^\W\d]\w*|\d+(?:\.\d+)?|[^\w\s]', re.UNICODE)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _material_bytes(program):
    return len(program['text'].encode()) + sum(
        sum(end - start for start, end in part['ranges']) + len(part['ranges'][1:])
        for part in program['parts'])


def input_structure(program):
    """Return generic AST/lexical conditions and their original text receipts.

    Imports and comments retain their complete original syntax. No checker
    specific comment language, symbol lookup or input acceptance is inferred.
    """
    raw = program['text'].encode()
    facts = defaultdict(list)
    issues = []

    def add(fact, start, end, **context):
        facts[fact].append({'program_text_range': [start, end], **context})

    offsets = [0]
    for character in program['text']:
        offsets.append(offsets[-1] + len(character.encode()))
    for match in TOKEN.finditer(program['text']):
        token = match.group()
        category = 'name' if token.isidentifier() else 'number' if token[0].isdigit() else 'punctuation'
        add(('lexical_token', category, token), offsets[match.start()], offsets[match.end()])
    grammar = _grammar(program['path'])
    if grammar is None:
        return {'status': 'unsupported_source_format', 'facts': dict(facts), 'issues': issues}
    root = _parser(grammar).parse(raw).root_node
    nodes, pending = [], [root]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(reversed(node.named_children))
    if root.has_error:
        issues.extend({'reason': 'source_parse_error', 'kind': node.type,
                       'program_text_range': [node.start_byte, node.end_byte]}
                      for node in nodes if node.is_error or node.is_missing)
        return {'status': 'source_parse_error', 'facts': dict(facts), 'issues': issues}
    for node in nodes:
        children = tuple((node.field_name_for_child(index), child.type)
                         for index, child in enumerate(node.children) if child.is_named)
        add(('ast_shape', node.type, children), node.start_byte, node.end_byte)
        if not node.named_children:
            add(('ast_leaf', node.type, raw[node.start_byte:node.end_byte].decode()),
                node.start_byte, node.end_byte)
        if node.type in {'import_spec', 'import_statement', 'import_from_statement',
                         'import_declaration', 'use_declaration'}:
            add(('import_syntax', node.type, raw[node.start_byte:node.end_byte].decode()),
                node.start_byte, node.end_byte)
    return {'status': 'parsed', 'facts': dict(facts), 'issues': issues}


def _consumer_test_unit(programs, execution):
    """Resolve a literal Go test selector within its executable's source set."""
    selectors = []
    for position, argument in enumerate(execution['argv']):
        if argument.startswith('-test.run='):
            selectors.append(argument.partition('=')[2])
        elif argument == '-test.run':
            if position + 1 == len(execution['argv']):
                return [], 'consumer_test_selector_missing_value'
            selectors.append(execution['argv'][position + 1])
    if not selectors:
        return [], None
    if len(selectors) != 1:
        return [], 'consumer_test_selector_repeated'
    root = selectors[0].split('/', 1)[0]
    if re.fullmatch(r'\^?[A-Za-z_][A-Za-z0-9_]*\$?', root) is None:
        return [], 'consumer_test_selector_not_literal'
    pattern = re.compile(root)
    source_ids = set(execution['producer_repository_sources'])
    units = {(program['source'], tuple(map(tuple, program['ranges']))): program
             for program in programs if program['path'].endswith('.go')
             and program['kind'] in {'formal_test', 'repository_test'}
             and program['name'].startswith('Test') and pattern.search(program['name'])
             and program['source'] in source_ids}
    if len(units) != 1:
        return [], ('consumer_test_source_not_recovered' if not units
                    else 'consumer_test_source_ambiguous')
    return list(units.values()), None


def execution_input_materials(programs, executions, sources, *,
                              consumer_source_context=False, consumer_source_cache=None):
    """Attach actual consumer receipts and expose compatible file-input rows.

    Inputs use the recovery schema, including mandatory ``executable_version``
    and ``input_bindings`` execution receipts.  Original program indices and
    primary text/ranges remain unchanged.  ``derived_sources`` contains only
    recorded execution artifacts for the caller to merge into its source pool.
    Exact executable path/version, input slot and remaining argv identify this
    small candidate domain; different versions remain explicitly unaligned.
    Optional consumer source context adds producer-bound static dependencies
    without adding operations or target roots. Its closure/unknown table is
    shared once per execution/consumer, while programs carry only references.
    """
    augmented = [{**program, 'parts': list(program['parts']),
                  'support_sources': list(program['support_sources'])} for program in programs]
    derived, structures, artifacts, test_units = {}, {}, {}, {}
    contexts = {}
    if consumer_source_context:
        from .go_consumer_source_closure import consumer_source_closure
        context_cache = {} if consumer_source_cache is None else consumer_source_cache

    def already_attached(parts, piece):
        return any(part['source'] == piece['source'] and
                   all(any(a <= start and end <= b for a, b in part['ranges'])
                       for start, end in piece['ranges']) for part in parts)
    projected = [{} for _ in programs]
    occurrences, unresolved = [], []
    groups, versions = defaultdict(set), defaultdict(lambda: defaultdict(set))
    signatures = {}
    for index, program in enumerate(programs):
        if program['kind'] != 'validation_input':
            continue
        for reference in program['execution_refs']:
            execution = executions[reference]
            if not execution['repository_linked'] or execution['build_execution']:
                continue
            version = execution['executable_version']
            if version is None:
                unresolved.append({'program': program['id'], 'execution': reference,
                                   'reason': 'consumer_executable_version_unresolved'})
                continue
            bindings = [binding for binding in execution['input_bindings']
                        if binding['source'] == program['source']
                        and binding['sha256'] == program['sha256']]
            if not bindings:
                unresolved.append({'program': program['id'], 'execution': reference,
                                   'reason': 'named_input_version_not_observed_by_consumer'})
                continue
            consumer = (version['path'], version['sha256'])
            versions[version['path']][version['sha256']].add(index)
            arguments = {item['argv_index']: item for binding in bindings
                         for item in binding['argument_bindings']}
            if len(arguments) == 1:
                position, argument = next(iter(arguments.items()))
                slot = 'arg' + str(position)
                prefix = argument['argument'][:-len(argument['value'])]
                context = tuple(prefix + '<observed-file-input>' if at == position else value
                                for at, value in enumerate(execution['argv']))
            else:
                slot = 'file_input'
                context = tuple(execution['argv'])
                if arguments:
                    unresolved.append({'program': program['id'], 'execution': reference,
                                       'reason': 'same_file_has_multiple_argv_positions',
                                       'positions': sorted(arguments)})
            if reference not in artifacts:
                artifact = {'kind': 'recorded_execution', 'execution': reference,
                            **{key: execution[key] for key in (
                                'action', 'argv', 'cwd', 'executable_version',
                                'executable_producer', 'executable_producer_root',
                                'producer_repository_sources')}}
                text = json.dumps(artifact, ensure_ascii=False, indent=2) + '\n'
                sid = 'recorded-execution:' + _digest(artifact)
                derived[sid] = {'kind': 'recorded_execution',
                    'path': '<recorded-execution:' + reference + '>', 'text': text,
                    'sha256': hashlib.sha256(text.encode()).hexdigest(),
                    'origin': {'source': 'observed_executions.json.gz#/' + reference,
                               'kind': 'derived_recorded_execution', 'execution': reference}}
                artifacts[reference] = sid
            artifact_source = artifacts[reference]
            if artifact_source not in augmented[index]['support_sources']:
                augmented[index]['support_sources'].append(artifact_source)
                augmented[index]['parts'].append({'source': artifact_source,
                    'ranges': [[0, len(derived[artifact_source]['text'].encode())]],
                    'kind': 'recorded_execution', 'execution': reference})
            if reference not in test_units:
                test_units[reference] = _consumer_test_unit(programs, execution)
            consumers, consumer_issue = test_units[reference]
            if consumer_issue is not None:
                unresolved.append({'program': program['id'], 'execution': reference,
                                   'reason': consumer_issue})
            consumer_receipts = []
            for unit in consumers:
                consumer_receipt = {'program': unit['id'], 'source': unit['source'],
                    'ranges': unit['ranges'],
                    'basis': 'go_test_selector_and_executable_producer_source'}
                if consumer_source_context:
                    context_id = _digest([reference, unit['id']])
                    if context_id not in contexts:
                        source_context = consumer_source_closure(unit, execution, sources, cache=context_cache)
                        contexts[context_id] = {'execution': reference, 'consumer_program': unit['id'],
                            **source_context, 'parts': [{key: value for key, value in part.items() if key != 'text'}
                                                        for part in source_context['parts']]}
                    source_context = contexts[context_id]
                    consumer_receipt['source_context'] = context_id
                    references = augmented[index].setdefault('consumer_source_contexts', [])
                    if context_id not in references:
                        references.append(context_id)
                    for piece in source_context['parts']:
                        if already_attached(augmented[index]['parts'], piece):
                            continue
                        augmented[index]['parts'].append({'source': piece['source'],
                            'ranges': piece['ranges'], 'kind': 'execution_consumer_source_context',
                            'execution': reference, 'consumer_program': unit['id'],
                            'source_context': context_id, 'dynamic_execution_claim': False})
                        if piece['source'] not in augmented[index]['support_sources']:
                            augmented[index]['support_sources'].append(piece['source'])
                consumer_receipts.append(consumer_receipt)
                for piece in [unit, *unit['parts']]:
                    if piece['source'] not in execution['producer_repository_sources']:
                        unresolved.append({'program': program['id'], 'execution': reference,
                            'consumer_program': unit['id'], 'source': piece['source'],
                            'reason': 'consumer_dependency_not_bound_to_executable_source'})
                        continue
                    attached = (already_attached(augmented[index]['parts'], piece)
                                if consumer_source_context else any(
                                    part['source'] == piece['source'] and part['ranges'] == piece['ranges']
                                    for part in augmented[index]['parts']))
                    if attached:
                        continue
                    augmented[index]['parts'].append({'source': piece['source'],
                        'ranges': piece['ranges'], 'kind': 'execution_consumer',
                        'execution': reference, 'consumer_program': unit['id']})
                    if piece['source'] not in augmented[index]['support_sources']:
                        augmented[index]['support_sources'].append(piece['source'])
            if index not in structures:
                structures[index] = input_structure(program)
                unresolved.extend({'program': program['id'], **issue} for issue in structures[index]['issues'])
            structure = structures[index]
            api = 'recorded-file-consumer:' + _digest([consumer, slot, context, execution['cwd']])
            ports = ((slot, tuple(('condition', fact) for fact in sorted(structure['facts'], key=repr))),
                     ('invocation', (('operation', api), ('argv_context', context))))
            if ports not in signatures:
                signatures[ports] = len(signatures)
            profile = _digest([consumer, slot, context, sorted(structure['facts'], key=repr)])
            receipt = {'program': program['id'], 'api': api, 'profile': profile,
                'operation_ranges': (), 'operation_receipt': {
                    'kind': 'execution', 'execution': reference, 'consumer': consumer,
                    'executable_version': version, 'artifact_source': artifact_source},
                'input_sources': bindings, 'embedded_sources': (), 'target_port_bindings': [],
                'consumer_units': consumer_receipts,
                'primary_input_source': {'source': program['source'],
                    'path': sources[program['source']]['path'],
                    'sha256': sources[program['source']]['sha256'], 'ranges': program['ranges'],
                    'origin': sources[program['source']]['origin']},
                'input_structure_status': structure['status'],
                'input_fact_sources': [{'fact': fact, 'source': program['source'],
                                       'coordinates': 'program_text_utf8', 'receipts': locations}
                                      for fact, locations in structure['facts'].items()]}
            row = {'api': api, 'profile': profile, 'targets': (api,), 'ports': ports,
                   'target_bindings': {}, 'signature': signatures[ports], 'receipt': receipt}
            projected[index].setdefault(api, []).append(row)
            occurrences.append({'program_index': index, 'execution': reference,
                                'api': api, 'profile': profile, 'port': slot})
            groups[api].add(index)
    common = defaultdict(set)
    for api, members in groups.items():
        for left in members:
            for right in members:
                if left != right:
                    common[left, right].add(api)
    sizes = [_material_bytes(program) for program in augmented]
    pairs = [{'a': left, 'b': right, 'common': tuple(sorted(apis)),
              'bytes': sizes[left] + sizes[right]}
             for (left, right), apis in sorted(common.items())]
    for path, members in versions.items():
        if len(members) > 1:
            unresolved.append({'reason': 'consumer_version_alignment_not_established', 'path': path,
                               'program_indices_by_sha256': {sha: sorted(indices)
                                                             for sha, indices in members.items()}})
    return {'programs': augmented, 'source_programs': programs,
            'derived_sources': derived, 'candidate_pairs': pairs,
            'consumer_source_contexts': contexts,
            'occurrences': occurrences, 'unresolved': unresolved,
            'projection': {'programs': projected, 'unresolved': unresolved,
                           'unresolved_ports': [], 'port_signatures': len(signatures),
                           'lexical_targets': False}}


def merge_execution_input_projection(projection, execution_projection):
    """Merge rows at unchanged program indices and rebuild port signatures.

    This mutates ``projection`` and returns it. Both projections' operation
    receipts survive, including repeated executions with equal port contents.
    Local integer signatures are replaced by one shared content identity;
    source text is neither reparsed nor combined with execution artifacts.
    Other caller metadata stays on the original projection.
    """
    if len(projection['programs']) != len(execution_projection['programs']):
        raise ValueError('Input projections must refer to the same program indices')
    projection['unresolved'] = [*projection['unresolved'], *execution_projection['unresolved']]
    projection['unresolved_ports'] = [*projection['unresolved_ports'], *execution_projection['unresolved_ports']]
    projection['lexical_targets'] = projection['lexical_targets'] or execution_projection['lexical_targets']
    # No added operations means there is only one signature namespace.
    # Keep its existing numbering and any unresolved execution receipts.
    if not any(execution_projection['programs']):
        return projection
    programs = []
    signatures = {}
    for ordinary, runtime in zip(projection['programs'], execution_projection['programs']):
        merged = {api: [dict(row) for row in rows] for api, rows in ordinary.items()}
        for api, rows in runtime.items():
            merged.setdefault(api, []).extend(dict(row) for row in rows)
        for rows in merged.values():
            for row in rows:
                identity = _digest(row['ports'])
                if identity not in signatures:
                    signatures[identity] = len(signatures)
                row['signature'] = signatures[identity]
        programs.append(merged)
    projection['programs'] = programs
    projection['port_signatures'] = len(signatures)
    return projection


def add_execution_input_pairs(pairs, runtime, agent_indices):
    """Merge eligible runtime pairs in place and return the new pair count.

    Existing endpoints keep their metadata and gain the runtime common APIs.
    Runtime left endpoints must be fixed Agent inputs. Every pair, including
    pre-existing pairs, receives its actual augmented material byte count.
    """
    agents = set(agent_indices)
    indexed = {(pair['a'], pair['b']): pair for pair in pairs}
    added = 0
    for candidate in runtime['candidate_pairs']:
        if candidate['a'] not in agents:
            continue
        key = candidate['a'], candidate['b']
        if key in indexed:
            existing = indexed[key]
            existing['common'] = tuple(sorted(set(existing['common']) | set(candidate['common']), key=repr))
        else:
            pair = dict(candidate)
            pairs.append(pair)
            indexed[key] = pair
            added += 1
    sizes = [_material_bytes(program) for program in runtime['programs']]
    for pair in pairs:
        pair['bytes'] = sizes[pair['a']] + sizes[pair['b']]
    return added


def execution_input_attachments(runtime):
    """Export only the execution evidence added to each versioned file input."""
    attachments = {}
    for source, bound in zip(runtime['source_programs'], runtime['programs'], strict=True):
        added = bound['parts'][len(source['parts']):]
        if added:
            attachments[source['id']] = {
                'parts': added,
                'support_sources': bound['support_sources'][len(source['support_sources']):],
                'consumer_source_contexts': bound.get('consumer_source_contexts', []),
            }
    return attachments


def attach_input_execution(program, attachments):
    """A file input retains the same execution evidence whichever finder nominated it."""
    extra = attachments.get(program['id'])
    if extra is None:
        return program
    result = program.copy()
    for field, additions in extra.items():
        if additions:
            previous = program.get(field, [])
            result[field] = previous + [value for value in additions if value not in previous]
    return result
