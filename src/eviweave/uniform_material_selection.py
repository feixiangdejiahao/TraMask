"""One coverage objective for concrete unary and binary material packages.

The unit of coverage is a source-supported relation at an operation port. A
relation describes available construction material, never executed coverage or
a correct oracle. Relation kinds do not create scoring groups or priorities.
"""

import heapq
import math
import re
from array import array
from collections import defaultdict
from pathlib import PurePosixPath

from .anchors import _parser
from .directed_index import _grammar
from .program_ranking import _terms
from .program_relations import embedded_syntax, program_relations, project_role
from .regions import _decode_literal

FLAG = re.compile(r"--[a-z][a-z0-9-]*")
STRINGS = {'string', 'string_literal', 'interpreted_string_literal', 'raw_string_literal', 'template_string'}


def _freeze(value):
    if isinstance(value, tuple):
        # Structured roles created in memory are already immutable. Archived
        # JSON can still supply lists at any depth in a tuple.
        try:
            hash(value)
        except TypeError:
            return tuple(_freeze(part) for part in value)
        return value
    if isinstance(value, list):
        return tuple(_freeze(part) for part in value)
    return value


def _input_terms(inputs):
    """Index scalar field names and embedded-program markers once per input slot."""
    slots = []
    for slot, value in inputs:
        terms = set()
        pending = [value]
        while pending:
            node = pending.pop()
            if isinstance(node, tuple):
                if node == ('input_program',):
                    terms.add(node)
                pending.extend(node)
            else:
                terms.add(node)
        slots.append((slot, terms))
    return slots


def _calls(value, api):
    return (isinstance(value, tuple) and bool(value) and
            (value[0] == 'call' and len(value) > 1 and value[1] == api
             or any(_calls(child, api) for child in value)))


def _provider_binding(api, target, target_row, provider_ranges, *, consumer=None, provenance=None):
    if consumer is not None:
        return {'root_port': consumer['slot'], 'source_api': api, 'target': target,
                'target_profile': target_row['profile'], 'target_ranges': (tuple(consumer['range']),),
                'provider_ranges': provider_ranges, 'basis': 'local_return_provenance',
                'result_slot': provenance['result_slot'], 'call_context': provenance['call_context']}
    slots = [slot for slot, value in target_row['input_roles'] if _calls(value, api)]
    if len(slots) != 1:
        return None
    return {'root_port': slots[0], 'source_api': api, 'target': target,
            'target_profile': target_row['profile'], 'target_ranges': target_row['operation_ranges'],
            'provider_ranges': provider_ranges, 'basis': 'target_input_recipe'}


def _fact_port(fact, inputs):
    """Name a known input slot; keep ambiguous projection explicitly unknown."""
    if fact[0] == 'field_choice' or fact[0] == 'configuration_choice' and fact[2]:
        key = fact[1] if fact[0] == 'field_choice' else fact[2][-1]
        spellings = {key, repr(key), '"' + str(key) + '"'}
        matching = [slot for slot, terms in inputs if not terms.isdisjoint(spellings)]
    else:
        matching = [slot for slot, terms in inputs if ('input_program',) in terms]
    if len(matching) == 1:
        return matching[0]
    slots = [slot for slot, _ in inputs if slot != 'receiver']
    return slots[0] if len(slots) == 1 else 'input_unresolved'


def _source_fact_ports(row, input_sources):
    """Join fresh slot provenance to each fact's concrete source receipts."""
    literals, relations = defaultdict(set), defaultdict(set)
    for source in input_sources:
        for span in source['literal_ranges']:
            literals[tuple(span)].add(source['slot'])
        for fact, start, end in source['input_relations']:
            relations[project_role(fact), start, end].add(source['slot'])
    owners, bindings, unresolved = defaultdict(set), [], []
    for kind, facts in (('input_relation', row['input_relation_sources']),
                        ('embedded_literal', row['embedded_relation_sources'])):
        for fact, spans in facts:
            witnesses = []
            for start, end in spans:
                slots = (relations[fact, start, end] if kind == 'input_relation'
                         else literals[start, end])
                owners[fact].update(slots)
                witnesses.append({'range': (start, end), 'ports': tuple(sorted(slots))})
            binding = {'fact': fact, 'basis': kind, 'sources': witnesses}
            bindings.append(binding)
            missing = [witness['range'] for witness in witnesses if not witness['ports']]
            if missing or not spans:
                unresolved.append({'fact': fact, 'basis': kind, 'source_ranges': missing,
                    'candidate_literal_ranges': row['source_ranges'] if kind == 'embedded_literal' and not spans else (),
                    'reason': 'fact_source_has_no_input_owner' if spans else 'fact_source_not_located'})
    return owners, bindings, unresolved


def _row_ports(row, fact_owners=None):
    # program_relations already owns the conversion to immutable recipes.
    inputs = row['input_roles']
    ports = defaultdict(set)
    for slot, value in inputs:
        ports[slot].add(('value', value))
    facts = (*row['input_conditions'], *row['embedded_relations'])
    terms = _input_terms(inputs) if facts and fact_owners is None else ()
    for fact in facts:
        slots = ((_fact_port(fact, terms),) if fact_owners is None
                 else fact_owners[fact] or ('input_unresolved',))
        for slot in slots:
            ports[slot].add(('condition', fact))
    for observed in row['observation_roles']:
        ports['result'].add(('observed_by', observed))
    for phase, facts in zip(('before', 'after'), row['receiver_phase']):
        for fact in facts:
            ports['receiver'].add((phase, fact))
    return ports


def _configuration_atom(record):
    return ('configuration_expression', record['field'], record['function'],
            _freeze(record['shape']), _freeze(record['comparisons']),
            tuple((item['position'], item['field'], item['comparison']) for item in record['siblings']))


def _argument_port_atoms(record, flags):
    """Project one owned source record; callers retain its call-range receipt."""
    if record['kind'] == 'typed_argument_alignment':
        yield ('arg' + str(record['data_slot']),
               ('declaration_argument', 'arg' + str(record['type_slot']),
                _freeze(record['alignment']), tuple(record['bases']), tuple(record['class_keywords'])))
    elif record['kind'] == 'cli_arguments':
        arguments = record['arguments']
        starts = [at for at, argument in enumerate(arguments) if argument['literal'] in flags]
        for start in starts:
            flag = arguments[start]['literal']
            stop = next((at for at in range(start + 1, len(arguments))
                         if arguments[at]['literal'] is not None and FLAG.fullmatch(arguments[at]['literal'])), len(arguments))
            yield 'arg' + str(start), ('literal', flag)
            for at in range(start + 1, stop):
                argument = arguments[at]
                yield ('arg' + str(at), ('option_argument', flag, at - start - 1,
                       argument['literal'] if argument['constant'] else argument['expression']))
            for left in range(start + 1, stop):
                for right in range(left + 1, stop):
                    yield ('arg' + str(left), ('argument_identity', 'arg' + str(right),
                           arguments[left]['expression'] == arguments[right]['expression']))
    else:
        raise ValueError(record['kind'])


def _configuration_ports(operations, source_rows, records, public_names, fact_port_binding):
    """Bind field facts to their first consuming operation, including providers.

    An observer may repeat a producer's complete input recipe. Its copy is not
    a second input owner: the recorded operation dependencies distinguish the
    producer from that later observer. Source ranges keep same-named fields in
    unrelated calls separate.
    """
    wanted = public_names | {record['field'] for record in records
                             if record['kind'] == 'configuration_expression'}
    owners = defaultdict(list)
    for api, rows in operations.items():
        for row, source in zip(rows, source_rows[api]):
            source_owners = defaultdict(set)
            terms = None
            if fact_port_binding == 'source':
                for binding in row['receipt']['input_fact_bindings']:
                    for witness in binding['sources']:
                        source_owners[binding['fact'], tuple(witness['range'])].update(witness['ports'])
            for fact, spans in source['input_relation_sources']:
                if fact[0] != 'field_choice' or fact[1] not in wanted:
                    continue
                for span in spans:
                    if fact_port_binding == 'source':
                        ports = source_owners[fact, tuple(span)]
                    else:
                        if terms is None:
                            terms = _input_terms(source['input_roles'])
                        port = _fact_port(fact, terms)
                        ports = () if port == 'input_unresolved' else (port,)
                    for port in sorted(ports):
                        owners[tuple(span)].append((row, source, port, fact))
    selected = {}
    for span, candidates in owners.items():
        first = []
        for row, source, port, fact in candidates:
            dependencies = {tuple(value) for value in source['input_operation_ranges']}
            if any((other['api'], *location) in dependencies
                   for other, _, _, _ in candidates if other is not row
                   for location in other['receipt']['operation_ranges']):
                continue
            first.append((row, port))
            if fact[1] in public_names:
                row['targets'].add(('public_field', fact[1]))
                row['receipt'].setdefault('public_field_sources', []).append({
                    'field': fact[1], 'port': port, 'range': span})
        selected[span] = first
    for record in records:
        if record['kind'] != 'configuration_expression':
            continue
        atom = _configuration_atom(record)
        for row, port in selected.get(tuple(record['range']), ()):
            row['ports'][port].add(atom)
            row['receipt'].setdefault('configuration_sources', []).append(record)


def _literal_option_ports(program, operations, flags):
    """Attach explicit public option literals to their real host argument.

    Ordinary literal values are intentionally abstracted out of old profiles.
    Only programs containing a requested option need this additional parse;
    the tree is visited once, before any concrete pair is considered.
    """
    if not flags or not any(flag in program['text'] for flag in flags):
        return []
    raw = program['text'].encode()
    root = _parser(_grammar(program['path'])).parse(raw).root_node
    if root.has_error:
        return [{'kind': 'public_option_source_parse_error', 'program': program['id']}]
    owners = defaultdict(list)
    for rows in operations.values():
        for row in rows:
            for span in row['receipt']['operation_ranges']:
                owners[tuple(span)].append(row)
    nodes, unresolved = [root], []
    while nodes:
        node = nodes.pop()
        nodes.extend(node.named_children)
        rows = owners.get((node.start_byte, node.end_byte))
        if not rows:
            continue
        arguments = node.child_by_field_name('arguments')
        if arguments is None:
            continue
        for slot, argument in enumerate(child for child in arguments.named_children if child.type != 'comment'):
            parts = [argument]
            while parts:
                part = parts.pop()
                parts.extend(part.named_children)
                if part.type not in STRINGS:
                    continue
                decoded, _, _, reason = _decode_literal(raw, part, PurePosixPath(program['path']).suffix)
                if reason is not None:
                    unresolved.append({'kind': 'public_option_literal_decode', 'program': program['id'],
                                       'range': (part.start_byte, part.end_byte), 'reason': reason})
                    continue
                options = set(FLAG.findall(decoded.decode())) & flags
                for row in rows:
                    for option in sorted(options):
                        row['targets'].add(('public_option', option))
                        row['ports']['arg' + str(slot)].add(('public_option_literal', option))
                        row['receipt'].setdefault('public_option_sources', []).append({
                            'option': option, 'port': 'arg' + str(slot),
                            'range': (part.start_byte, part.end_byte),
                            'argument_range': (argument.start_byte, argument.end_byte)})
    return unresolved


def project_material_ports(programs, analyses, guidance, *, prepared=None, relations=None,
                           lexical_targets=False, fact_port_binding='recipe'):
    """Project each program once, optionally reusing already computed rows.

    ``prepared`` is the first result of ``prepare_program_guidance``;
    ``relations`` is a list of ``program_relations`` results. Supplying either
    avoids repeating relation extraction here. Public option literals absent
    from old profiles receive one separate parse for programs containing them.
    Port facts retain operation profile/range receipts. Unsupported slot
    ownership is retained in ``unresolved_ports`` and receives no score.
    ``fact_port_binding='source'`` requires fresh per-slot literal/fact
    provenance. It joins actual source receipts, including shared inputs, rather
    than guessing from a field spelling or the number of opaque input recipes.
    The default ``recipe`` mode preserves the existing projection algorithm.
    """
    if prepared is not None and relations is not None:
        raise ValueError('Supply prepared rows or relation rows, not both')
    if fact_port_binding not in {'recipe', 'source'}:
        raise ValueError(fact_port_binding)
    if prepared is None and relations is None:
        projections = {}
        relations = [program_relations(program, analysis, projections=projections)
                     for program, analysis in zip(programs, analyses)]
    public_names = set(guidance['api_names']) | set(guidance['operation_contract']['operation_names'])
    flags = set(FLAG.findall(guidance['issue']))
    answer, unresolved, unresolved_ports = [], [], []
    signatures = {}

    for index, (program, analysis) in enumerate(zip(programs, analyses)):
        operations = defaultdict(list)
        source_rows = defaultdict(list)
        if fact_port_binding == 'source':
            # Go return instances already identify their exact helper-call
            # context. Keep those bound sources separate from the static row.
            def return_key(api, span, provenance):
                return (api, tuple(span), provenance['result_slot'], tuple(
                    (tuple(frame['call_range']), frame['result_slot'])
                    for frame in provenance['call_context']))

            return_sources = {return_key(instance['api'], instance['provider_range'], instance):
                              instance['input_sources'] for instance in analysis['local_return_instances']}
        entries = (prepared[index]['operations'] if prepared is not None else relations[index])
        for api, entries_for_api in entries.items():
            expanded = []
            for entry in entries_for_api:
                row = entry['roles'] if prepared is not None else entry
                expanded.append((entry, row))
                expanded.extend((entry, {**row, **instance}) for instance in row['local_return_instances'])
            for entry, row in expanded:
                contextual = 'return_provenance' in row
                source_rows[api].append(row)
                fact_owners = None
                if fact_port_binding == 'source':
                    input_sources = (return_sources[return_key(api, row['operation_ranges'][0], row['return_provenance'])]
                        if contextual else [source for occurrence in row['occurrence_indices']
                            for source in analysis['occurrences'][occurrence]['input_sources']])
                    fact_owners, fact_bindings, ownership_unknown = _source_fact_ports(row, input_sources)
                    if ownership_unknown:
                        unresolved_ports.append({'program': program['id'], 'api': api, 'profile': row['profile'],
                            'facts': sorted({item['fact'] for item in ownership_unknown}, key=repr),
                            'source_ownership': ownership_unknown})
                ports = _row_ports(row, fact_owners)
                missing = ports.pop('input_unresolved', set())
                if missing and fact_port_binding == 'recipe':
                    unresolved_ports.append({'program': program['id'], 'api': api, 'profile': row['profile'],
                                             'facts': sorted(missing, key=repr)})
                ports['invocation'].add(('operation', api))
                direct = (api.rsplit('.', 1)[-1] in public_names
                          or bool(set(row['call_spellings']) & public_names))
                targets = {api} if direct and not contextual else set()
                target_bindings = defaultdict(list)
                if prepared is not None and not contextual:
                    for bridge in entry['target_bridges']:
                        target, basis = bridge['target'], bridge['basis']
                        if basis == 'shared_input_source':
                            continue
                        if basis == 'target_input_recipe':
                            target_row = next(other['roles'] for other in entries[target]
                                              if other['roles']['profile'] == bridge['target_profile'])
                            binding = _provider_binding(api, target, target_row, bridge['provider_ranges'])
                            if binding is None:
                                unresolved_ports.append({'program': program['id'], 'api': api,
                                    'profile': row['profile'], 'target': target,
                                    'reason': 'target_provider_port_unresolved', 'bridge': bridge})
                                continue
                            target_bindings[target].append(binding)
                        elif basis == 'embedded_public_operation':
                            # The existing embedded parser identifies a call
                            # in an input program, not its formal arguments.
                            target_bindings[target].append({'root_port': 'input_program',
                                'source_api': api, 'target': target, 'basis': basis,
                                'literal_ranges': bridge['literal_ranges']})
                        targets.add(target)
                elif not contextual:
                    fact_sources = dict(row['embedded_relation_sources'])
                    for fact in row['embedded_relations']:
                        if fact[0] == 'input_call' and fact[1] in public_names and fact_sources[fact]:
                            target = 'embedded:' + fact[1]
                            targets.add(target)
                            target_bindings[target].append({'root_port': 'input_program',
                                'source_api': api, 'target': target, 'basis': 'embedded_public_operation',
                                'literal_ranges': fact_sources[fact]})
                # Prose can identify an input constraint without naming its
                # helper API. It is a retrieval anchor, not a semantic claim.
                if lexical_targets and not contextual and not targets and (_terms(api) | _terms(repr(row['input_conditions']))
                                    | _terms(repr(row['embedded_relations']))) & guidance['terms']:
                    targets.add(api)
                operations[api].append({'api': api, 'profile': row['profile'],
                    'targets': targets, 'ports': ports, 'target_bindings': target_bindings,
                    'receipt': {'program': program['id'], 'api': api, 'profile': row['profile'],
                                'operation_ranges': row['operation_ranges'],
                                'input_sources': row['input_relation_sources'],
                                'embedded_sources': row['embedded_relation_sources']}})
                if contextual:
                    operations[api][-1]['receipt']['return_provenance'] = row['return_provenance']
                if fact_port_binding == 'source':
                    operations[api][-1]['receipt']['input_fact_bindings'] = fact_bindings

        # A return instance binds only its recorded consumer occurrence. The
        # static producer range alone must never merge different helper calls.
        for api, rows in operations.items():
            for row, source in zip(rows, source_rows[api]):
                if 'return_provenance' not in source:
                    continue
                provenance = source['return_provenance']
                for consumer in provenance['consumers']:
                    target = consumer['api']
                    target_rows = [(other, roles) for other, roles in zip(operations[target], source_rows[target])
                                   if 'return_provenance' not in roles and roles['profile'] == consumer['profile']
                                   and tuple(consumer['range']) in roles['operation_ranges']]
                    for other, roles in target_rows:
                        if target in other['targets']:
                            row['targets'].add(target)
                            row['target_bindings'][target].append(_provider_binding(
                                api, target, roles, tuple((api, *span) for span in source['operation_ranges']),
                                consumer=consumer, provenance=provenance))

        # These records add declaration/argument facts to their actual call.
        # No old opportunity key, level, specificity or minimum arity is read.
        facts = analysis.get('material_source_facts', {'records': [], 'issues': []})
        _configuration_ports(operations, source_rows, facts['records'], public_names, fact_port_binding)
        for record in facts['records']:
            kind = record['kind']
            if kind not in {'typed_argument_alignment', 'cli_arguments'}:
                continue
            call_range = tuple(record['call_range'])
            owners = [row for rows in operations.values() for row in rows
                      if call_range in row['receipt']['operation_ranges']]
            for row in owners:
                for port, atom in _argument_port_atoms(record, flags):
                    row['ports'][port].add(atom)
                    if atom[0] == 'literal':
                        row['targets'].add(('public_option', atom[1]))
                row['receipt'].setdefault('argument_sources', []).append(record)

        option_issues = _literal_option_ports(program, operations, flags)

        # Target dependency bridges are also available without prepared rows.
        # Only a referenced provider call may inherit a public target; shared
        # literals or mere membership in the same program do not establish it.
        if prepared is None:
            for target, rows in operations.items():
                for row, source in zip(rows, source_rows[target]):
                    if 'return_provenance' in source or target not in row['targets']:
                        continue
                    dependencies = set(_freeze(source['input_operation_ranges']))
                    for api, providers in operations.items():
                        for provider in providers:
                            if 'return_provenance' in provider['receipt']:
                                continue
                            if api == target and provider['profile'] == row['profile']:
                                continue
                            if any((api, *span) in dependencies for span in provider['receipt']['operation_ranges']):
                                spans = tuple(sorted((api, *span) for span in provider['receipt']['operation_ranges']
                                                     if (api, *span) in dependencies))
                                binding = _provider_binding(api, target, source, spans)
                                if binding is not None:
                                    provider['targets'].add(target)
                                    provider['target_bindings'][target].append(binding)
                                else:
                                    unresolved_ports.append({'program': program['id'], 'api': api,
                                        'profile': provider['profile'], 'target': target,
                                        'reason': 'target_provider_port_unresolved', 'provider_ranges': spans})

        for rows in operations.values():
            for row in rows:
                if (prepared is not None and prepared[index].get('source_role')
                        == 'static_input_program_template'):
                    # Direct names, fields/options and return providers can also
                    # establish source roots without a prepared bridge. Keep their
                    # facts for B matching; actual consumer rows are merged later.
                    row['targets'].clear()
                    row['target_bindings'].clear()
                    row['receipt']['source_role'] = 'static_input_program_template'
                ports = tuple((slot, tuple(sorted(values, key=repr))) for slot, values in sorted(row['ports'].items()))
                if ports not in signatures:
                    signatures[ports] = len(signatures)
                row['signature'] = signatures[ports]
                row['ports'] = ports
                row['targets'] = tuple(sorted(row['targets'], key=repr))
                row['target_bindings'] = dict(row['target_bindings'])
                row['receipt']['target_port_bindings'] = [binding
                    for bindings in row['target_bindings'].values() for binding in bindings]
        answer.append(dict(operations))
        problems = [*analysis['issues'], *facts['issues'], *option_issues]
        if problems:
            unresolved.append({'program': program['id'], 'issues': problems})
    return {'programs': answer, 'unresolved': unresolved, 'unresolved_ports': unresolved_ports,
            'port_signatures': len(signatures), 'lexical_targets': lexical_targets}


def rank_uniform_materials(programs, agent_indices, pairs, projection, *,
                           pair_relations=None, unary_relations=None, budget=10,
                           a_only_indices=None, port_contrasts=None,
                           relation_unit='atom_pair', local_background_indices=(),
                           pair_frames=None, reverse_transfers=True,
                           coverage_objective='target_balanced', selection_cost='unit',
                           transfer_alignment='carrier', reuse_supplement=True, reuse_agent=True,
                           selection_intents=None, agent_diversity_unit='program',
                           context_scope='all', refine_hosts=False, frame_partition='all', observation_unit='set',
                           target_budget_groups=None, record_contexts=False):
    """Jointly select supplied A+B and eligible (optionally restricted) A-only.

    With record_contexts, recover the directed sources of the selected
    context-pair cells after ranking. Equal contexts can have several sources.

    ``frame_partition='observation'`` keeps the same context-pair cells and
    candidate domain, but divides the existing target budget among recorded
    result-use shapes. Supported string/numeric literal spellings do not
    create separate observation groups; operators and namespace structure stay.
    Unexpanded computed strings keep their original identity and a reason. Local and transferred cells with the same available
    result-use shape share a group; no extra target or scoring-kind credit is
    introduced. Original ports retain their original shares; result-use
    partitions divide only their parent port budget. This is observation
    diversity, not oracle validity.
    ``observation_unit='role'`` attributes one unchanged cell to each recorded
    result-use role available from its endpoints, instead of creating a new
    class for every pair of complete observation sets. The cell is still stored
    once. Each original target/port budget is divided among role classes; one
    cell may support several classes. An empty class is used only when no role
    is recorded. This view requires balanced target coverage.
    ``refine_hosts`` makes one reverse-order coordinate pass after greedy
    selection. The actual selected B programs stay fixed. Each A is replaced
    only when another retained candidate A+B package strictly improves the unchanged
    coverage objective with all other selected packages held fixed. This tests
    greedy host assignment, not a new relation, score, or material budget.
    It currently applies to unit-cost, unique-B selection without lexical or
    A-diversity constraints.

    External relation adapters supply rows ``{target, port, atom, receipt}``
    in mappings indexed by the concrete pair/program index. An adapter must
    name an actual target port; source relation kind is only part of the atom.
    No source-specific ranking or pair truncation happens in this function.

    F(S) = sum_t sqrt(mean_port(|covered(t,port)| / |available(t,port)|)).
    Each target contributes at most one, irrespective of its fact count.
    Bytes and stable endpoint identities break equal marginal-gain ties.
    Evidence atom IDs index the returned ``atom_table``. A ``provider_port``
    table row references its last item as another atom ID, preserving the
    target-input-to-provider-input path without inventing target arguments.
    ``a_only_indices`` restricts unary offers when comparing selectors on an
    identical, externally supplied candidate set.
    ``port_contrasts`` is an experimental representation ablation: ``all``
    compares every same-slot fact, while ``relations`` compares only facts
    of the same relation kind, excluding raw value recipes. Both describe
    alternatives available for a future edit, not simultaneous execution.
    ``relation_unit='port_bundle'`` is a separate representation experiment:
    a port's complete condition set and the remaining port context constitute
    one cell. It does not prove a complete execution path or choose a subset
    of those conditions to transplant. External source adapters are unchanged.
    ``relation_unit='result_frame'`` uses the resulting full port assignment
    as identity, shared by local and transferred offers. Old values, edit
    direction and the changed port do not create additional coverage. It uses
    the existing grouped projection; this is not an execution-equivalence test.
    ``local_background_indices`` is an ablation for result-frame selection:
    supplied local frames start covered, but within-program and cross-program
    edits do not. Source presence is not proof of execution or a correct oracle;
    this option tests the cost of withholding credit for existing syntax.
    ``pair_frames`` supplies complete port rows for an explicit pair's proposed
    edit. They share local result-frame identity; the adapter retains the actual
    edit and source ownership in each row's receipt. For ``context_pair``, each
    frame must retain ``receipt.host`` with the actual A row's program, API,
    profile and operation_ranges. That unique host is compared with the after
    row through the ordinary context-pair identity, only at targets present in
    both rows. The adapter owns target survival; the after row earns no separate
    local credit. This interface supports retained-root context grafts, not a
    reconstruction of roots removed by arbitrary input replacement.
    ``atom_pair`` uses that same explicit host and the existing port transfer
    semantics. It does not create an absent host port or a new scoring group.
    ``relation_unit='context_pair'`` compares two complete same-operation
    contexts instead of identifying a one-port substitution result. A donor's
    other input and observation conditions remain in the comparison identity.
    This represents available material, not an executable combined behavior.
    ``relation_unit='result_and_context'`` retains both resulting port frames
    and available two-context comparisons, in separate coverage groups. The
    existing equal-per-group objective is unchanged; neither view gets a tuned
    weight. This is an experimental selection objective, not a completeness
    guarantee or proof that an edit is executable.
    ``relation_unit='context_delta'`` is an ablation of context-pair identity:
    remove same-slot common facts, then compare the two complete residual rows.
    Whole-row ordering preserves cross-port correspondence. Common conditions
    remain in the source projection and local frames, but do not distinguish
    comparison cells. This grouping is not a claim of behavioral equivalence.
    ``reverse_transfers=False`` tests a fixed Agent host: B supplies conditions
    to A's operation rows, but A's conditions do not earn credit on B's roots.
    Both complete materials, A-local edits and supplied source relations remain.
    ``coverage_objective='cell_count'`` is the validation-use policy for
    these cells and packages. Each distinct cell contributes once. A rare
    target does not receive a separate full unit of normalized credit. This
    also exposes the opposite bias towards targets with many represented cells.
    ``coverage_objective='target_only'`` keeps the equal target budgets but
    counts their cells together instead of averaging each port separately.
    Thus a small source-link port does not get the same whole budget as a
    large group of complete behavior frames merely because of its schema.
    ``selection_cost='source_bytes'`` selects marginal coverage per byte of
    complete primary text and explicit parts. This tests inference-input cost,
    without changing the represented relations or their coverage objective.
    Parts are counted as supplied, including repeated text across endpoints.
    ``transfer_alignment='target'`` tests a stricter same-operation comparison:
    both rows must already own the same task target at the same mapped root
    port. Sharing a host interpreter/formatter API alone does not qualify.
    Explicit cross-operation relations and local material remain available;
    this scoring ablation never deletes a source program or asserts that an
    unqualified pair cannot be composed by another, unmodeled operation.
    ``transfer_alignment='embedded'`` applies that check only when the target
    is inside a carrier's program input. Public flags/fields remain optional
    conditions, and a producer can still supply an outside downstream target
    even if the donor does not itself call that target.
    ``reuse_supplement=False`` tests a material-diversity constraint: an actual
    B program may occur in only one selected package. A may still recur with
    different Bs. The full candidate domain and relation objective are unchanged;
    this does not establish that reusing a donor is semantically redundant.
    ``reuse_agent=False`` separately limits each actual A program to one
    selected package. This tests host diversity under the same budget; it can
    lose useful edits of the same test and is not an equivalence reduction.
    ``agent_diversity_unit='relations'`` applies that limit to the exact set
    of A-local represented cells, grouping history versions with the same
    projected behavior. Original programs remain distinct candidates; these
    cells approximate behavior and do not prove semantic equivalence. Empty
    projections remain separate: missing A-local facts are not equal behavior.
    ``selection_intents`` is a separate lexical baseline, mapping actual Agent
    program indices to issue-matched author-name words. New words take strict
    priority over the unchanged graph objective, once per selected A, never
    once per operation. This is an explicit retrieval priority, not a behavior
    relation, a neutral weight, or a proof that a named scenario was tested.
    ``context_scope='port'`` or ``'role'`` factors context-pair coverage by
    individual slots or by receiver/input/observation roles. Each factor retains
    its whole condition set; all factors share the existing frame budget.
    Cross-factor correspondences remain in the original rows and receipts but
    no longer distinguish coverage cells. This is a lossy selection view,
    never evidence that two full programs are behaviorally equivalent.
    ``target_budget_groups`` optionally maps original targets to shared budget
    identities. Every nonempty target keeps its original cells and port shares;
    targets in one budget group share their parent's unit by an equal mean.
    Grouping changes only the coverage objective, never facts or admission.
    An omitted mapping preserves the original result, including its receipts.
    """
    if observation_unit not in {'set', 'role'}:
        raise ValueError(observation_unit)
    if observation_unit == 'role' and (frame_partition != 'observation' or coverage_objective != 'target_balanced'):
        raise ValueError('Role observation coverage requires observation partitions and balanced target budgets')
    if frame_partition not in {'all', 'observation'}:
        raise ValueError(frame_partition)
    if frame_partition == 'observation' and (relation_unit != 'context_pair' or context_scope != 'all'):
        raise ValueError('Observation partitions require complete context-pair cells')
    if refine_hosts and (reuse_supplement or not reuse_agent or selection_intents is not None
                         or selection_cost != 'unit'):
        raise ValueError('Host refinement requires unique B, reusable A and unit-cost graph coverage')
    pair_relations = {} if pair_relations is None else pair_relations
    unary_relations = {} if unary_relations is None else unary_relations
    pair_frames = {} if pair_frames is None else pair_frames
    unary_indices = agent_indices if a_only_indices is None else a_only_indices
    unary_set = set(unary_indices)
    if local_background_indices and relation_unit != 'result_frame':
        raise ValueError('Local frame background requires result_frame identity')
    if pair_frames and relation_unit not in {'atom_pair', 'result_frame', 'context_pair'}:
        raise ValueError('Complete frame offers require atom_pair, result_frame or context_pair identity')
    if coverage_objective not in {'target_balanced', 'target_only', 'cell_count'}:
        raise ValueError(coverage_objective)
    if target_budget_groups is not None and coverage_objective == 'cell_count':
        raise ValueError('Target budget groups require normalized target coverage')
    if selection_cost not in {'unit', 'source_bytes'}:
        raise ValueError(selection_cost)
    if transfer_alignment not in {'carrier', 'target', 'embedded'}:
        raise ValueError(transfer_alignment)
    if agent_diversity_unit not in {'program', 'relations'}:
        raise ValueError(agent_diversity_unit)
    if record_contexts and (relation_unit != 'context_pair' or context_scope != 'all'):
        raise ValueError('Directed sources require complete context-pair cells')
    if context_scope not in {'all', 'port', 'role'}:
        raise ValueError(context_scope)
    if context_scope != 'all' and relation_unit != 'context_pair':
        raise ValueError('Factored contexts require context_pair')
    # Large recipe trees are hashed once here. Relation products and greedy
    # selection use small integer values; source records remain in projection.
    value_ids, values, rows_by_program = {}, [], []

    def value_id(value):
        value = _freeze(value)
        if value not in value_ids:
            value_ids[value] = len(values)
            values.append(value)
        return value_ids[value]

    def encode_row(row):
        ports = tuple((slot, tuple(value_id(value) for value in atoms))
                      for slot, atoms in row['ports'])
        roots = {target: tuple(sorted({binding['root_port'] for binding in bindings}))
                 for target, bindings in row.get('target_bindings', {}).items()}
        return {**row, 'ports': ports, 'roots': roots}

    for operations in projection['programs']:
        rows_by_program.append({api: [encode_row(row) for row in rows]
                                for api, rows in operations.items()})
    encoded_frames = {}
    for index, rows in pair_frames.items():
        encoded = [encode_row(row) for row in rows]
        for row in encoded:
            row['signature'] = ('frame_offer', row['ports'])
        encoded_frames[index] = encoded
    cells, groups, group_targets, group_ports, atom_receipts = {}, {}, [], [], []
    cell_groups, group_sizes = [], []
    local_cache, transfer_cache, mapped_cache = {}, {}, {}

    def relation_kind(atom):
        value = values[atom]
        while value[0] == 'provider_port':
            value = values[value[-1]]
        if value[0] in {'value', 'operation'}:
            return None
        return value[:1] + (value[1][:1] if isinstance(value[1], tuple) else ())

    def mappings(row, target):
        return row['roots'].get(target, ())

    def mapped(row, target):
        roots = mappings(row, target)
        key = row['signature'], row['api'], roots
        if key not in mapped_cache:
            mapped_cache[key] = {slot: tuple(
                (root, value_id(('provider_port', row['api'], slot, atom)))
                for root in roots for atom in atoms) if roots else tuple((slot, atom) for atom in atoms)
                for slot, atoms in row['ports']}
        return mapped_cache[key]

    def intern(target, port, atom, *, partition=None):
        target, atom = _freeze(target), _freeze(atom)
        key = target, port, atom
        if key not in cells:
            parts = ((None,) if partition is None else partition
                     if observation_unit == 'role' else (partition,))
            owners = []
            for part in parts:
                group = (target, port) if part is None else (target, port, part)
                if group not in groups:
                    groups[group] = len(groups)
                    group_targets.append(target)
                    group_ports.append(port)
                    group_sizes.append(0)
                owner = groups[group]
                group_sizes[owner] += 1
                owners.append(owner)
            cells[key] = len(cell_groups)
            cell_groups.append(tuple(owners))
            atom_receipts.append({'target': target, 'port': port, 'atom': atom})
            if partition is not None:
                atom_receipts[-1]['observation_partition'] = partition
        return cells[key]

    observation_shapes, observation_ids, observation_table = {}, {}, []
    observer_apis, observer_api_issues = {}, []
    observer_string_issues = {}

    def unexpanded_string(kind, expression):
        if kind == 'template_string':
            return '${' in expression
        prefix = re.match(r"(?i)([rubf]*)[\"']", expression)
        return bool(prefix and 'f' in prefix[1].lower() and '{' in expression)

    def observer_api_shape(api):
        if api not in observer_apis:
            syntax = embedded_syntax(api)
            raw_api, cursor, omitted = api.encode(), 0, []
            for _, _, start, stop in syntax['tokens']:
                if raw_api[cursor:start].strip():
                    omitted.append((cursor, start))
                cursor = stop
            if raw_api[cursor:].strip():
                omitted.append((cursor, len(raw_api)))
            issues = [*syntax['issues']]
            for index, (token, kind, start, _) in enumerate(syntax['tokens']):
                if kind != 'string':
                    continue
                expression = token
                if index and syntax['tokens'][index-1][3] == start:
                    previous, previous_kind, _, _ = syntax['tokens'][index-1]
                    if previous_kind == 'identifier' and re.fullmatch('[rRuUbBfF]+', previous):
                        expression = previous + token
                if unexpanded_string('template_string' if token.startswith('`') else 'string', expression):
                    issues.append({'reason': 'computed_string_API_expression_not_expanded', 'expression': expression})
            if omitted:
                issues.append({'reason': 'api_text_not_covered_by_expression_tokens', 'ranges': omitted})
            if issues:
                observer_apis[api] = ('unparsed_api_identity', api)
                observer_api_issues.append({'api': api, 'issues': issues})
            else:
                tokens, depth = [], 0
                for token, kind, _, _ in syntax['tokens']:
                    if token in {')', ']', '}'}:
                        depth -= 1
                    tokens.append((kind,) if depth and kind in {'string', 'number'} else (kind, token))
                    if token in {'(', '[', '{'}:
                        depth += 1
                observer_apis[api] = tuple(tokens)
        return observer_apis[api]

    def observation_shape(value):
        if not isinstance(value, tuple):
            return value
        if len(value) == 2 and value[0] in {'consumer', 'observer_call'}:
            return value[0], observer_api_shape(value[1])
        if (len(value) == 2 and isinstance(value[0], str)
                and value[0] in STRINGS | {'number', 'integer', 'integer_literal', 'int_literal',
                                         'float', 'float_literal'}):
            if value[0] in STRINGS and unexpanded_string(value[0], value[1]):
                observer_string_issues[value[0], value[1]] = {
                    'kind': value[0], 'expression': value[1], 'reason': 'computed_string_observation_not_expanded'}
                return ('unexpanded_string_expression', *value)
            return value[:1]
        return tuple(observation_shape(part) for part in value)

    def observation_id(shape):
        if shape not in observation_ids:
            observation_ids[shape] = len(observation_table)
            observation_table.append(shape)
        return observation_ids[shape]

    def observation_partition(*rows):
        if frame_partition == 'all':
            return None
        projections = set()
        for row in rows:
            observed = tuple(atoms for slot, atoms in row['ports'] if slot == 'result')
            if observed not in observation_shapes:
                shape = tuple(sorted({observation_shape(values[atom])
                    for atoms in observed for atom in atoms}, key=repr))
                observation_shapes[observed] = (tuple(observation_id((role,)) for role in shape)
                    if observation_unit == 'role' else (observation_id(shape),))
            projections.update(observation_shapes[observed])
        if not projections:
            projections.add(observation_id(()))
        return tuple(sorted(projections))

    def context_factors(ports):
        factors = defaultdict(list)
        for slot, atoms in ports:
            if slot == 'invocation' or not atoms:
                continue
            role = ('receiver' if slot == 'receiver' else
                    'observation' if slot == 'result' else 'input')
            factors[slot if context_scope == 'port' else role].append((slot, atoms))
        return {name: tuple(parts) for name, parts in factors.items()}

    def local(row, target):
        key = row['signature'], row['api'], target, mappings(row, target)
        if key not in local_cache:
            mapped_ports = mapped(row, target)
            if context_scope != 'all':
                local_cache[key] = frozenset(intern(target, 'frame',
                    ('context_factor_local', row['api'], mappings(row, target), factor, ports))
                    for factor, ports in context_factors(mapped_ports.items()).items())
                return local_cache[key]
            if relation_unit in {'result_frame', 'context_pair', 'context_delta', 'result_and_context'}:
                ports = tuple((slot, atoms) for slot, atoms in mapped_ports.items()
                              if slot != 'invocation' and atoms)
                local_cache[key] = (frozenset({intern(target, 'frame',
                    ('result_frame', row['api'], mappings(row, target), ports),
                    partition=observation_partition(row))})
                    if ports else frozenset())
                return local_cache[key]
            if relation_unit == 'port_bundle':
                result = set()
                for slot, atoms in mapped_ports.items():
                    if slot == 'invocation':
                        continue
                    context = tuple((other, values) for other, values in mapped_ports.items()
                                    if other not in {'invocation', slot})
                    for root in sorted({root for root, _ in atoms}):
                        result.add(intern(target, root, ('local_port_bundle', row['api'], slot, atoms, context)))
                local_cache[key] = frozenset(result)
                return local_cache[key]
            facts = [fact for facts in mapped_ports.values() for fact in facts]
            result = set()
            for slot, atom in facts:
                if slot == 'invocation':
                    continue
                for context_slot, context in facts:
                    if (slot, atom) != (context_slot, context):
                        result.add(intern(target, slot, (atom, context_slot, context)))
            local_cache[key] = frozenset(result)
        return local_cache[key]

    def transfer(host, donor, target):
        require_target = transfer_alignment == 'target'
        if transfer_alignment == 'embedded':
            bindings = host['target_bindings'].get(target, ())
            require_target = bool(bindings) and all(
                b['basis'] == 'embedded_public_operation' for b in bindings)
        if require_target and (
                target not in donor['targets'] or mappings(host, target) != mappings(donor, target)):
            return frozenset()
        key = host['signature'], donor['signature'], host['api'], target, mappings(host, target)
        if key not in transfer_cache:
            own = dict(host['ports'])
            host_ports = mapped(host, target)
            roots = mappings(host, target)
            result = set()
            if context_scope != 'all':
                left = context_factors(host['ports'])
                right = context_factors(donor['ports'])
                for factor in sorted(left.keys() & right.keys()):
                    if left[factor] == right[factor]:
                        continue
                    contexts = tuple(sorted((left[factor], right[factor])))
                    result.add(intern(target, 'frame',
                        ('context_factor_pair', host['api'], roots, factor, contexts)))
                transfer_cache[key] = frozenset(result)
                return transfer_cache[key]
            if relation_unit in {'context_pair', 'context_delta', 'result_and_context'}:
                left = tuple((slot, atoms) for slot, atoms in host['ports'] if slot != 'invocation')
                right = tuple((slot, atoms) for slot, atoms in donor['ports'] if slot != 'invocation')
                if left != right and set(own) & set(dict(donor['ports'])) - {'invocation'}:
                    if relation_unit == 'context_delta':
                        left_ports, right_ports = dict(left), dict(right)
                        left = tuple((slot, tuple(sorted(set(atoms) - set(right_ports.get(slot, ())))))
                                     for slot, atoms in left)
                        right = tuple((slot, tuple(sorted(set(atoms) - set(left_ports.get(slot, ())))))
                                      for slot, atoms in right)
                    contexts = tuple(sorted((left, right)))
                    port = 'comparison' if relation_unit == 'result_and_context' else 'frame'
                    kind = 'context_delta' if relation_unit == 'context_delta' else 'context_pair'
                    result.add(intern(target, port, (kind, host['api'], roots, contexts),
                        partition=observation_partition(host, donor)))
                if relation_unit in {'context_pair', 'context_delta'}:
                    transfer_cache[key] = frozenset(result)
                    return transfer_cache[key]
            for slot, atoms in donor['ports']:
                if slot == 'invocation' or slot not in own:
                    continue
                if relation_unit in {'port_bundle', 'result_frame', 'result_and_context'}:
                    # The proposed donor set retains its co-occurring facts;
                    # it is not split into all pairs of independent atoms.
                    if set(atoms) == set(own[slot]):
                        continue
                    supplied = tuple((root, value_id(('provider_port', host['api'], slot, atom)))
                                     for root in roots for atom in atoms) if roots else tuple(
                                         (slot, atom) for atom in atoms)
                    context = tuple((other, values) for other, values in host_ports.items()
                                    if other not in {'invocation', slot})
                    if relation_unit in {'result_frame', 'result_and_context'}:
                        after = tuple((other, supplied if other == slot else values)
                                      for other, values in host_ports.items() if other != 'invocation')
                        result.add(intern(target, 'frame', ('result_frame', host['api'], roots, after)))
                        continue
                    for root in roots or (slot,):
                        result.add(intern(target, root, ('transfer_port_bundle', host['api'], slot,
                            host_ports[slot], supplied, context)))
                    continue
                for atom in set(atoms) - set(own[slot]):
                    supplied = [(root, value_id(('provider_port', host['api'], slot, atom))) for root in roots]
                    if not roots:
                        supplied = [(slot, atom)]
                    for context_source_slot, contexts in host_ports.items():
                        if context_source_slot == slot:
                            if port_contrasts is not None:
                                for _, context in contexts:
                                    for target_slot, supplied_atom in supplied:
                                        if port_contrasts == 'relations' and (
                                                relation_kind(supplied_atom) is None or
                                                relation_kind(supplied_atom) != relation_kind(context)):
                                            continue
                                        result.add(intern(target, target_slot,
                                            ('port_alternative', supplied_atom, context)))
                            continue
                        for context_slot, context in contexts:
                            for target_slot, supplied_atom in supplied:
                                result.add(intern(target, target_slot, (supplied_atom, context_slot, context)))
            transfer_cache[key] = frozenset(result)
        return transfer_cache[key]

    program_cells = {}

    def internal_cells(index, compare):
        result = set()
        for rows in rows_by_program[index].values():
            for host in rows:
                for target in host['targets']:
                    result.update(local(host, target))
                    for donor in rows:
                        if donor is not host:
                            result.update(compare(host, donor, target))
        for relation in unary_relations.get(index, ()):
            result.add(intern(relation['target'], relation['port'], ('external', value_id(relation['atom']))))
        return result

    def within(index):
        if index not in program_cells:
            program_cells[index] = frozenset(internal_cells(index, transfer))
        return program_cells[index]

    program_bytes = [len(p['text'].encode()) + sum(
        sum(stop - start for start, stop in part['ranges']) + len(part['ranges']) - 1
        for part in p['parts']) for p in programs]
    candidates, candidate_cells, zero_addition_pairs = [], [], 0
    for a in unary_indices:
        candidates.append({'a': a, 'b': None, 'pair_index': None,
                           'bytes': program_bytes[a]})
        candidate_cells.append(array('I', sorted(within(a))))
    def distinct_transfers(rows):
        # Transfer depends on port signatures and target bindings, not the
        # occurrence. Keep every receipt for later attribution and local cells.
        groups = {}
        for row in rows:
            embedded = tuple(
                target for target, bindings in row.get('target_bindings', {}).items()
                if bindings and all(b['basis'] == 'embedded_public_operation' for b in bindings)
            ) if transfer_alignment == 'embedded' else ()
            key = (row['signature'], tuple(row['targets']), tuple(row['roots'].items()), embedded,
                   row['receipt'].get('source_role') == 'static_input_program_template')
            groups.setdefault(key, row)
        return tuple(groups.values())

    transfer_rows = [{api: distinct_transfers(rows) for api, rows in operations.items()}
                     for operations in rows_by_program]
    # A host without targets can contribute only through a rooted donor in
    # the reverse direction. Index that subset once in original row order.
    donor_targets = [{api: [row for row in rows if row['targets']]
                      for api, rows in operations.items()}
                     for operations in transfer_rows]
    def joint_cells(pair_index, compare):
        pair = pairs[pair_index]
        a, b = pair['a'], pair['b']
        result = set()
        for api in pair['common']:
            left, right = transfer_rows[a][api], transfer_rows[b][api]
            for host in left:
                # A file read by a checker supplies that checker's input,
                # not native calls inside the file. B may still supply a
                # static code template to a genuine A operation.
                if host['receipt'].get('source_role') == 'static_input_program_template':
                    continue
                donors = right if host['targets'] else donor_targets[b][api] if reverse_transfers else ()
                for donor in donors:
                    for target in host['targets']:
                        result.update(compare(host, donor, target))
                    if reverse_transfers:
                        for target in donor['targets']:
                            result.update(compare(donor, host, target))
        for relation in pair_relations.get(pair_index, ()):
            result.add(intern(relation['target'], relation['port'], ('external', value_id(relation['atom']))))
        for frame in encoded_frames.get(pair_index, ()):
            if relation_unit in {'atom_pair', 'context_pair'}:
                receipt = frame['receipt']['host']
                hosts = [row for row in rows_by_program[a][frame['api']]
                         if row['api'] == receipt['api'] and row['profile'] == receipt['profile']
                         and row['receipt']['program'] == receipt['program']
                         and _freeze(row['receipt']['operation_ranges']) == _freeze(receipt['operation_ranges'])]
                if len(hosts) != 1:
                    raise ValueError('Context frame must identify exactly one host row of pair A')
                host, = hosts
                for target in frame['targets']:
                    if target in host['targets']:
                        result.update(compare(host, frame, target))
            else:
                for target in frame['targets']:
                    result.update(local(frame, target))
        return result

    for pair_index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        # B contributes through a bound transfer/source edge. Its unrelated
        # standalone behavior does not improve this A-hosted offer.
        existing = within(a)
        result = joint_cells(pair_index, transfer)
        # An A-only offer has these same cells at no greater cost. Before A is
        # selected it wins the tie; afterwards this pair has zero marginal
        # gain. This proof does not apply to general equal-mask pairs, whose
        # reversed endpoint sets can block different later offers.
        if a in unary_set and result <= existing and pair['bytes'] >= program_bytes[a]:
            zero_addition_pairs += 1
            continue
        candidates.append({'a': a, 'b': b, 'pair_index': pair_index, 'bytes': pair['bytes']})
        candidate_cells.append(array('I', sorted(existing | result)))

    background_cells = {cell for index in local_background_indices
                        for rows in rows_by_program[index].values() for row in rows
                        for target in row['targets'] for cell in local(row, target)}
    ports_per_target, partitions_per_port = defaultdict(set), defaultdict(int)
    target_sizes = defaultdict(int)
    for group, target in enumerate(group_targets):
        port = group_ports[group]
        ports_per_target[target].add(port)
        partitions_per_port[target, port] += 1
        target_sizes[target] += group_sizes[group]
    target_ports = {target: len(ports) for target, ports in ports_per_target.items()}
    budget_targets = {target: target if target_budget_groups is None else
                      _freeze(target_budget_groups.get(target, ('target', target)))
                      for target in target_ports}
    budget_members = defaultdict(int)
    for target in target_ports:
        budget_members[budget_targets[target]] += 1

    def budget_target(group):
        return budget_targets[group_targets[group]]

    def contribution(group, amount):
        target = group_targets[group]
        if coverage_objective == 'target_only':
            value = amount / target_sizes[target]
        else:
            value = (amount / group_sizes[group] / partitions_per_port[target, group_ports[group]]
                     / target_ports[target])
        return value if target_budget_groups is None else value / budget_members[budget_targets[target]]
    covered, covered_count = bytearray(len(cell_groups)), 0
    target_coverage = defaultdict(float)
    for cell in background_cells:
        covered[cell] = 1
        for group in cell_groups[cell]:
            target = budget_target(group)
            target_coverage[target] += contribution(group, 1)
    background_objective = (len(background_cells) if coverage_objective == 'cell_count' else
                            sum(math.sqrt(value) for value in target_coverage.values()))

    def marginal(index):
        if coverage_objective == 'cell_count':
            return sum(not covered[cell] for cell in candidate_cells[index]), {}
        increments = defaultdict(int)
        for cell in candidate_cells[index]:
            if not covered[cell]:
                for group in cell_groups[cell]:
                    increments[group] += 1
        target_added = defaultdict(float)
        for group, amount in increments.items():
            target = budget_target(group)
            target_added[target] += contribution(group, amount)
        gain = sum(math.sqrt(target_coverage[target] + amount) - math.sqrt(target_coverage[target])
                   for target, amount in target_added.items())
        return gain, target_added

    def tie(index):
        candidate = candidates[index]
        return candidate['bytes'], programs[candidate['a']]['id'], (
            '' if candidate['b'] is None else programs[candidate['b']]['id']), index

    if selection_cost == 'source_bytes':
        costs = [program_bytes[c['a']] + (0 if c['b'] is None else program_bytes[c['b']])
                 for c in candidates]
    else:
        costs = [1] * len(candidates)
    covered_intents = set()
    intents = {} if selection_intents is None else selection_intents

    def new_intents(index):
        return set(intents.get(candidates[index]['a'], ())) - covered_intents

    def priority(index, gain):
        return (-len(new_intents(index)), -gain / costs[index], *tie(index))

    heap = [priority(i, marginal(i)[0]) for i in range(len(candidates))]
    heapq.heapify(heap)
    selected, evidence, selected_endpoints, selected_supplements = [], [], set(), set()
    selected_agents = set()
    agent_classes = {a: within(a) if agent_diversity_unit == 'relations' and within(a) else a
                     for a in {candidate['a'] for candidate in candidates}}
    def append_selected(index, added_intents):
        nonlocal covered_count
        candidate = candidates[index]
        endpoints = frozenset((candidate['a'],) if candidate['b'] is None else (candidate['a'], candidate['b']))
        gain, target_added = marginal(index)
        new_cells = [cell for cell in candidate_cells[index] if not covered[cell]]
        selected.append({**candidate, 'marginal_gain': gain})
        if selection_intents is not None:
            selected[-1]['new_name_intents'] = tuple(sorted(added_intents))
        if selection_cost == 'source_bytes':
            selected[-1].update(source_bytes=costs[index], marginal_gain_per_byte=gain / costs[index])
        support = {'A': programs[candidate['a']]['id'],
                   'B': None if candidate['b'] is None else programs[candidate['b']]['id'],
                   'pair_index': candidate['pair_index'], 'new_relation_count': len(new_cells),
                   'new_relations': [atom_receipts[cell] for cell in sorted(new_cells)],
                   'source_profiles': [{'program': programs[p]['id'], 'rows': [row['receipt']
                       for rows in rows_by_program[p].values() for row in rows if row['targets']]}
                       for p in sorted(endpoints)],
                   'external_relations': list(pair_relations.get(candidate['pair_index'], ())) if candidate['b'] is not None else [],
                   'frame_offers': [row['receipt'] for row in pair_frames.get(candidate['pair_index'], ())],
                   'unary_external_relations': [relation for p in sorted(endpoints)
                                                for relation in unary_relations.get(p, ())]}
        evidence.append(support)
        for cell in new_cells:
            covered[cell] = 1
        covered_count += len(new_cells)
        for target, amount in target_added.items():
            target_coverage[target] += amount

    selected_indices = []
    while heap and len(selected) < budget:
        *_, index = heapq.heappop(heap)
        candidate = candidates[index]
        endpoints = frozenset((candidate['a'],) if candidate['b'] is None else (candidate['a'], candidate['b']))
        if endpoints in selected_endpoints:
            continue
        if not reuse_supplement and candidate['b'] in selected_supplements:
            continue
        if not reuse_agent and agent_classes[candidate['a']] in selected_agents:
            continue
        gain, _ = marginal(index)
        ordering = priority(index, gain)
        if heap and ordering > heap[0]:
            heapq.heappush(heap, ordering)
            continue
        added_intents = new_intents(index)
        if gain == 0 and not added_intents:
            break
        covered_intents.update(added_intents)
        selected_endpoints.add(endpoints)
        selected_agents.add(agent_classes[candidate['a']])
        if candidate['b'] is not None:
            selected_supplements.add(candidate['b'])
        selected_indices.append(index)
        append_selected(index, added_intents)
    host_reassignments = []
    if refine_hosts:
        by_supplement = defaultdict(list)
        for index, candidate in enumerate(candidates):
            by_supplement[candidate['b']].append(index)

        def reset_coverage(indices):
            nonlocal covered, covered_count, target_coverage
            covered = bytearray(len(cell_groups))
            for cell in background_cells:
                covered[cell] = 1
            for index in indices:
                for cell in candidate_cells[index]:
                    covered[cell] = 1
            counts = defaultdict(int)
            for cell, present in enumerate(covered):
                if present:
                    for group in cell_groups[cell]:
                        counts[group] += 1
            target_coverage = defaultdict(float)
            for group, amount in sorted(counts.items()):
                target_coverage[budget_target(group)] += contribution(group, amount)
            covered_count = sum(covered) - len(background_cells)

        # Fix donor identity and the order inherited from greedy selection.
        for position in reversed(range(len(selected_indices))):
            previous = selected_indices[position]
            others = selected_indices[:position] + selected_indices[position + 1:]
            reset_coverage(others)
            occupied = {frozenset((candidates[i]['a'],) if candidates[i]['b'] is None
                        else (candidates[i]['a'], candidates[i]['b'])) for i in others}
            best, best_gain = previous, marginal(previous)[0]
            previous_gain = best_gain
            for index in by_supplement[candidates[previous]['b']]:
                candidate = candidates[index]
                endpoints = frozenset((candidate['a'],) if candidate['b'] is None
                                      else (candidate['a'], candidate['b']))
                if endpoints in occupied:
                    continue
                gain = marginal(index)[0]
                if gain > best_gain or gain == best_gain and best != previous and tie(index) < tie(best):
                    best, best_gain = index, gain
            if best != previous:
                selected_indices[position] = best
                host_reassignments.append({'position': position, 'before': candidates[previous],
                    'after': candidates[best], 'leave_one_out_gain_before': previous_gain,
                    'leave_one_out_gain_after': best_gain})
        # Evidence describes the actual final output, in its emitted order.
        reset_coverage([])
        selected, evidence = [], []
        for index in selected_indices:
            append_selected(index, set())

    def context_sources(choice, support):
        # Replay only selected rows through the same cached transfer function.
        # Attaching locations inside transfer_cache would conflate equal
        # signatures from different programs or different calls.
        index = choice['pair_index']
        frames = {id(row): i for i, row in enumerate(encoded_frames.get(index, ()))}
        wanted = {cells[c['target'], c['port'], c['atom']]: i
                  for i, c in enumerate(support['new_relations']) if c['atom'][0] == 'context_pair'}
        sources, references, groups = [], {}, {}

        def location(row):
            key = id(row)
            if key not in references:
                references[key] = len(sources)
                if key in frames:
                    sources.append({'frame_offer': frames[key]})
                else:
                    sources.append(row['receipt'])
            return references[key]

        def capture(host, donor, target):
            matched = transfer(host, donor, target)
            for cell in matched:
                if cell not in wanted:
                    continue
                # Within a program all eligible rows of the same signature
                # match the same opposing group. A graft has one exact host.
                h, d = location(host), location(donor)
                key = (cell, host['receipt']['program'], host['signature'],
                       donor['receipt'].get('program'), donor['signature'], frames.get(id(donor)))
                if key not in groups:
                    _, api, roots, (left, right) = atom_receipts[cell]['atom']
                    first, second = dict(left), dict(right)
                    own = tuple(item for item in host['ports'] if item[0] != 'invocation')
                    groups[key] = {'relation_index': wanted[cell], 'host_side': (left, right).index(own),
                                   'operation': api, 'target': target, 'ports': roots,
                                   'varies': sorted(k for k in first.keys() | second.keys()
                                                    if first.get(k) != second.get(k)),
                                   'hosts': set(), 'donors': set()}
                groups[key]['hosts'].add(h)
                groups[key]['donors'].add(d)
            return matched

        if wanted:
            internal_cells(choice['a'], capture)
            if index is not None:
                joint_cells(index, capture)
            if {key[0] for key in groups} != wanted.keys():
                raise ValueError('Selected context pair has no source in its package')
        return {'sources': sources, 'contrasts': [
            {**g, 'hosts': sorted(g['hosts']), 'donors': sorted(g['donors'])} for g in groups.values()]}

    if record_contexts:
        for choice, support in zip(selected, evidence, strict=True):
            support['context_witnesses'] = context_sources(choice, support)

    objective = (sum(covered) if coverage_objective == 'cell_count' else
                 sum(math.sqrt(value) for value in target_coverage.values()))
    return {'choices': selected, 'evidence': evidence, 'atom_table': values,
            'observation_table': observation_table,
            'summary': {'candidate_packages': len(candidates),
                        'candidate_AB': len(candidates) - len(unary_indices),
                        'supplied_AB_domain': len(pairs), 'zero_addition_AB': zero_addition_pairs,
                        'candidate_A_only': len(unary_indices), 'selected_packages': len(selected),
                        'targets': len(target_ports), 'target_ports': sum(target_ports.values()),
                        **({} if target_budget_groups is None else
                           {'target_budget_groups': len(budget_members)}),
                        'relation_groups': len(groups),
                        'relation_cells': len(cells), 'covered_relation_cells': covered_count,
                        'background_relation_cells': len(background_cells),
                        'explicit_frame_offers': sum(map(len, pair_frames.values())),
                        'unresolved_input_ports': len(projection.get('unresolved_ports', [])),
                        'lexical_targets': projection.get('lexical_targets', False),
                        'objective': objective,
                        'objective_gain': objective - background_objective,
                        'selection_cost': selection_cost,
                        'transfer_alignment': transfer_alignment,
                        'reuse_supplement': reuse_supplement,
                        'reuse_agent': reuse_agent,
                        'refine_hosts': refine_hosts,
                        'host_reassignments': host_reassignments,
                        'agent_diversity_unit': agent_diversity_unit,
                        'context_scope': context_scope,
                        'frame_partition': frame_partition,
                        'observation_unit': observation_unit,
                        'unresolved_observer_API_shapes': observer_api_issues,
                        'unresolved_observer_string_shapes': list(observer_string_issues.values()),
                        'name_intent_priority': selection_intents is not None,
                        'covered_name_intents': tuple(sorted(covered_intents)),
                        'policy': {'cell_count': 'maximum_relation_cell_coverage',
                                   'target_only': 'uniform_target_concave_coverage',
                                   'target_balanced': 'uniform_target_port_concave_coverage'}[coverage_objective]},
            'unresolved': projection['unresolved']}
