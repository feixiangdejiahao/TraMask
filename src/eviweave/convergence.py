"""Conditional common influence points over source-backed expression ports.

Historical graphs remain separate. A donor port is first mapped to an explicit
API/constructor-owner/port in A; only then are A's typed dependencies queried.
The returned paths are static dependencies and proposed bindings, not execution
or test-sufficiency proofs. Unparsed bodies and missing bindings remain unknown.
"""
from collections import defaultdict, deque
import json
from pathlib import PurePosixPath

from .behavior_projection import ProjectionIndex
from .directed_index import _aliases, _canonical, _grammar
from .evidence import SourceGraph
from .transfer_intents import FRAMEWORK, OBSERVE, _shape


def _key(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _generic(name):
    return name in FRAMEWORK | {'main', 't', 'T'} or OBSERVE.fullmatch(name or '') is not None


def convergence_facts(resources, source_paths, endpoints=()):
    """Parse exact fragments once, then use the same compiler as saved F graphs.

    Fragment offsets/bodies are retained; disjoint fragments never acquire
    implicit cross-call or cross-version edges. Unsupported syntax stays unknown.
    """
    parts = []
    for resource in resources:
        source, start, body = resource['source'], resource['start'], resource['text']
        raw, path = body.encode(), source_paths[source]
        saved_resource = {'source': source, 'start': start, 'text': body}
        if _grammar(path) is None:
            parts.append({'resources': [saved_resource], 'nodes': [], 'edges': [], 'operations': [],
                          'unknowns': [{'kind': 'non_code_resource', 'ref': {'source': source, 'bytes': [start, start + len(raw)]}}]})
            continue
        identity = _key([source, start, start + len(raw)])
        graph = SourceGraph({'id': identity, 'path': path, 'raw': raw})
        if graph.issues:
            parts.append({'resources': [saved_resource], 'nodes': [], 'edges': [], 'operations': [],
                          'unknowns': [{**issue, 'ref': {'source': source, 'bytes': [start, start + len(raw)]}}
                                       for issue in graph.issues]})
            continue
        projection = ProjectionIndex(graph)
        behavior, relations = projection.behavior, projection.relations
        facts = behavior.view(range(len(graph.nodes)))
        facts['relations'] = {'edges': relations.edges}
        imports, opaque, pending = [], [], [graph.root]
        while pending:
            ast = pending.pop()
            if ast.type in {'import_statement', 'import_from_statement', 'import_spec', 'use_declaration'}:
                imports.append(graph.text(ast))
            if ast.type in {'raw_string_literal', 'template_string'}:
                opaque.append({'kind': 'opaque_embedded_language',
                               'ref': {'source': source, 'bytes': [start + ast.start_byte, start + ast.end_byte]}})
            pending.extend(reversed(ast.named_children))
        aliases, targets, shapes, observations = _aliases(imports), {}, {}, {}
        for op in behavior.operations:
            spelling = op['callee']['text'] if op['callee'] is not None and op['kind'] == 'call' else op['name']
            head = (spelling or '').split('.')[0]
            targets[op['id']] = {'name': _canonical(spelling or '', aliases), 'leaf': op['name'],
                                 'status': 'import' if head in aliases else 'nominal'}
            for port in op['arguments'] + ([op['receiver']] if op['receiver'] is not None else []):
                ast = graph.root.descendant_for_byte_range(port['range'][0], port['range'][1] - 1)
                shapes[op['id'], port['role']] = _shape(raw, ast)
            if op['observation'] is not None:
                observed = projection._observation(op, op)
                if op['kind'] != 'assert' and op['name'] not in {
                    'Equal', 'NotEqual', 'equal', 'notEqual', 'strictEqual', 'deepEqual', 'assertEquals',
                    'toBe', 'toEqual', 'toStrictEqual', 'toThrow', 'expect',
                    'print', 'Print', 'printf', 'Printf', 'println', 'Println',
                    'NoError', 'Error', 'True', 'False', 'Nil', 'NotNil', 'Empty', 'NotEmpty', 'Len'}:
                    observed['q'] = []
                if PurePosixPath(path).suffix == '.go' and op['name'] not in {'Equal', 'NotEqual'}:
                    if op['name'] in {'NoError', 'Error', 'True', 'False', 'Nil', 'NotNil', 'Empty', 'NotEmpty', 'Len'} and len(op['arguments']) >= 2:
                        observed['q'] = [op['arguments'][1]['range']]
                    elif op['name'] not in {'Print', 'Printf', 'Println'}:
                        observed['q'] = []
                observations[op['id']] = observed['q']
        document = {'behavior': facts, 'nodes': graph.export_nodes(), 'issues': graph.issues,
                    '_start': start, '_targets': targets, '_shapes': shapes, '_observations': observations,
                    '_parameter_order': {scope['id']: scope['parameter_order'] for scope in graph.scopes}}
        compiled = compile_saved_behavior(document, endpoints=endpoints, source=source, resources=[saved_resource])
        compiled['unknowns'].extend(opaque)
        parts.append(compiled)
    return merge_convergence_facts(parts)


def merge_convergence_facts(parts):
    """Union cached fragment graphs without inventing edges between fragments."""
    result = {key: [] for key in ('resources', 'nodes', 'edges', 'operations', 'unknowns')}
    seen = {key: set() for key in result}
    for part in parts:
        for key in result:
            for row in part[key]:
                identity = row['id'] if key in {'nodes', 'operations'} else _key(row)
                if identity not in seen[key]:
                    seen[key].add(identity)
                    result[key].append(row)
    return result


def prepare_saved_behavior(graph_doc):
    """Index one saved source once for its existing many slice selections."""
    operations, definitions, relations = defaultdict(list), defaultdict(list), defaultdict(list)
    for operation in graph_doc['behavior']['operations']:
        operations[operation['statement']].append(operation)
    for definition in graph_doc['behavior']['definitions']:
        definitions[definition['statement']].append(definition)
    for number, relation in enumerate(graph_doc['behavior']['relations']['edges']):
        relations[relation['from']].append((number, relation))
        relations[relation['to']].append((number, relation))
    return {'operations': operations, 'definitions': definitions, 'relations': relations,
            'definition_ids': {d['id']: d for d in graph_doc['behavior']['definitions']},
            'statements': {n['id']: n for n in graph_doc['nodes']}}


def compile_saved_behavior(graph_doc, selected_nodes=None, ranges=None, endpoints=(), *, source=None, resources=(), calls=(), prepared=None):
    """Select the already parsed F graph, preserving its scopes and typed edges.

    No unseen setup or observation is added from the rest of the saved file.
    Saved ports lack a full AST shape; their exact expression text is an
    explicit comparison control, not a claim of semantic novelty. ``calls`` may
    supply F's actual argument/parameter/return bindings for this selected view.
    """
    facts = graph_doc['behavior']
    start = graph_doc.get('_start', 0)
    prepared = prepare_saved_behavior(graph_doc) if prepared is None else prepared
    source = facts['source'] if source is None else source
    selected = set(prepared['statements']) if selected_nodes is None else set(selected_nodes)
    statements = prepared['statements']

    def visible_span(span):
        return ranges is None or any(a <= span[0] and span[1] <= b for a, b in ranges)

    visible = [op for statement in sorted(selected) for op in prepared['operations'][statement] if
               visible_span(op['expression_range'])]
    used = {version for op in visible for port in op['arguments'] + ([op['receiver']] if op['receiver'] is not None else [])
            for read in [port, *port['reads']] for version in read['definition_versions']}
    used.update(version for op in visible for version in op['result']['definitions'])
    definitions = {d['id']: d for statement in selected for d in prepared['definitions'][statement] if visible_span(d['range'])}
    operations = {op['id']: op for op in visible}
    annotated = {(e['source'], e['start'], e['end'], e['kind']): e for e in endpoints}
    result = {'resources': list(resources), 'nodes': [], 'edges': [], 'operations': [],
              'unknowns': list(graph_doc['issues']) + list(facts['issues'])}
    result['unknowns'].extend({'kind': 'definition_outside_saved_slice', 'definition': key,
                               'ref': {'source': source, 'bytes': [start + n for n in prepared['definition_ids'][key]['range']]}}
                              for key in used - set(definitions))
    nodes, compiled, ports = {}, {}, {}

    def ref(span):
        return {'source': source, 'bytes': [start + span[0], start + span[1]]}

    def node(key, kind, span, **values):
        nodes[key] = {'id': key, 'kind': kind, 'ref': ref(span), **values}
        return key

    def edge(before, after, kind, *, certainty='conditional_static_dependency', unknowns=(), evidence=None):
        if before in nodes and after in nodes:
            result['edges'].append({'from': before, 'to': after, 'kind': kind,
                                    'certainty': certainty, 'unknowns': list(unknowns),
                                    'evidence': {} if evidence is None else evidence})

    targets = {}
    for op in visible:
        span, kind = op['expression_range'], 'field' if op['kind'].startswith(('member_', 'subscript_')) else 'call'
        endpoint = annotated.get((source, start + span[0], start + span[1], kind))
        targets[op['id']] = endpoint['target'] if endpoint is not None else graph_doc.get('_targets', {}).get(op['id'], {
            'name': op['callee']['text'] if op['callee'] is not None and kind == 'call' else op['name'],
            'leaf': op['name'], 'status': 'nominal'})
    producers = {d: op for op in visible for d in op['result']['definitions']}
    callee_ranges = {tuple(op['callee']['range']) for op in visible if op['callee'] is not None}

    def owner(op):
        pending = [] if op['receiver'] is None else list(op['receiver']['definition_versions'])
        seen, owners = set(), set()
        while pending:
            key = pending.pop()
            if key in seen or key not in definitions:
                continue
            seen.add(key)
            if key in producers:
                api = targets[producers[key]['id']]
                if api['status'] != 'nominal' or (api['leaf'] or '')[:1].isupper():
                    owners.add(api['name'])
            pending.extend(definitions[key]['source_versions'])
        return next(iter(owners)) if len(owners) == 1 else None

    for definition in definitions.values():
        node(definition['id'], 'definition', definition['range'], binding=definition['binding'], unknowns=definition['unknowns'])
    for op in visible:
        key, span, args = op['id'], op['expression_range'], op['arguments']
        entry = {'id': key, 'leaf': op['name'], 'kind': op['kind'], 'target': targets[key],
                 'owner': owner(op), 'owner_value': None if op['receiver'] is None else op['receiver']['value_identity'],
                 'ref': ref(span), 'ports': [], 'result': None, 'observed_q': [],
                 'scope': [facts['source'], op['scope']], 'local_callee': bool(op['targets']),
                 'callable_lookup': tuple(span) in callee_ranges, 'unknowns': list(op['unknowns'])}
        q = []
        if op['observation'] is not None:
            if op['id'] in graph_doc.get('_observations', {}):
                q = graph_doc['_observations'][op['id']]
            elif op['name'] in {'Equal', 'NotEqual'} and len(args) >= 3:
                q = [args[2]['range']]
            elif op['name'] in {'NoError', 'Error', 'True', 'False', 'Nil', 'NotNil', 'Empty', 'NotEmpty', 'Len'} and len(args) >= 2:
                q = [args[1]['range']]
            elif op['name'] in {'equal', 'notEqual', 'strictEqual', 'deepEqual', 'assertEquals'} and len(args) >= 2:
                q = [args[0]['range']]
            elif op['kind'] == 'assert' and args and args[0]['ast_type'] in {
                'identifier', 'attribute', 'call', 'member_expression', 'call_expression', 'selector_expression', 'field_expression'}:
                q = [args[0]['range']]
            else:
                result['unknowns'].append({'kind': 'observation_actual_operand_unresolved', 'ref': ref(span)})
            if not q and op['id'] in graph_doc.get('_observations', {}):
                result['unknowns'].append({'kind': 'observation_actual_operand_unresolved', 'ref': ref(span)})
        else:
            entry['result'] = node(f'{key}:result', 'field' if op['kind'].startswith(('member_', 'subscript_')) else 'result',
                                   span, operation=key, leaf=op['name'], owner=entry['owner'], unknowns=op['unknowns'])
            nodes[entry['result']]['callable_lookup'] = tuple(span) in callee_ranges
        for number, qspan in enumerate(q):
            if not visible_span(qspan):
                result['unknowns'].append({'kind': 'observation_q_outside_saved_slice', 'ref': ref(qspan)})
                continue
            entry['observed_q'].append(node(f'{key}:q:{number}', 'observed_q', qspan, operation=key, oracle='not_validated'))
        for port in args + ([op['receiver']] if op['receiver'] is not None else []):
            if not visible_span(port['range']):
                result['unknowns'].append({'kind': 'port_outside_saved_slice', 'ref': ref(port['range']), 'role': port['role']})
                continue
            pkey = node(f'{key}:port:{port["role"]}', 'port', port['range'], operation=key,
                        role=port['role'], text=port['text'], unknowns=port['unknowns'])
            ports[key, port['role']] = pkey
            entry['ports'].append({'id': pkey, 'role': port['role'], 'ref': ref(port['range']),
                                   'shape': graph_doc.get('_shapes', {}).get((key, port['role']), ['saved_expression_text', port['ast_type'], port['text']]),
                                   'value_identity': port['value_identity'], 'identity_text': port['text'],
                                   'ast_type': port['ast_type'],
                                   'comparison_basis': 'parsed_shape' if (key, port['role']) in graph_doc.get('_shapes', {}) else 'saved_expression_text'})
            if entry['result'] is not None and not op['targets']:
                edge(pkey, entry['result'], 'operation_input_result',
                     unknowns=['callee_semantics_not_inferred'] if op['kind'] == 'call' else (),
                     evidence={'operation': ref(span), 'role': port['role']})
        compiled[key] = entry
        if op['targets'] or op['callback_values']:
            result['unknowns'].append({'kind': 'cross_call_binding_not_expanded', 'ref': ref(span)})
    visible_relations = {number: relation for key in set(compiled) | set(definitions)
                         for number, relation in prepared['relations'][key]}
    for relation in visible_relations.values():
        before, after, kind, evidence = relation['from'], relation['to'], relation['kind'], relation['evidence']
        # The explicit operation result owns its definition's value flow. A
        # syntactic RHS read must not bypass a resolved callee's unused argument.
        if kind == 'construction_input' and (after in producers or evidence['use'] == 'callable'):
            continue
        if after in definitions and definitions[after]['value_range'] is not None and not visible_span(definitions[after]['value_range']):
            result['unknowns'].append({'kind': 'definition_value_outside_saved_slice', 'ref': ref(definitions[after]['value_range']),
                                       'definition': after})
            continue
        if before in compiled:
            before = compiled[before]['result']
        if before is None:
            continue
        if kind == 'lexical_cell_definition' and before in nodes:
            node(after, 'lexical_cell', definitions[relation['from']]['range'], binding=evidence['binding'], unknowns=relation['unknowns'])
        if kind == 'guard_definition' and after in compiled:
            gspan = evidence['range']
            if not visible_span(gspan) or not any(guard['statement'] in selected and guard['range'] == gspan for guard in operations[after]['guards']):
                result['unknowns'].append({'kind': 'guard_outside_saved_slice', 'ref': ref(gspan),
                                           'controlled_operation': compiled[after]['ref']})
                continue
            gkey = f'{facts["source"]}:guard:{operations[after]["scope"]}:{gspan[0]}:{gspan[1]}'
            node(gkey, 'guard', gspan, unknowns=['path_feasibility_not_established'])
            destinations = [gkey]
            if compiled[after]['result'] is not None:
                controllers = statements[operations[after]['statement']]['control']
                if any(guard['statement'] in controllers and guard['range'] == gspan for guard in operations[after]['guards']):
                    edge(gkey, compiled[after]['result'], 'source_control', certainty='conditional_control_dependency', evidence=evidence)
        elif after in compiled:
            span = evidence.get('read_range', evidence.get('producer_range', evidence.get('port_range')))
            if span is None:
                destinations = []
            elif operations[after]['observation'] is None:
                destinations = [ports[after, evidence['port']]] if (after, evidence['port']) in ports else []
            else:
                destinations = [q for q in compiled[after]['observed_q']
                                if nodes[q]['ref']['bytes'][0] <= start + span[0] and start + span[1] <= nodes[q]['ref']['bytes'][1]
                                and (nodes[q]['ref']['bytes'] == ref(span)['bytes'] or not any(
                                    other['id'] != after and other['statement'] == operations[after]['statement']
                                    and nodes[q]['ref']['bytes'] == ref(other['expression_range'])['bytes'] for other in visible))]
        else:
            destinations = [after]
        for destination in destinations:
            source_data = (relation['from'] in definitions and after in operations and
                           definitions[relation['from']]['statement'] in statements[operations[after]['statement']]['data'])
            edge(before, destination, kind, certainty=relation['certainty'], unknowns=relation['unknowns'],
                 evidence={**evidence, 'source': source, 'resource_start': start, 'source_data_dependency': source_data})
    by_statement = defaultdict(list)
    for op in visible:
        by_statement[op['statement']].append(op)
    for op in visible:
        entry = compiled[op['id']]
        if entry['owner_value'] is None or entry['result'] is None:
            continue
        for previous in statements[op['statement']]['state']:
            for old in by_statement[previous]:
                prior = compiled[old['id']]
                if prior['scope'] != entry['scope'] or prior['owner_value'] != entry['owner_value'] or prior['result'] is None:
                    continue
                if old['kind'] not in {'call', 'member_write', 'subscript_write'}:
                    continue
                if old['kind'].endswith('_write') and op['kind'].startswith(('member_', 'subscript_')) and old['name'] != op['name']:
                    continue
                edge(prior['result'], entry['result'], 'source_state', certainty='may_state_effect',
                     unknowns=['call_effect_or_field_lifetime_not_proven'],
                     evidence={'owner_value': entry['owner_value'], 'before': prior['ref'], 'after': entry['ref']})
    # Summarize each named call instance without linking actual values to the
    # shared formal nodes. Two callers must not acquire each other's inputs.
    call_summaries = []
    for call in calls:
        binding = call.get('behavior')
        if binding is None or binding['operation'] not in compiled:
            continue
        for argument in call['arguments']:
            parameter = argument.get('definition')
            if parameter not in nodes:
                continue
            for role in argument['ports']:
                if (binding['operation'], role) in ports:
                    returned = [compiled[key]['result'] for key in binding['return_operations'] if key in compiled]
                    call_summaries.append((ports[binding['operation'], role], parameter,
                                           compiled[binding['operation']]['result'], returned,
                                           {'call_site': call['site'], 'parameter': argument['parameter']}))
    # Fresh parser adapters retain parameter order; frozen F records use the
    # explicit call binding path above. Both feed the same port dependency graph.
    local_calls = [op for op in visible if len(op['targets']) == 1 and op['receiver'] is None]
    parameter_order = graph_doc.get('_parameter_order', {})
    for call in local_calls:
        scope = call['targets'][0]['scope']
        if scope not in parameter_order:
            continue
        parameters = parameter_order[scope]
        returns = [compiled[op['id']]['result'] for op in visible if op['scope'] == scope and op['kind'] == 'return']
        for port in compiled[call['id']]['ports']:
            role = port['role']
            if role.startswith('positional:'):
                position = int(role.split(':')[1])
                parameter = parameters[position] if position < len(parameters) else None
            else:
                parameter = role.split(':', 1)[1] if role.startswith('keyword:') else None
            if parameter is None or parameter not in parameters:
                continue
            parameter_id = f'{facts["source"]}:parameter:{scope}:{parameter}'
            call_summaries.append((port['id'], parameter_id, compiled[call['id']]['result'], returns,
                                   {'call': compiled[call['id']]['ref'], 'parameter': parameter}))
    summarized, changed = set(), True
    while changed:
        changed = False
        outgoing = defaultdict(list)
        for relation in result['edges']:
            outgoing[relation['from']].append(relation)
        for actual, parameter_id, call_result, returns, proof in call_summaries:
            paths = _walk([parameter_id], outgoing)
            for returned in returns:
                pair = actual, returned
                if returned not in paths or pair in summarized:
                    continue
                summarized.add(pair)
                path_unknowns = sorted({u for part in paths[returned] for u in part['unknowns']})
                edge(actual, call_result, 'local_callee_return_dependency',
                     unknowns=path_unknowns,
                     evidence={**proof, 'parameter_ref': nodes[parameter_id]['ref'], 'callee_path': paths[returned]})
                changed = True
    result['nodes'] = list(nodes.values())
    result['operations'] = list(compiled.values())
    return result


def _mapping_key(op):
    api = op['target']
    if _generic(op['leaf']) or op['result'] is None or op['callable_lookup']:
        return None
    if op['owner'] is not None:
        return _key(['owner_api', op['kind'], op['owner'], api['name'] if api['status'] != 'nominal' else op['leaf']])
    if api['status'] != 'nominal' or (api['leaf'] or '')[:1].isupper() or op['local_callee']:
        return _key(['api', op['kind'], api['name']])
    return None


def mapping_keys(facts, terms=None, *, anchor_refs=None):
    """Serializable exact API/owner retrieval keys; no matching path is implied."""
    return tuple(sorted({key for op in facts['operations']
                         if (anchor_refs is None and (terms is None or op['leaf'] in terms)) or
                            (anchor_refs is not None and (op['ref']['source'], *op['ref']['bytes']) in anchor_refs)
                         for key in [_mapping_key(op)] if key is not None}))


def _walk(seeds, adjacency):
    paths, pending = {seed: [] for seed in seeds}, deque(seeds)
    while pending:
        current = pending.popleft()
        for edge in adjacency[current]:
            after = edge['to']
            if after not in paths:
                paths[after] = paths[current] + [edge]
                pending.append(after)
    return paths


def prepare_convergence_query(a, terms, *, anchor_refs=None):
    """Cache one A fragment union's indices and walks for many donor queries."""
    nodes = {n['id']: n for n in a['nodes']}
    adjacency, candidates = defaultdict(list), defaultdict(list)
    for edge in a['edges']:
        adjacency[edge['from']].append(edge)
    for op in a['operations']:
        key = _mapping_key(op)
        if key is not None:
            candidates[key].append(op)
    anchors = [op for op in a['operations'] if not _generic(op['leaf']) and not op['callable_lookup'] and
               (op['leaf'] in terms if anchor_refs is None else (op['ref']['source'], *op['ref']['bytes']) in anchor_refs)]
    roots = [(op, port) for op in anchors for port in op['ports']]
    return {'nodes': nodes, 'adjacency': adjacency, 'candidates': candidates,
            'operations': {op['id']: op for op in a['operations']}, 'roots': roots,
            'paths': {port['id']: _walk([port['id']], adjacency) for _, port in roots}, 'walks': {},
            'anchor_refs': anchor_refs}


def query_convergence(a, b, terms, *, prepared=None, anchor_refs=None):
    """Map B roles into A, then retain nearest concrete double-reachable sinks.

    A's condition roots are task-anchored input/receiver ports. B supplies a
    separately evidenced, structurally different role at the same concrete API
    and constructor owner. The port mapping is a proposed edit, recorded before
    both paths follow A's existing dependencies. Missing roles/owners/callees are
    reported; absence of a sink must not remove the material from later search.
    """
    prepared = prepare_convergence_query(a, terms, anchor_refs=anchor_refs) if prepared is None else prepared
    nodes, adjacency, a_ops = prepared['nodes'], prepared['adjacency'], prepared['operations']
    candidates, roots, a_paths = prepared['candidates'], prepared['roots'], prepared['paths']

    def walk(seed):
        if seed not in prepared['walks']:
            prepared['walks'][seed] = _walk([seed], adjacency)
        return prepared['walks'][seed]

    bindings, sinks, unknowns = [], [], list(a['unknowns']) + list(b['unknowns'])
    b_nodes = {n['id']: n for n in b['nodes']}
    b_adjacency, b_walks = defaultdict(list), {}
    b_operations = {op['id']: op for op in b['operations']}
    for relation in b['edges']:
        b_adjacency[relation['from']].append(relation)

    def donor_walk(seed):
        if seed not in b_walks:
            b_walks[seed] = _walk([seed], b_adjacency)
        return b_walks[seed]
    for donor in b['operations']:
        key = _mapping_key(donor)
        if key is None:
            continue
        for target in candidates[key]:
            if prepared['anchor_refs'] is None and not (donor['leaf'] in terms or target['leaf'] in terms):
                continue
            target_ports = {p['role']: p for p in target['ports']}
            for donor_port in donor['ports']:
                if donor_port['role'] == 'receiver':
                    continue
                role = donor_port['role']
                if role not in target_ports:
                    unknowns.append({'kind': 'target_role_missing', 'a': target['ref'], 'b': donor_port['ref'], 'role': role})
                    continue
                mapped = target_ports[role]
                # One explicit syntax-control policy for both adapters. Literal
                # differences can nominate conditions, but imply no behavioral
                # novelty or concrete influence without the dependency paths.
                comparison_basis = 'expression_text_control'
                same_condition = mapped['identity_text'].strip() == donor_port['identity_text'].strip()
                if same_condition:
                    continue
                binding = {'a': mapped['ref'], 'b': donor_port['ref'], 'a_node': mapped['id'],
                           'b_node': donor_port['id'], 'role': role, 'api': target['target'],
                           'owner': target['owner'], 'kind': 'proposed_port_transfer',
                           'difference_basis': comparison_basis,
                           'unknowns': ['cross_material_binding_not_executed', 'runtime_owner_instance_not_established']}
                bindings.append(binding)
                b_path = walk(mapped['id'])
                for anchor, a_port in roots:
                    if a_port['id'] == mapped['id']:
                        continue  # Two values for one single-value role are alternatives.
                    left_paths = a_paths[a_port['id']]
                    common = set(left_paths) & set(b_path)
                    specific = {point for point in common if nodes[point]['kind'] in {'result', 'field', 'guard', 'observed_q', 'lexical_cell'}
                                and not nodes[point].get('callable_lookup', False)
                                and (nodes[point]['kind'] not in {'result', 'field'} or
                                     not _generic(a_ops[nodes[point]['operation']]['leaf']))}
                    # A later common output is not an independent influence point.
                    # An opaque call-result meeting does not subsume a later
                    # precise field/guard/q. Report both evidence levels.
                    precise = {point for point in specific if nodes[point]['kind'] != 'result'}
                    bare = specific - precise
                    downstream = set()
                    for group in (precise, bare):
                        for point in group:
                            downstream.update(set(walk(point)) & group - {point})
                    for point in sorted(specific - downstream):
                        first, second = left_paths[point], b_path[point]
                        uncertainty = sorted({u for edge in first + second for u in edge['unknowns']}
                                             | set(binding['unknowns']))
                        sinks.append({'sink': nodes[point], 'a_root': a_port['ref'], 'b_root': donor_port['ref'],
                                      'a_role': a_port['role'], 'b_role': role, 'binding': binding,
                                      'a_path': first, 'b_path': [
                                          {'from': donor_port['id'], 'to': mapped['id'], 'kind': 'proposed_port_transfer',
                                           'certainty': 'proposed_binding', 'unknowns': binding['unknowns'],
                                           'evidence': {'a': mapped['ref'], 'b': donor_port['ref']}}, *second],
                                      'certainty': 'conditional_static_convergence', 'unknowns': uncertainty,
                                      'evidence_level': 'bare_call_result' if nodes[point]['kind'] == 'result' else
                                                        'unresolved_dependency' if 'callee_semantics_not_inferred' in uncertainty else
                                                        'may_state_effect' if any(e['certainty'] == 'may_state_effect' for e in first + second) else
                                                        'resolved_dependency',
                                      'target_observations': sorted(q for q in walk(point)
                                                                    if nodes[q]['kind'] == 'observed_q')})
            # A donor may supply the observation that A currently lacks. The
            # historical owner/result is explicitly rebound to the A instance;
            # its tail remains a proposed transfer, not an old shared execution.
            tail = donor_walk(donor['result'])
            donor_observations = {q for q in tail if b_nodes[q]['kind'] == 'observed_q'}
            if not donor_observations:
                continue
            observable_path_nodes = {part['from'] for q in donor_observations for part in tail[q]} | donor_observations
            specific_tail = {point for point in observable_path_nodes if point != donor['result']
                             and b_nodes[point]['kind'] in {'field', 'guard', 'observed_q'}
                             and not b_nodes[point].get('callable_lookup', False)
                             and (b_nodes[point]['kind'] != 'field' or not _generic(b_operations[b_nodes[point]['operation']]['leaf']))}
            later = set()
            for point in specific_tail:
                later.update(set(donor_walk(point)) & specific_tail - {point})
            for anchor, a_port in roots:
                a_to_owner = a_paths[a_port['id']]
                if target['result'] not in a_to_owner:
                    continue
                for point in sorted(specific_tail - later):
                    sink = b_nodes[point]
                    # Keep a genuinely new field/guard/observation role. An
                    # existing same-field observer may still differ in timing,
                    # but that cut is unresolved by this local prototype.
                    existing_fields = [n for n in nodes.values() if
                        n['kind'] == 'field' and n.get('leaf') == sink.get('leaf') and n.get('owner') == sink.get('owner')
                        and n['id'] in walk(target['result'])
                        and any(nodes[q]['kind'] == 'observed_q' for q in walk(n['id']))] if sink['kind'] == 'field' else []
                    existing_q = {q for n in existing_fields for q in walk(n['id']) if nodes[q]['kind'] == 'observed_q'}
                    if sink['kind'] == 'observed_q':
                        existing_q.update(q for q in walk(target['result']) if nodes[q]['kind'] == 'observed_q')
                    if existing_q:
                        unknowns.append({'kind': 'existing_observation_cut_unresolved', 'mapped_target': target['ref'],
                                         'a_observers': [nodes[q]['ref'] for q in sorted(existing_q)],
                                         'b_observers': [b_nodes[q]['ref'] for q in sorted(donor_observations & set(donor_walk(point)))],
                                         'reason': 'A matching observed field/value does not establish the same observation phase.'})
                        continue
                    binding = {'a': target['ref'], 'b': donor['ref'], 'a_node': target['result'],
                               'b_node': donor['result'], 'role': 'owner_result', 'api': target['target'],
                               'owner': target['owner'], 'kind': 'proposed_observer_tail_transfer',
                               'unknowns': ['donor_observation_not_executed_on_A', 'runtime_owner_instance_not_established']}
                    bridge = {'from': target['result'], 'to': donor['result'], 'kind': 'proposed_owner_result_binding',
                              'certainty': 'proposed_binding', 'unknowns': binding['unknowns'],
                              'evidence': {'a': target['ref'], 'b': donor['ref']}}
                    first, second = a_to_owner[target['result']] + [bridge] + tail[point], tail[point]
                    bindings.append(binding)
                    uncertainty = sorted({u for relation in first for u in relation['unknowns']})
                    sinks.append({'sink': sink, 'a_root': a_port['ref'], 'b_root': donor['ref'],
                                  'a_role': a_port['role'], 'b_role': 'observer_tail', 'binding': binding,
                                  'a_path': first, 'b_path': second, 'certainty': 'proposed_observation_convergence',
                                  'evidence_level': 'unresolved_dependency' if 'callee_semantics_not_inferred' in uncertainty else
                                                    'may_state_effect' if any(e['certainty'] == 'may_state_effect' for e in first) else
                                                    'resolved_dependency', 'unknowns': uncertainty,
                                  'target_observations': sorted(donor_observations & set(donor_walk(point)))})
    if not bindings:
        unknowns.append({'kind': 'no_concrete_port_mapping',
                         'reason': 'API/constructor owner/role or a structural donor condition was not established.'})
    unique = {_key([s['sink']['id'], s['a_root'], s['b_root'], s['a_role'], s['b_role']]): s for s in sinks}
    sinks = list(unique.values())
    for sink in sinks:
        sink['evidence_class'] = ('proposed_donor_observer' if sink['binding']['kind'] == 'proposed_observer_tail_transfer' else
                                  'bare_uninterpreted_result' if sink['sink']['kind'] == 'result' else
                                  'actual_observed_q' if sink['sink']['kind'] == 'observed_q' else 'source_guard_or_state')
    return {'status': 'convergent' if sinks else 'mapped_without_common_sink' if bindings else 'unknown',
            'bindings': bindings, 'sinks': sinks, 'unknowns': unknowns,
            'resolved_sink_count': sum(s['evidence_level'] == 'resolved_dependency' for s in sinks),
            'unresolved_sink_count': sum(s['evidence_level'] != 'resolved_dependency' for s in sinks),
            'score': max((10 + 20 * (s['evidence_level'] != 'bare_call_result')
                          + 20 * (s['evidence_level'] == 'resolved_dependency') + 10 * bool(s['target_observations'])
                          - 10 * any(e['certainty'] in {'may_state_effect', 'unresolved'} for e in s['a_path'] + s['b_path'])
                          for s in sinks), default=0)}
