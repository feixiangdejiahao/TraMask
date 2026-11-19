"""Public requirement retrieval on concrete, source-attributed material offers.

The three controls share a fixed A/optional-B domain. The witness arm takes its
words from one rooted call and its recorded input/observation sources, or one
existing source adapter. It never accumulates credit for repeated port atoms.
These are static material-retrieval witnesses, not executable test plans.
"""
from array import array
from collections import Counter, defaultdict
import hashlib
import heapq
import math
import re
from time import perf_counter

from .program_ranking import _terms, public_guidance
from .program_search import program_profile
from .task_contract import public_contract
from .uniform_material_selection import _argument_port_atoms, _configuration_atom


IDENTIFIER = re.compile(r'[A-Za-z_$][A-Za-z_0-9$]*')
BULLET = re.compile(r'^(\s*)(?:[-*+] |\d+[.)] )(.*)$')
HEADING = re.compile(r'^\s{0,3}(#{1,6})\s+(.*)$')


def _freeze(value):
    return tuple(_freeze(item) for item in value) if isinstance(value, (list, tuple)) else value


def _sentences(text, offset):
    """Keep inline/fenced code intact while splitting ordinary prose."""
    start, at, code = 0, 0, 0
    while at < len(text):
        if text[at] == '`':
            stop = at
            while stop < len(text) and text[stop] == '`':
                stop += 1
            count = stop - at
            if not code:
                code = count
            elif code == count:
                code = 0
            at = stop
            continue
        if not code and text[at] in '.!?;' and (at + 1 == len(text) or text[at + 1].isspace()):
            if text[start:at + 1].strip():
                yield text[start:at + 1], [offset + start, offset + at + 1]
            start = at + 1
        at += 1
    if text[start:].strip():
        yield text[start:], [offset + start, offset + len(text)]


def scoped_requirements(issue):
    """Read Markdown scopes once; headings are context, never leaf queries.

    A standalone colon line is a section heading. Nested bullets inherit their
    actual parent bullet. This deliberately does not infer semantic roles from
    conjunctions, negation, synonyms, or unmarked prose.
    """
    headings, parents, rows = [], [], []
    block, fence, offset = None, None, 0

    def flush():
        nonlocal block
        if block is not None:
            text = issue[block['start']:block['end']]
            if not text.rstrip().endswith(':'):
                for sentence, location in _sentences(text, block['start']):
                    if _terms(sentence):
                        rows.append({'body': sentence.strip(), 'range': location,
                                     'scope': block['scope']})
        block = None

    for line in issue.splitlines(keepends=True):
        stripped = line.strip()
        marker = re.match(r'^(`{3,}|~{3,})', stripped)
        if marker:
            if fence is None:
                fence = marker[1]
            elif stripped.startswith(fence):
                fence = None
            if block is None:
                block = {'start': offset, 'end': offset + len(line),
                         'scope': [row for _, row in headings] + [row for _, row in parents]}
            else:
                block['end'] = offset + len(line)
            offset += len(line)
            continue
        if fence is not None:
            block['end'] = offset + len(line)
            offset += len(line)
            continue
        heading, bullet = HEADING.match(line), BULLET.match(line)
        if not stripped:
            flush()
        elif heading or (not bullet and stripped.endswith(':')):
            flush()
            level = len(heading[1]) if heading else 7
            text = heading[2].strip() if heading else stripped[:-1]
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, {'text': text, 'range': [offset, offset + len(line)]}))
            parents.clear()
        elif bullet:
            flush()
            indent = len(bullet[1].expandtabs(4))
            while parents and parents[-1][0] >= indent:
                parents.pop()
            start = offset + bullet.start(2)
            scope = [row for _, row in headings] + [row for _, row in parents]
            block = {'start': start, 'end': offset + len(line), 'scope': scope}
            parents.append((indent, {'text': bullet[2].strip(),
                                      'range': [start, offset + len(line)]}))
        else:
            if block is None:
                if line == line.lstrip():
                    parents.clear()
                block = {'start': offset, 'end': offset + len(line),
                         'scope': [row for _, row in headings] + [row for _, row in parents]}
            else:
                block['end'] = offset + len(line)
        offset += len(line)
    flush()
    return rows


def _target_names(target):
    if isinstance(target, tuple):
        return {str(target[-1])}
    return set(IDENTIFIER.findall(target))


def _spelled_interface(raw, span):
    text = raw[slice(*span)].decode()
    if '(' not in text:
        return set()
    spelling = text.split('(', 1)[0].strip()
    names = set(IDENTIFIER.findall(spelling))
    if re.fullmatch(r'[A-Za-z_$][A-Za-z_0-9$]*(?:(?:\.|::)[A-Za-z_$][A-Za-z_0-9$]*)*', spelling):
        names.add(spelling)
    return names


def _occurrence_material(entry, occurrence, sources, consumers):
    """Restrict grouped port facts and inherited roots to one source occurrence.

    Values/observations/phases define the profile itself. Additional literals,
    configuration facts and provider bridges are profile unions and therefore
    need their own source attribution before they can belong to this call.
    """
    location = tuple(occurrence['range'])
    indices = occurrence['source_indices']
    literals = {tuple(sources['literals'][i]) for i in indices.get('literals', ())}
    inputs = {tuple(sources['input_relations'][i][1:3]) for i in indices.get('input_relations', ())}
    receipt = entry['receipt']
    facts = {_freeze(fact) for name, owned in [('input_sources', inputs), ('embedded_sources', literals)]
             for fact, spans in receipt[name] if owned.intersection(map(tuple, spans))}
    options = [row for row in receipt.get('public_option_sources', ())
               if location[0] <= row['range'][0] < row['range'][1] <= location[1]]
    fields = [row for row in receipt.get('public_field_sources', ()) if tuple(row['range']) in inputs]
    configurations = [row for row in receipt.get('configuration_sources', ()) if tuple(row['range']) in inputs]
    arguments = [row for row in receipt.get('argument_sources', ()) if tuple(row['call_range']) == location]
    additional = defaultdict(set)
    for row in options:
        additional[row['port']].add(('public_option_literal', row['option']))
    for row in configurations:
        atom = _configuration_atom(row)
        # Its original port has already been resolved by the projection.
        for port, atoms in entry['ports']:
            if atom in map(_freeze, atoms):
                additional[port].add(atom)
    cli = []
    flags = {target[1] for target in entry['targets'] if not isinstance(target, str) and target[0] == 'public_option'}
    for row in arguments:
        for port, atom in _argument_port_atoms(row, flags):
            additional[port].add(atom)
        if row['kind'] == 'cli_arguments':
            cli.append(row['arguments'])
    ports = {}
    for port, atoms in entry['ports']:
        if port == 'invocation':
            continue
        supported = set()
        for value in atoms:
            atom = _freeze(value)
            kind = atom[0]
            if (kind in {'value', 'observed_by', 'before', 'after'}
                    or kind == 'condition' and atom[1] in facts or atom in additional[port]):
                supported.add(atom)
            elif kind not in {'condition', 'public_option_literal', 'configuration_expression',
                              'declaration_argument', 'literal', 'option_argument', 'argument_identity'}:
                raise ValueError(kind)
        if supported:
            ports[port] = frozenset(supported)

    bindings = []
    for binding in receipt['target_port_bindings']:
        basis = binding['basis']
        if basis == 'embedded_public_operation':
            owned = sorted(literals.intersection(map(tuple, binding['literal_ranges'])))
            if owned:
                bindings.append({**binding, 'literal_ranges': owned})
        elif basis == 'target_input_recipe':
            provider = (entry['api'], *location)
            if provider not in map(tuple, binding['provider_ranges']):
                continue
            owned = []
            for span in binding['target_ranges']:
                consumer = consumers[binding['target'], *span]
                if any(source['slot'] == binding['root_port']
                       and provider in map(tuple, source['operation_ranges']) for source in consumer['input_sources']):
                    owned.append(tuple(span))
            if owned:
                bindings.append({**binding, 'target_ranges': owned, 'provider_ranges': [provider]})
        else:
            raise ValueError(basis)
    targets = set()
    for value in entry['targets']:
        target = _freeze(value)
        if target == entry['api']:
            targets.add(target)
        elif any(_freeze(binding['target']) == target for binding in bindings):
            targets.add(target)
        elif isinstance(target, tuple) and target[0] == 'public_option':
            for row in options:
                if row['option'] == target[1]:
                    targets.add(target)
                    bindings.append({'target': target, 'basis': 'public_option_literal',
                                     'root_port': row['port'], 'literal_ranges': [tuple(row['range'])]})
            for values in cli:
                for position, argument in enumerate(values):
                    if argument['literal'] == target[1]:
                        targets.add(target)
                        bindings.append({'target': target, 'basis': 'cli_arguments',
                                         'root_port': 'arg' + str(position), 'call_range': location})
        elif isinstance(target, tuple) and target[0] == 'public_field':
            for row in fields:
                if row['field'] == target[1]:
                    targets.add(target)
                    bindings.append({'target': target, 'basis': 'public_field_source',
                                     'root_port': row['port'], 'source_ranges': [tuple(row['range'])]})
    return tuple(sorted(targets, key=repr)), ports, bindings


class RequirementMaterials:
    """One task's immutable text masks and recorded occurrence witnesses."""

    def __init__(self, programs, projection, sources, public, pair_relations):
        started = perf_counter()
        self.programs, self.projection, self.sources = programs, projection, sources
        self.identities = {program['id']: index for index, program in enumerate(programs)}
        self.unresolved = []
        targets = {_freeze(target) for operations in projection['programs']
                   for rows in operations.values() for row in rows for target in row['targets']}
        targets.update(_freeze(row['target']) for rows in pair_relations.values() for row in rows)
        names = set().union(*(_target_names(target) for target in targets)) if targets else set()
        interface_names = set()
        for program, operations in zip(programs, projection['programs'], strict=True):
            raw = program['text'].encode()
            for api, rows in operations.items():
                interface_names.add(api)
                interface_names.update(IDENTIFIER.findall(api))
                for row in rows:
                    for location in row['receipt']['operation_ranges']:
                        interface_names.update(_spelled_interface(raw, location))
                    for slot, atoms in row['ports']:
                        if slot == 'result':
                            for atom in atoms:
                                if atom[0] == 'observed_by' and atom[1][0] in {'consumer', 'observer_call', 'macro_observer'}:
                                    interface_names.update(IDENTIFIER.findall(atom[1][1]))
        scoped = []
        for original, row in enumerate(scoped_requirements(public['issue'])):
            context = '\n'.join([*(item['text'] for item in row['scope']), row['body']])
            contract = public_contract(context, public['patch'])
            entries = sorted({mention['name'] for mention in contract['operations']} & names)
            # A prose word that happens to name some API in the material pool
            # is not an interface requirement. Reuse the public-contract
            # parser's explicit operation mentions for these hard constraints.
            scope_names = sorted({mention['spelling'] for scope in row['scope']
                for mention in public_contract(scope['text'], public['patch'])['operations']} & interface_names)
            for entry in entries or [None]:
                scoped.append({**row, 'original': original, 'entry': entry,
                    'scope_names': scope_names, 'weight': 1 / max(1, len(entries)),
                    'terms': sorted(_terms(row['body']))})
        clauses = [{'body': row['text'], 'scope': [], 'entry': None, 'scope_names': [],
                    'weight': 1.0, 'terms': sorted(row['terms'])}
                   for row in public_guidance(public['issue'], '')['clauses']]
        self.queries = {'clause_union': clauses, 'scoped_union': scoped, 'scoped_witness': scoped}
        vocabulary = sorted({term for rows in self.queries.values() for row in rows for term in row['terms']})
        self.vocabulary = {word: index for index, word in enumerate(vocabulary)}
        self.documents, self.document_sizes, frequency = [], [], Counter()
        self.material_ranges = []
        for program in programs:
            fragments = [program['text']]
            ranges = [(program['source'], tuple(span)) for span in program['ranges']]
            for part in program['parts']:
                raw = sources[part['source']]['text'].encode()
                fragments.extend(raw[start:end].decode() for start, end in part['ranges'])
                ranges.extend((part['source'], tuple(span)) for span in part['ranges'])
            self.material_ranges.append(ranges)
            text = '\n'.join(fragments)
            terms = _terms(text)
            frequency.update(terms & self.vocabulary.keys())
            self.documents.append(self.mask(terms))
            self.document_sizes.append(len(text.encode()))
        self.weights = [math.log1p((len(programs) + 0.5) / (frequency[word] + 0.5))
                        for word in vocabulary]
        self.query_masks = {mode: [(self.mask(row['terms']),
            sum(self.weights[self.vocabulary[word]] for word in row['terms'])) for row in rows]
            for mode, rows in self.queries.items()}
        self.rows, self.by_program, self.by_profile = [], [], []
        self.span_masks, self.score_cache = {}, {}
        parse_started = perf_counter()
        for index, (program, projected) in enumerate(zip(programs, projection['programs'], strict=True)):
            analysis = program_profile(program, collect_material_facts=program['agent_eligible'])
            raw = program['text'].encode()
            occurrences = defaultdict(list)
            consumers = {}
            for occurrence in analysis['occurrences']:
                occurrences[occurrence['api'], occurrence['profile']].append(occurrence)
                consumers[occurrence['api'], *occurrence['range']] = occurrence
            grouped, profiles = defaultdict(list), defaultdict(list)
            for api, entries in projected.items():
                for entry in entries:
                    profile = entry['profile']
                    if 'return_provenance' in entry['receipt']:
                        self.unresolved.append({'program': program['id'], 'api': api, 'profile': profile,
                            'reason': 'contextual_return_projection_not_expanded_in_requirement_pilot'})
                        continue
                    original_sources = analysis['operation_sources'][api][profile]
                    assert {tuple(span) for span in entry['receipt']['operation_ranges']} == set(original_sources['calls'])
                    for occurrence in occurrences[api, profile]:
                        targets, ports, bindings = _occurrence_material(entry, occurrence, original_sources, consumers)
                        spans = {tuple(occurrence['range'])}
                        for kind in ['literals', 'scalar_literals', 'input_calls', 'input_relations']:
                            for position in occurrence['source_indices'].get(kind, ()):
                                source = original_sources[kind][position]
                                spans.add(tuple(source if kind in {'literals', 'scalar_literals'} else source[1:3]))
                        observations = occurrence['observations']
                        spans.update(tuple(row['range']) for row in observations)
                        interfaces = set(IDENTIFIER.findall(api))
                        interfaces.add(api)
                        interfaces.update(_spelled_interface(raw, occurrence['range']))
                        for observed in observations:
                            interfaces.update(_spelled_interface(raw, observed['range']))
                        for slot, atoms in ports.items():
                            if slot == 'result':
                                for atom in atoms:
                                    if atom[0] == 'observed_by' and atom[1][0] in {'consumer', 'observer_call', 'macro_observer'}:
                                        interfaces.update(IDENTIFIER.findall(atom[1][1]))
                        descriptor = {'program': index, 'api': api, 'profile': profile,
                            'targets': targets, 'ports': ports,
                            'mask': self.span_mask(index, spans), 'interfaces': frozenset(interfaces),
                            'spans': sorted(spans), 'occurrence': occurrence,
                            'target_bindings': bindings}
                        identity = len(self.rows)
                        self.rows.append(descriptor)
                        grouped[api].append(identity)
                        profiles[api, profile].append(identity)
            self.by_program.append(dict(grouped))
            self.by_profile.append(dict(profiles))
            if analysis['issues']:
                self.unresolved.append({'program': program['id'], 'analysis_issues': analysis['issues']})
        self.program_targets = [{target for ids in rows.values() for identity in ids
                                 for target in self.rows[identity]['targets']} for rows in self.by_program]
        self.program_interfaces = [frozenset().union(*(self.rows[i]['interfaces'] for ids in rows.values() for i in ids))
                                   for rows in self.by_program]
        self.local_cache, self.external_cache = {}, {}
        self.timings = {'text_and_queries_seconds': parse_started - started,
                        'source_occurrence_extraction_seconds': perf_counter() - parse_started}

    def mask(self, words):
        mask = 0
        for word in words:
            if word in self.vocabulary:
                mask |= 1 << self.vocabulary[word]
        return mask

    def span_mask(self, program, spans):
        spans = tuple(sorted(set(spans)))
        key = program, spans
        if key not in self.span_masks:
            raw = self.programs[program]['text'].encode()
            self.span_masks[key] = self.mask(_terms('\n'.join(raw[start:end].decode() for start, end in spans)))
        return self.span_masks[key]

    def _weighted(self, mask):
        value = 0.0
        while mask:
            bit = mask & -mask
            value += self.weights[bit.bit_length() - 1]
            mask ^= bit
        return value

    def scores(self, mode, mask, targets=(), interfaces=frozenset()):
        key = mode, mask, frozenset(targets), interfaces
        if key not in self.score_cache:
            names = set().union(*(_target_names(target) for target in targets)) if targets else set()
            values = []
            for query, (required, total) in zip(self.queries[mode], self.query_masks[mode], strict=True):
                score = self._weighted(mask & required) / total if total else 0.0
                if query['entry'] is not None and query['entry'] not in names:
                    score = 0.0
                if query['scope_names']:
                    score = min(score, len(set(query['scope_names']) & interfaces) / len(query['scope_names']))
                values.append(score)
            self.score_cache[key] = tuple(values)
        return self.score_cache[key]

    def local(self, program):
        if program not in self.local_cache:
            result = []
            for identities in self.by_program[program].values():
                for identity in identities:
                    row = self.rows[identity]
                    for target in row['targets']:
                        ports = tuple(row['ports']) or ('invocation',)
                        for port in ports:
                            result.append({'kind': 'rooted_occurrence', 'target': target, 'port': port,
                                'rows': (identity,), 'mask': row['mask'], 'interfaces': row['interfaces']})
            self.local_cache[program] = result
        return self.local_cache[program]

    def transfer(self, a, b, api):
        seen = set()
        for left in self.by_program[a].get(api, ()):
            host = self.rows[left]
            if not host['targets']:
                continue
            for right in self.by_program[b].get(api, ()):
                donor = self.rows[right]
                for port in sorted(host['ports'].keys() & donor['ports'].keys()):
                    if donor['ports'][port] == host['ports'][port] and donor['mask'] == host['mask']:
                        continue
                    for target in host['targets']:
                        mask = host['mask'] | donor['mask']
                        interfaces = host['interfaces'] | donor['interfaces']
                        signature = target, port, mask, interfaces
                        if signature in seen:
                            continue
                        seen.add(signature)
                        yield {'kind': 'same_operation_port_offer', 'target': target, 'port': port,
                            'rows': (left, right), 'mask': mask, 'interfaces': interfaces,
                            'certainty': 'Recorded input cones and observations; proposed rebinding, not proven port-local transplantation.'}

    def external(self, a, b, relation):
        """Read only source spans supplied by this actual adapter's endpoints."""
        kind, receipt = relation['atom'][0], relation['receipt']
        refs, row_ids, interfaces, missing = [], [], set(), []

        def original(index, source, span):
            start, end = span
            if any(owner == source and left <= start < end <= right
                   for owner, (left, right) in self.material_ranges[index]):
                refs.append({'program': index, 'source': source, 'range': tuple(span)})
            else:
                missing.append({'program': self.programs[index]['id'], 'source': source,
                                'range': span, 'reason': 'adapter_span_outside_actual_material'})

        def source_ref(index, row):
            original(index, row['source'], row['range'])

        if kind == 'state_read_write':
            material = receipt['material']
            interfaces.update([material['target_configuration'], material['donor_configuration']])
            for index, label in [(a, 'A_inputs'), (b, 'B_inputs')]:
                for item in material[label]:
                    row_ids.extend(self.by_profile[index].get((item['api'], item['profile']), ()))
        elif kind == 'source_caller':
            source_ref(a, receipt['A_call'])
            source_ref(b, receipt['B_call'])
            for path in receipt['caller_path']:
                original(b, path['caller']['source'], path['caller']['range'])
                interfaces.add(path['caller']['name'])
            interfaces.add(receipt['shared_definition']['name'])
        elif kind == 'source_definition':
            refs.append({'program': a, 'closed_range': tuple(receipt['call_range'])})
            original(b, self.programs[b]['source'], receipt['definition_range'])
            interfaces.update(IDENTIFIER.findall(receipt['definition_api']))
        elif kind == 'shared_state_argument':
            for label, field in [('provider', 'mutation'), ('consumer', 'target')]:
                index = self.identities[receipt[label]]
                assert index in (a, b)
                refs.append({'program': index, 'closed_range': tuple(receipt[field]['range'])})
        elif kind == 'state_guard_observation':
            for index, fields in [(a, ['A_write', 'A_observation']),
                                  (b, ['registration', 'B_guard', 'B_production'])]:
                for field in fields:
                    for item in receipt[field]:
                        source_ref(index, item)
                        if 'interface' in item:
                            interfaces.update(IDENTIFIER.findall(item['interface']))
            source_ref(b, receipt['callback'])
        elif kind == 'source_input_candidate':
            return None, 'rust_adapter_route_and_fact_tables_absent_from_capture'
        else:
            raise ValueError(kind)
        mask = 0
        for identity in set(row_ids):
            mask |= self.rows[identity]['mask']
            interfaces.update(self.rows[identity]['interfaces'])
        for ref in refs:
            if 'closed_range' in ref:
                mask |= self.span_mask(ref['program'], [ref['closed_range']])
            else:
                raw = self.sources[ref['source']]['text'].encode()
                mask |= self.mask(_terms(raw[slice(*ref['range'])].decode()))
        if missing:
            self.unresolved.extend(missing)
        if not refs and not row_ids:
            return None, 'source_adapter_has_no_material_span'
        return {'kind': kind, 'target': _freeze(relation['target']), 'port': relation['port'],
                'mask': mask, 'interfaces': frozenset(interfaces), 'rows': tuple(sorted(set(row_ids))),
                'source_refs': refs, 'relation': relation,
                'certainty': 'Existing adapter attribution; execution and complete observer binding not established.'}, None

    def offers(self, a, b, pair, relations):
        yield from self.local(a)
        if b is not None:
            for api in pair['common']:
                yield from self.transfer(a, b, api)
                yield from self.transfer(b, a, api)
            for number, relation in enumerate(relations):
                key = a, b, number
                if key not in self.external_cache:
                    offer, reason = self.external(a, b, relation)
                    self.external_cache[key] = offer
                    if reason:
                        self.unresolved.append({'A': self.programs[a]['id'], 'B': self.programs[b]['id'],
                            'kind': relation['atom'][0], 'reason': reason, 'relation_index': number})
                offer = self.external_cache[key]
                if offer is not None:
                    yield offer

    def evidence(self, offer):
        result = {key: value for key, value in offer.items() if key not in {'mask', 'interfaces', 'rows'}}
        result['interfaces'] = sorted(offer['interfaces'])
        result['source_rows'] = []
        for identity in offer['rows']:
            row = self.rows[identity]
            program = self.programs[row['program']]
            raw = program['text'].encode()
            result['source_rows'].append({'program': program['id'], 'api': row['api'],
                'profile': row['profile'], 'occurrence': row['occurrence'],
                'target_bindings': row['target_bindings'],
                'sources': [{'range': span, 'text': raw[slice(*span)].decode(),
                             'coordinate': 'closed_program_utf8'} for span in row['spans']]})
        return result


def select_requirement_materials(material, agents, pairs, pair_relations, *, budget=10):
    """Compare the three fixed retrieval objectives on the complete domain."""
    started = perf_counter()
    candidates = [{'a': a, 'b': None, 'pair_index': None} for a in agents]
    candidates.extend({'a': pair['a'], 'b': pair['b'], 'pair_index': index} for index, pair in enumerate(pairs))
    matrices = {mode: [] for mode in material.queries}
    offers_count = 0
    for candidate in candidates:
        a, b, number = candidate['a'], candidate['b'], candidate['pair_index']
        mask = material.documents[a] | (material.documents[b] if b is not None else 0)
        targets = material.program_targets[a] | (material.program_targets[b] if b is not None else set())
        interfaces = material.program_interfaces[a] | (material.program_interfaces[b] if b is not None else frozenset())
        for mode in ['clause_union', 'scoped_union']:
            matrices[mode].append(array('d', material.scores(mode, mask, targets, interfaces)))
        best = [0.0] * len(material.queries['scoped_witness'])
        seen = set()
        for offer in material.offers(a, b, None if number is None else pairs[number],
                                     () if number is None else pair_relations.get(number, ())):
            signature = offer['mask'], offer['target'], offer['interfaces']
            if signature in seen:
                continue
            seen.add(signature)
            offers_count += 1
            values = material.scores('scoped_witness', offer['mask'], (offer['target'],), offer['interfaces'])
            best = [max(old, new) for old, new in zip(best, values, strict=True)]
        matrices['scoped_witness'].append(array('d', best))
    scored = perf_counter()
    results = {}
    for mode, matrix in matrices.items():
        queries = material.queries[mode]
        weights = [query['weight'] for query in queries]
        covered = [0.0] * len(queries)

        def gain(index):
            return sum(weight * max(0, score - old) for weight, score, old in
                       zip(weights, matrix[index], covered, strict=True))

        def tie(index):
            row = candidates[index]
            a, b = row['a'], row['b']
            return (material.document_sizes[a] + (material.document_sizes[b] if b is not None else 0),
                    material.programs[a]['id'], '' if b is None else material.programs[b]['id'], index)

        heap = [(-gain(index), *tie(index)) for index in range(len(candidates))]
        heapq.heapify(heap)
        selected, endpoints = [], set()
        while heap and len(selected) < budget:
            *_, index = heapq.heappop(heap)
            row = candidates[index]
            key = frozenset([row['a']] if row['b'] is None else [row['a'], row['b']])
            if key in endpoints:
                continue
            marginal = gain(index)
            if heap and (-marginal, *tie(index)) > heap[0]:
                heapq.heappush(heap, (-marginal, *tie(index)))
                continue
            if marginal <= 0:
                break
            improved = [q for q, (score, old) in enumerate(zip(matrix[index], covered, strict=True)) if score > old]
            witnesses = {}
            if mode == 'scoped_witness':
                a, b, number = row['a'], row['b'], row['pair_index']
                for offer in material.offers(a, b, None if number is None else pairs[number],
                                             () if number is None else pair_relations.get(number, ())):
                    values = material.scores(mode, offer['mask'], (offer['target'],), offer['interfaces'])
                    for q in improved:
                        if q not in witnesses and values[q] == matrix[index][q]:
                            witnesses[q] = material.evidence(offer)
                assert set(witnesses) == set(improved)
            a, b = material.programs[row['a']]['id'], None if row['b'] is None else material.programs[row['b']]['id']
            selected.append({**row, 'A': a, 'B': b,
                'id': hashlib.sha256((a + '\0' + (b or 'A_only')).encode()).hexdigest(),
                'marginal_requirement_gain': marginal, 'query_scores': list(matrix[index]),
                'improved_queries': improved, 'witnesses': witnesses})
            covered = [max(old, score) for old, score in zip(covered, matrix[index], strict=True)]
            endpoints.add(key)
        results[mode] = {'candidates': selected, 'queries': queries,
            'summary': {'candidate_packages': len(candidates), 'supplied_AB': len(pairs),
                        'eligible_A': len(agents), 'selected_packages': len(selected),
                        'queries': len(queries), 'objective': sum(w * x for w, x in zip(weights, covered)),
                        'query_best': covered}}
    return {'arms': results, 'summary': {'scored_witness_offers': offers_count,
        'source_rows': len(material.rows), 'unresolved_records': len(material.unresolved),
        **material.timings, 'candidate_scoring_seconds': scored - started,
        'selection_and_evidence_seconds': perf_counter() - scored}, 'unresolved': material.unresolved}
