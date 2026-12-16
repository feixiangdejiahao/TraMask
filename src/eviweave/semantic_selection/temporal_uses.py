"""Static Python call, awaited call, and value-read sequences for the research arm."""

from collections import defaultdict
from pathlib import PurePosixPath

from eviweave.behavior import BehaviorIndex
from eviweave.evidence import SourceGraph
from eviweave.material_behavior import original_coordinates


def _statement_precedes(graph, first, second):
    """Order a preceding sibling before a later statement or its owned body."""
    if first['scope'] != second['scope'] or first['statement'] == second['statement']:
        return False
    earlier = graph.nodes[first['statement']]['ast']
    later = graph.nodes[second['statement']]['ast']
    while later.parent is not None and later.parent != earlier.parent:
        later = later.parent
    return later.parent is not None and earlier.end_byte <= later.start_byte


def _awaited_operand(graph, operation):
    statement = graph.nodes[operation['statement']]['ast']
    if statement.type != 'expression_statement':
        return None
    value = statement.named_children[0]
    if value.type == 'assignment':
        value = value.child_by_field_name('right')
    if (value is not None and value.type == 'await'
            and [value.start_byte, value.end_byte] == operation['expression_range']):
        return operation['arguments'][0]['range']
    return None


def _site(operation, span):
    return {'name': operation['name'], 'kind': operation['kind'], 'range': tuple(span),
            'statement': operation['statement'], 'guards': operation['guards'],
            'frames': operation['frames']}


def _literal_settings(graph, operation):
    start, end = operation['expression_range']
    call = graph.nodes[operation['statement']]['ast'].descendant_for_byte_range(start, end - 1)
    arguments = call.child_by_field_name('arguments')
    settings = []
    for index, argument in enumerate(arguments.named_children):
        name, value = str(index), argument
        if argument.type == 'keyword_argument':
            name = argument.child_by_field_name('name').text.decode()
            value = argument.child_by_field_name('value')
        if value.type in {'true', 'false', 'none'}:
            settings.append((name, value.type))
    return tuple(settings)


def temporal_uses(graph, *, include_unawaited=False, close_at_next_call=False):
    """Join Python source facts without attributing runtime events to source sites.

    ``graph`` is the original UTF-8 SourceGraph. Each range addresses its bytes.
    The supported order is separate statements in one activation, with an
    explicit direct-call await statement or assignment before the read. A wait
    in an enclosing preceding statement may precede a read in a nested body.
    A wait confined to an earlier branch does not order a read outside it.
    The fingerprint omits locations and local binding identities. The receipts
    keep those bindings and retain guards and frames for downstream inspection.
    """
    if PurePosixPath(graph.source['path']).suffix != '.py':
        raise ValueError('Temporal use projection supports Python sources')
    if graph.issues:
        return {'uses': [], 'unresolved': list(graph.issues)}

    behavior = graph.behavior_index or BehaviorIndex(graph)
    async_scopes = {scope['id'] for scope in graph.scopes if scope['kind'] == 'function'
                    and any(child.type == 'async' for child in scope['ast'].children)}
    operations = [op for op in behavior.operations if op['scope'] in async_scopes
                  and op['reachability'] == 'reachable_within_frame']
    calls = {tuple(op['expression_range']): op for op in operations if op['kind'] == 'call'}
    callees = {tuple(op['callee']['range']) for op in calls.values() if op['callee'] is not None}
    result_identities = {d['id']: d['value_identity'] for d in behavior.definitions
                         if d['value_kind'] == 'call_result' and d['value_identity'] is not None}
    by_receiver, by_result, waits = defaultdict(list), {}, defaultdict(list)
    for call in calls.values():
        receiver = call['receiver']
        if receiver is not None and receiver['value_identity'] is not None:
            by_receiver[receiver['value_identity']].append(call)
        for definition in call['result']['definitions']:
            if definition in result_identities:
                by_result[result_identities[definition]] = call

    unresolved = []
    for op in operations:
        if op['kind'] != 'await':
            continue
        operand = _awaited_operand(graph, op)
        call = calls.get(tuple(operand)) if operand is not None else None
        if call is None:
            unresolved.append({'reason': 'direct_awaited_call_not_established',
                               'range': tuple(op['expression_range'])})
            continue
        waits[op['scope']].append((op, call))

    uses, settings = [], {}
    for observer in operations:
        if observer['scope'] not in waits and not include_unawaited:
            continue
        reads = []
        span = tuple(observer['expression_range'])
        if observer['kind'] in {'member_read', 'subscript_read'} and span not in callees:
            receiver = observer['receiver']['value_identity']
            reads.extend((call, 'receiver', receiver, span) for call in by_receiver.get(receiver, ()))
            if receiver in by_result:
                reads.append((by_result[receiver], 'result', receiver, span))
        if observer['kind'] in {'assert', 'return', 'call'}:
            reads.extend((by_result[value], 'result', value, tuple(read['range']))
                         for port in observer['arguments'] for read in port['reads']
                         if (value := read['value_identity']) in by_result)
        preceding = [(wait, call) for wait, call in waits[observer['scope']]
                     if _statement_precedes(graph, wait, observer)]
        for action, relation, identity, read_span in reads:
            if not _statement_precedes(graph, action, observer):
                continue
            receiver = action['receiver']
            if close_at_next_call and receiver is not None and any(
                _statement_precedes(graph, action, following)
                and _statement_precedes(graph, following, observer)
                for following in by_receiver[receiver['value_identity']]
            ):
                continue
            sequence = sorted(((wait, call) for wait, call in preceding
                               if _statement_precedes(graph, action, wait)),
                              key=lambda item: item[0]['expression_range'])
            if not sequence and not include_unawaited:
                continue
            key = action['id']
            if key not in settings:
                settings[key] = _literal_settings(graph, action)
            loop = any(frame['kind'] == 'loop' for frame in observer['frames'])
            uses.append({
                'fingerprint': ('call_before_await_before_read', action['name'], relation,
                                tuple(call['name'] for _, call in sequence),
                                observer['kind'], observer['name'], loop),
                'source': graph.source['id'], 'execution': 'static',
                'value_identity': identity,
                'action': dict(_site(action, action['expression_range']), settings=settings[key]),
                'awaits': [dict(_site(call, call['expression_range']),
                                await_range=tuple(wait['expression_range'])) for wait, call in sequence],
                'read': dict(_site(observer, read_span), consumer_range=span),
            })
    return {'uses': uses, 'unresolved': unresolved}


def owned(program, span):
    return any(a <= span[0] < span[1] <= b for a, b in program["ranges"])


def source_profiles(programs, projection, sources):
    cached, profiles = {}, []
    for i, program in enumerate(programs):
        operations = projection["programs"][i]
        result = defaultdict(list)
        profiles.append(result)
        if not program["path"].endswith(".py") or not operations:
            continue
        primary = program["source"]
        use_map = defaultdict(list)
        if "async" in program["text"] and primary in sources:
            if primary not in cached:
                source = sources[primary]
                graph = SourceGraph({"id": primary, "path": source["path"], "raw": source["text"].encode()})
                cached[primary] = temporal_uses(graph, include_unawaited=True, close_at_next_call=True)["uses"]
            for use in cached[primary]:
                action = use["action"]["range"]
                if (owned(program, action) and owned(program, use["read"]["consumer_range"])
                        and all(owned(program, wait["await_range"]) for wait in use["awaits"])):
                    use_map[action].append(use)
        for api, rows in operations.items():
            for row in rows:
                uses = []
                for span in row["receipt"]["operation_ranges"]:
                    coordinates = original_coordinates(program["ranges"], span)
                    if coordinates["status"] == "one_original_interval":
                        uses.extend(use_map[tuple(coordinates["source_ranges"][0])])
                if uses and row["targets"]:
                    result[api].append((row, uses))
    return profiles


def phase_relations(programs, pairs, projection, sources):
    profiles = source_profiles(programs, projection, sources)
    relations = defaultdict(list)
    for index, pair in enumerate(pairs):
        emitted = set()
        for host, donor in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            for api in pair["common"]:
                for a, uses in profiles[host].get(api, ()):
                    for b, other in profiles[donor].get(api, ()):
                        reads = defaultdict(list)
                        for use in other:
                            key = use["fingerprint"]
                            reads[key[2], key[4], key[5]].append(use)
                        for use in uses:
                            key = use["fingerprint"]
                            if not use["awaits"] or not use["action"]["settings"]:
                                continue
                            for peer in reads[key[2], key[4], key[5]]:
                                left, right = use["action"]["settings"], peer["action"]["settings"]
                                kept, previous = tuple(dict.fromkeys(key[3])), tuple(dict.fromkeys(peer["fingerprint"][3]))
                                if left == right or not set(previous) < set(kept):
                                    continue
                                atom = ("phase_contrast", api, key[2], key[4:], left, right, kept, previous)
                                for target in sorted(set(a["targets"]).intersection(b["targets"]), key=repr):
                                    if (target, atom) in emitted:
                                        continue
                                    emitted.add((target, atom))
                                    relations[index].append({
                                        "target": target, "port": "result", "atom": atom,
                                        "receipt": {"host": a["receipt"], "observation": use,
                                                    "other_call": b["receipt"], "other_observation": peer},
                                    })
    return relations
