"""Consumer grafts at exact nested cuts in existing A+B candidates.

An immediate value edge requires equality with a recorded input expression.
Recursive input recipes supply task association only, never direct data flow.
This first version retains A's existing nested observation and does not infer
an assignment/alias edge. The output describes construction material, not a
type-correct edit, an executed path, or a historical expected-value oracle.
"""

import ast
from collections import defaultdict, deque

from .program_relations import project_role


def _freeze(value):
    return tuple(_freeze(part) for part in value) if isinstance(value, (list, tuple)) else value


def _key(occurrence):
    return occurrence['api'], *occurrence['range']


def _call(api, inputs):
    return 'call_context', api, tuple(inputs)


def _owned_recipe(value, owner, scope):
    """Keep recipe-local binding IDs in their actual source namespace.

    Definitions are numbered independently by each profile traversal. A
    fragment from B must not capture A's equally numbered definition. Free
    references lack a resolved declaration, so even their scope identity is
    retained instead of claiming cross-program alpha equivalence.
    """
    if not isinstance(value, tuple):
        return value
    binding = (len(value) == 3 and value[0] == 'definition' or
               len(value) == 2 and value[0] in {'definition_ref', 'parameter', 'value'})
    if binding and type(value[1]) is int:
        return (value[0], (owner, value[1]),
                *(_owned_recipe(part, owner, scope) for part in value[2:]))
    if value and value[0] == 'unresolved_reference':
        return value[0], scope, value[1]
    return tuple(_owned_recipe(part, owner, scope) for part in value)


def project_consumer_continuations(programs, analyses, projection, pairs):
    """Return ``pair_relations`` accepted by ``rank_uniform_materials``.

Only the supplied pair's common operations are cut. A donor consumer must
take that exact donor call as an entire argument/receiver/callable expression;
the host observation must similarly take the host call. One result graft and,
for two unary calls, one explicit wrapper-removal proposal are possible.
Deleting a unary call is an edit proposal, not an identity/equivalence rule.

    The cell is the resulting whole observer recipe. Removed donor inputs and
    edit direction do not create additional cells. Binding identities retain
    their source namespaces; this is not a claim of alpha equivalence.
Every receipt retains its concrete cut, source ranges, and target support.
Target support may traverse exact occurrence-level recursive recipe links;
the receipt labels them ``recursive_recipe`` and makes no direct-flow claim.
"""
    if projection['lexical_targets']:
        raise ValueError('Consumer continuations require source-backed public targets')

    prepared, recipe_cache = [], {}
    unresolved, unknown_keys = [], set()

    def unknown(program_index, occurrence, reason):
        key = program_index, _key(occurrence), reason
        if key not in unknown_keys:
            unknown_keys.add(key)
            unresolved.append({'program': programs[program_index]['id'],
                               'api': occurrence['api'], 'range': occurrence['range'],
                               'scope': occurrence['scope'], 'reason': reason})

    for program_index, (analysis, operations) in enumerate(zip(analyses, projection['programs'], strict=True)):
        occurrences = analysis['occurrences']
        by_key = {_key(occurrence): index for index, occurrence in enumerate(occurrences)}
        by_api, owners, roots = defaultdict(list), defaultdict(list), defaultdict(set)
        for index, occurrence in enumerate(occurrences):
            api, profile = occurrence['api'], occurrence['profile']
            by_api[api].append(index)
            for expression in occurrence['input_expressions']:
                owners[_freeze(occurrence['scope']), tuple(expression['range'])].append((index, expression['slot']))
            for row in operations[api]:
                if (row['profile'] != profile or
                        tuple(occurrence['range']) not in {tuple(span) for span in row['receipt']['operation_ranges']} or
                        'return_provenance' in row['receipt']):
                    continue
                # Provider rows can inherit targets through upstream bridges.
                # Only the target's own call/field/option occurrence is a root.
                inherited = {_freeze(target) for target in row['target_bindings']}
                source = analysis['operation_sources'][api][profile]
                owned_fields = {tuple(source['input_relations'][number][1:])
                                for number in occurrence['source_indices'].get('input_relations', ())}
                owned_arguments = {tuple(expression['range']) for expression in occurrence['input_expressions']
                                   if expression['slot'].startswith('arg')}
                for target in map(_freeze, row['targets']):
                    if target in inherited:
                        continue
                    if target == api:
                        roots[index].add(target)
                    elif isinstance(target, tuple) and target[0] == 'public_field':
                        if any(record['field'] == target[1] and tuple(record['range']) in owned_fields
                               for record in row['receipt'].get('public_field_sources', ())):
                            roots[index].add(target)
                    elif isinstance(target, tuple) and target[0] == 'public_option':
                        if any(record['option'] == target[1] and tuple(record['argument_range']) in owned_arguments
                               for record in row['receipt'].get('public_option_sources', ())):
                            roots[index].add(target)

        nested = {}
        dependencies = {}
        for index, occurrence in enumerate(occurrences):
            observations = {(tuple(record['range']), _freeze(record['scope']))
                            for record in occurrence['observations'] if record['basis'] == 'nested_syntax'}
            nested[index] = [(consumer, slot) for consumer, slot in
                             owners[_freeze(occurrence['scope']), tuple(occurrence['range'])]
                             if (tuple(occurrences[consumer]['range']), _freeze(occurrences[consumer]['scope']))
                             in observations]
            dependencies[index] = [(source['slot'], by_key[tuple(provider)])
                                   for source in occurrence['input_sources']
                                   for provider in source['operation_ranges']
                                   if tuple(provider) in by_key]
        prepared.append({'occurrences': occurrences, 'by_api': by_api, 'inputs': {},
                         'roots': roots, 'nested': nested, 'dependencies': dependencies,
                         'support_cache': {}, 'unary_cache': {}})

    def recipe(program_index, index):
        occurrence = prepared[program_index]['occurrences'][index]
        representation = analyses[program_index]['operations'][occurrence['api']][occurrence['profile']][0][0]
        if representation not in recipe_cache:
            recipe_cache[representation] = project_role(ast.literal_eval(representation))
        return recipe_cache[representation]

    def inputs(program_index, index):
        data = prepared[program_index]
        if index not in data['inputs']:
            occurrence = data['occurrences'][index]
            recipe_owner = (programs[program_index]['id'], occurrence['api'], occurrence['profile'],
                            tuple(occurrence['range']))
            scope_owner = (programs[program_index]['id'], _freeze(occurrence['scope']))
            data['inputs'][index] = _owned_recipe(recipe(program_index, index), recipe_owner, scope_owner)
        return data['inputs'][index]

    def support(program_index, host, mode, observer):
        data = prepared[program_index]
        cache_key = host, mode, observer
        if cache_key in data['support_cache']:
            return data['support_cache'][cache_key]
        occurrences = data['occurrences']
        pending = deque()
        # The observer remains in both proposals. Its input edge is exact.
        pending.append((observer, (), 'retained_observer'))
        if mode == 'result_continuation':
            pending.append((host, (), 'retained_producer'))
        else:
            for slot, provider in data['dependencies'][host]:
                if slot == 'arg0':
                    pending.append((provider, ({'basis': 'recursive_recipe',
                        'consumer': _key(occurrences[host]), 'slot': slot,
                        'provider': _key(occurrences[provider])},), 'supplied_argument'))
        answer, visited = {}, set()
        while pending:
            index, path, origin = pending.popleft()
            if index in visited:
                continue
            visited.add(index)
            occurrence = occurrences[index]
            for target in sorted(data['roots'][index], key=repr):
                if target not in answer:
                    answer[target] = {'target': target, 'root': _key(occurrence),
                                      'root_scope': occurrence['scope'], 'origin': origin,
                                      'basis': ('recursive_recipe' if any(edge['basis'] == 'recursive_recipe' for edge in path)
                                                else 'nested_expression' if path else 'retained_target_occurrence'),
                                      'path': path, 'execution': 'not_proven'}
            # Do not reuse the observer's old removed input as target support.
            # Its only retained downstream relation is another exact nesting.
            if origin == 'retained_observer':
                for parent, slot in data['nested'][index]:
                    pending.append((parent, (*path, {'basis': 'nested_expression',
                        'producer': _key(occurrence), 'consumer': _key(occurrences[parent]),
                        'slot': slot},), origin))
                continue
            for slot, provider in data['dependencies'][index]:
                pending.append((provider, (*path, {'basis': 'recursive_recipe',
                    'consumer': _key(occurrence), 'slot': slot,
                    'provider': _key(occurrences[provider])}), origin))
        data['support_cache'][cache_key] = answer
        return answer

    def unary(program_index, index):
        data = prepared[program_index]
        if index in data['unary_cache']:
            return data['unary_cache'][index]
        values = recipe(program_index, index)
        slots = [slot for slot, _ in values if slot.startswith('arg')]
        if slots != ['arg0']:
            data['unary_cache'][index] = False
            return False
        value = dict(values)['arg0']
        # These grammar nodes are not standalone value expressions. Their
        # syntactic arity does not establish a single replaceable operand.
        data['unary_cache'][index] = not (isinstance(value, tuple) and value and value[0] in {
            'keyword_argument', 'spread_element', 'list_splat', 'dictionary_splat',
            'variadic_argument', 'variadic_parameter', 'macro_opaque_input'})
        return data['unary_cache'][index]

    pair_relations, proposals = {}, 0
    for pair_index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        left, right = prepared[a], prepared[b]
        offers = {}
        for api in pair['common']:
            for host in left['by_api'][api]:
                host_occurrence = left['occurrences'][host]
                observers = left['nested'][host]
                if not observers:
                    unknown(a, host_occurrence, 'host_observer_not_direct_nested')
                    continue
                for donor in right['by_api'][api]:
                    donor_occurrence = right['occurrences'][donor]
                    consumers = right['nested'][donor]
                    if not consumers:
                        unknown(b, donor_occurrence, 'donor_consumer_not_direct_nested')
                        continue
                    modes = ['result_continuation']
                    if unary(a, host) and unary(b, donor):
                        modes.append('unary_wrapper_elision')
                    for observer, observer_slot in observers:
                        for mode in modes:
                            targets = support(a, host, mode, observer)
                            if not targets:
                                unknown(a, host_occurrence, 'target_support_unresolved:' + mode)
                                continue
                            for consumer, consumer_slot in consumers:
                                # Grafting C's result into A's observer needs an
                                # existing use of C's result in B. A terminal
                                # print/check call alone does not supply that.
                                if not right['nested'][consumer]:
                                    unknown(b, right['occurrences'][consumer], 'consumer_result_use_not_direct_nested')
                                    continue
                                supplied = (_call(api, inputs(a, host)) if mode == 'result_continuation'
                                            else dict(inputs(a, host))['arg0'])
                                donor_context = _call(right['occurrences'][consumer]['api'],
                                    [(slot, supplied if slot == consumer_slot else value)
                                     for slot, value in inputs(b, consumer)])
                                observer_context = _call(left['occurrences'][observer]['api'],
                                    [(slot, donor_context if slot == observer_slot else value)
                                     for slot, value in inputs(a, observer)])
                                atom = 'consumer_continuation', observer_context
                                expressions = {expression['slot']: expression['range']
                                               for expression in host_occurrence['input_expressions']}
                                plan = {'A': programs[a]['id'], 'B': programs[b]['id'], 'mode': mode,
                                    'common_operation': api,
                                    'host_cut': _key(host_occurrence), 'donor_cut': _key(donor_occurrence),
                                    'supplier': {'range': (host_occurrence['range'] if mode == 'result_continuation'
                                                          else expressions['arg0']),
                                                 'slot': 'result' if mode == 'result_continuation' else 'arg0'},
                                    'consumer': {'call': _key(right['occurrences'][consumer]), 'slot': consumer_slot,
                                                 'input_range': donor_occurrence['range'], 'basis': 'nested_expression'},
                                    'consumer_result_uses': [
                                        {'call': _key(right['occurrences'][next_consumer]), 'slot': next_slot,
                                         'basis': 'nested_expression'}
                                        for next_consumer, next_slot in right['nested'][consumer]],
                                    'observer': {'call': _key(left['occurrences'][observer]), 'slot': observer_slot,
                                                 'input_range': host_occurrence['range'], 'basis': 'nested_expression'},
                                    'proposed_binding': 'replace_donor_cut_with_host_supplier',
                                    'type_compatibility': 'not_proven'}
                                for target, target_support in targets.items():
                                    key = target, atom
                                    if key not in offers:
                                        offers[key] = {'target': target, 'port': 'consumer', 'atom': atom,
                                                       'receipt': {'basis': 'complete_nested_graft', 'plans': []}}
                                    offers[key]['receipt']['plans'].append({**plan, 'target_support': target_support})
                                    proposals += 1
        if offers:
            pair_relations[pair_index] = list(offers.values())
    return {'pair_relations': pair_relations, 'unresolved': unresolved,
            'summary': {'supplied_pairs': len(pairs), 'pairs_with_continuations': len(pair_relations),
                        'relation_cells': sum(len(rows) for rows in pair_relations.values()),
                        'source_plans': proposals, 'unresolved_occurrences': len(unresolved)}}
