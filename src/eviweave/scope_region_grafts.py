"""Optional single-export scope/capture-import source construction.

This narrow source adapter keeps A's original import cell and native clients.
It places a closure/array definition cone in B's directly called function frame,
binding one capture import to B's local cell. It neither executes a DSL nor
asserts that old observations have correct expected values after the edit.
"""
from collections import defaultdict
from copy import copy
import hashlib
import json
from pathlib import PurePosixPath

from .bound_region_grafts import InputCone, SUPPORTED_HOSTS, _after_ports, span, unwrap
from .program_relations import KEYWORDS, STRINGS, embedded_syntax, _embedded_relations
from .regions import _decode_literal


class ScopeInput:
    """Located refinement of the existing embedded tokens, with a small grammar.

    Top-level declarations and direct calls; zero-parameter function values;
    terminal returns; literal initializers; arrays of declared function values.
    Unsupported statements remain source issues rather than guessed scopes.
    """
    def __init__(self, text):
        self.text, self.raw = text, text.encode()
        self.syntax = embedded_syntax(text)
        self.tokens, self.matching = self.syntax['tokens'], self.syntax['matching']
        self.words = [token[0] for token in self.tokens]
        self.issues = list(self.syntax['issues'])
        self.statements = [] if self.issues else self.statements_in(0, len(self.tokens))
        for row in self.statements:
            if row['kind'] == 'return':
                self.issue('scope_top_level_return_not_supported', row['start'], row['end'])
        self.declarations = [row for row in self.statements if row['kind'] == 'declaration']
        seen = set()
        for row in self.declarations:
            if row['name'] in seen:
                self.issue('scope_same_owner_redeclaration', row['start'], row['end'])
            seen.add(row['name'])
        self.existing_relations = _embedded_relations(text, syntax=self.syntax)

    def location(self, start, end):
        return self.tokens[start][2], self.tokens[end - 1][3]

    def source(self, row):
        return self.raw[slice(*self.location(row['start'], row['end']))].decode()

    def issue(self, reason, start, end):
        self.issues.append({'reason': reason, 'decoded_range': self.location(start, end)})

    def value(self, start, limit):
        word, kind, _, _ = self.tokens[start]
        if word == 'func' or word == 'function':
            opening = start + 1
            if opening not in self.matching or self.words[opening] != '(':
                self.issue('scope_function_header_not_supported', start, start + 1)
                return None
            closing = self.matching[opening]
            body = closing + 1
            if body not in self.matching or self.words[body] != '{':
                self.issue('scope_function_body_not_supported', start, body)
                return None
            return {'kind': 'function', 'start': start, 'end': self.matching[body] + 1,
                    'body': body, 'body_end': self.matching[body],
                    'parameters': (opening + 1, closing)}
        if word == '[' and start in self.matching:
            end, members, at = self.matching[start], [], start + 1
            while at < end:
                if self.tokens[at][1] != 'identifier' or self.words[at] in KEYWORDS:
                    self.issue('scope_array_member_not_name', at, at + 1)
                    return None
                members.append(at)
                at += 1
                if at < end:
                    if self.words[at] != ',':
                        self.issue('scope_array_member_not_name', at, at + 1)
                        return None
                    at += 1
            return {'kind': 'array', 'start': start, 'end': end + 1, 'members': members}
        if kind in {'string', 'number'} or word in {'true', 'false', 'nil', 'null'}:
            return {'kind': 'literal', 'start': start, 'end': start + 1}
        if word in {'-', '+'} and start + 1 < limit and self.tokens[start + 1][1] == 'number':
            return {'kind': 'literal', 'start': start, 'end': start + 2}
        if kind == 'identifier' and word not in KEYWORDS:
            if start + 1 < limit and self.words[start + 1] == '(' and start + 1 in self.matching:
                end = self.matching[start + 1]
                return {'kind': 'call', 'start': start, 'end': end + 1, 'name': word,
                        'arguments': (start + 2, end)}
            return {'kind': 'name', 'start': start, 'end': start + 1, 'name': word}
        self.issue('scope_value_not_supported', start, start + 1)
        return None

    def statements_in(self, start, end):
        rows, at = [], start
        while at < end:
            if self.words[at] == ';':
                at += 1
                continue
            first = at
            if self.words[at] == 'return':
                kind, at = 'return', at + 1
            elif (self.tokens[at][1] == 'identifier' and self.words[at] not in KEYWORDS
                  and at + 1 < end and self.words[at + 1] == ':='):
                kind, at = 'declaration', at + 2
            else:
                kind = 'expression'
            if at == end:
                self.issue('scope_empty_statement_value', first, end)
                return []
            value = self.value(at, end)
            if value is None:
                return []
            if kind == 'expression' and value['kind'] != 'call':
                self.issue('scope_statement_not_supported', first, value['end'])
                return []
            row = {'kind': kind, 'start': first, 'end': value['end'], 'value': value}
            if kind == 'declaration':
                row['name'] = self.words[first]
            rows.append(row)
            at = value['end']
            if at < end and self.words[at] != ';' and b'\n' not in self.raw[self.tokens[at - 1][3]:self.tokens[at][2]]:
                self.issue('scope_statement_boundary_not_supported', first, at + 1)
                return []
            if kind == 'return' and any(word != ';' for word in self.words[at:end]):
                self.issue('scope_return_not_terminal', first, end)
                return []
        return rows

    def lookup(self, name, position, declarations=None):
        declarations = self.declarations if declarations is None else declarations
        candidates = [row for row in declarations if row['name'] == name and row['start'] < position]
        return max(candidates, key=lambda row: row['start']) if candidates else None

    def captures(self, function, declarations):
        """Direct references in a parameter-free, non-nested function body."""
        if function['parameters'][0] != function['parameters'][1]:
            self.issue('scope_function_parameters_not_supported', function['start'], function['end'])
            return None
        bindings = {}
        for at in range(function['body'] + 1, function['body_end']):
            word, kind, _, _ = self.tokens[at]
            if word in {'func', 'function', 'if', 'for', 'while', 'try', 'catch', ':=', 'let', 'var', 'const',
                        '{', '[', '=>', 'break', 'continue'}:
                self.issue('scope_capture_body_not_supported', at, at + 1)
                return None
            if kind != 'identifier' or word in KEYWORDS:
                continue
            if at and self.words[at - 1] in {'.', '::'}:
                self.issue('scope_capture_member_not_supported', at, at + 1)
                return None
            declaration = self.lookup(word, function['start'], declarations)
            if declaration is None:
                self.issue('scope_capture_binding_unresolved', at, at + 1)
                return None
            bindings.setdefault(declaration['start'], {'declaration': declaration, 'references': []})['references'].append(at)
        return list(bindings.values())

    def host_regions(self, export_names):
        result = []
        for export in self.declarations:
            if export['name'] not in export_names:
                continue
            value = export['value']
            if value['kind'] == 'function':
                functions = [export]
            elif value['kind'] == 'array':
                functions = [self.lookup(self.words[member], member) for member in value['members']]
                if not functions or any(row is None or row['value']['kind'] != 'function' for row in functions):
                    self.issue('scope_export_members_not_declared_functions', export['start'], export['end'])
                    continue
                if len({row['start'] for row in functions}) != len(functions):
                    self.issue('scope_duplicate_function_export', export['start'], export['end'])
                    continue
            else:
                continue
            members = sorted({row['start']: row for row in [*functions, export]}.values(), key=lambda row: row['start'])
            start, end = members[0]['start'], export['end']
            if any(row not in members for row in self.statements if start <= row['start'] < end):
                self.issue('scope_region_not_contiguous_definitions', start, end)
                continue
            internal_names = {row['name'] for row in functions if row != export}
            outside = [at for at, token in enumerate(self.tokens) if token[1] == 'identifier'
                       and token[0] in internal_names and not start <= at < end]
            if outside or internal_names & export_names:
                self.issue('scope_region_has_multiple_exports', start, end)
                continue
            captures = [self.captures(row['value'], self.declarations) for row in functions]
            if any(items is None for items in captures):
                continue
            imports = {item['declaration']['start']: item['declaration'] for items in captures for item in items}
            if len(imports) != 1:
                self.issue('scope_region_capture_import_not_single', start, end)
                continue
            cell, = imports.values()
            if cell['value']['kind'] != 'literal' or cell['start'] >= start:
                self.issue('scope_region_capture_cell_not_literal_binding', start, end)
                continue
            result.append({'start': start, 'end': end, 'export': export, 'functions': functions,
                           'cell': cell, 'captures': captures, 'members': members})
        return result

    def donor_frames(self):
        frames = []
        for declaration in self.declarations:
            function = declaration['value']
            if function['kind'] != 'function':
                continue
            if function['parameters'][0] != function['parameters'][1]:
                self.issue('scope_factory_parameters_not_supported', declaration['start'], declaration['end'])
                continue
            body = self.statements_in(function['body'] + 1, function['body_end'])
            if (len(body) != 2 or body[0]['kind'] != 'declaration' or body[0]['value']['kind'] != 'literal'
                    or body[1]['kind'] != 'return' or body[1]['value']['kind'] != 'function'):
                self.issue('scope_factory_body_not_one_literal_cell_and_return', declaration['start'], declaration['end'])
                continue
            captures = self.captures(body[1]['value'], [*self.declarations, body[0]])
            if captures is None or len(captures) != 1 or captures[0]['declaration'] != body[0]:
                self.issue('scope_factory_return_capture_not_local_cell', declaration['start'], declaration['end'])
                continue
            calls = [row['value'] for row in self.statements if row['value']['kind'] == 'call'
                     and row['value']['arguments'][0] == row['value']['arguments'][1]
                     and self.lookup(row['value']['name'], row['value']['start']) == declaration]
            if not calls:
                self.issue('scope_factory_has_no_direct_activation', declaration['start'], declaration['end'])
                continue
            frames.append({'declaration': declaration, 'function': function, 'cell': body[0],
                           'return': body[1], 'calls': calls})
        return frames


def build_scope_region_grafts(programs, analyses, projection, pairs):
    """Return additive complete-frame plans for the supplied actual A+B domain."""
    if projection['lexical_targets']:
        raise ValueError('Scope-region grafts require source-backed public targets')
    receipts = {'literals': [], 'host_regions': [], 'donor_frames': [], 'after_graphs': [],
                'native_roots': [], 'constructions': []}
    unresolved, unknown_keys = [], set()
    cones, syntax_cache, input_cache, host_cache, donor_cache = {}, {}, {}, {}, {}
    literal_ids, region_ids, after_ids, root_ids, construction_ids = {}, {}, {}, {}, {}

    def unknown(index, reason, **source):
        key = index, reason, repr(source)
        if key not in unknown_keys:
            unknown_keys.add(key)
            unresolved.append({'program': programs[index]['id'], 'reason': reason, **source})

    def cone(index):
        if index not in cones:
            if PurePosixPath(programs[index]['path']).suffix not in SUPPORTED_HOSTS:
                unknown(index, 'scope_host_language_not_supported')
                cones[index] = None
            else:
                cones[index] = InputCone(programs[index])
                if cones[index].root.has_error:
                    unknown(index, 'scope_host_source_parse_error')
        return cones[index]

    def parsed(text):
        if text not in syntax_cache:
            syntax_cache[text] = ScopeInput(text)
        return syntax_cache[text]

    def inputs(index, occurrence):
        key = index, occurrence['api'], tuple(occurrence['range'])
        if key in input_cache:
            return input_cache[key]
        source, result = cone(index), []
        if source is None or source.root.has_error:
            input_cache[key] = result
            return result
        for expression in occurrence['input_expressions']:
            if not expression['slot'].startswith('arg'):
                continue
            node = source.at[tuple(expression['range'])]
            wrapper = None
            if node.type == 'type_conversion_expression':
                operand = node.child_by_field_name('operand')
                wrapper = {'range': span(node), 'operand_range': span(operand),
                           'type': source.text(node.child_by_field_name('type')),
                           'prefix': source.raw[node.start_byte:operand.start_byte].decode(),
                           'suffix': source.raw[operand.end_byte:node.end_byte].decode()}
                node = operand
            before = len(source.issues)
            leaves = source.leaves(node)
            for issue in source.issues[before:]:
                unknown(index, issue['kind'], **{k: v for k, v in issue.items() if k != 'kind'})
            strings = [(leaf, path) for leaf, path in leaves if leaf.type in STRINGS]
            if len(strings) != 1:
                if strings:
                    unknown(index, 'scope_input_not_one_complete_literal', input_range=span(node))
                continue
            leaf, path = strings[0]
            decoded, offsets, _, reason = _decode_literal(source.raw, leaf, source.suffix)
            if reason:
                unknown(index, reason, literal_range=span(leaf))
                continue
            try:
                text = decoded.decode()
            except UnicodeDecodeError as error:
                unknown(index, 'scope_literal_not_utf8', literal_range=span(leaf), detail=str(error))
                continue
            result.append({'api': occurrence['api'], 'call_range': tuple(occurrence['range']),
                'slot': expression['slot'], 'input_range': tuple(expression['range']), 'literal_range': span(leaf),
                'binding_path': path, 'offset_map': offsets, 'wrapper': wrapper, 'syntax': parsed(text),
                'occurrence': occurrence})
        input_cache[key] = result
        return result

    def literal_id(index, item):
        key = index, item['literal_range']
        if key not in literal_ids:
            literal_ids[key] = len(receipts['literals'])
            receipts['literals'].append({'program': programs[index]['id'], 'range': item['literal_range'],
                'text': item['syntax'].text, 'offset_map': item['offset_map']})
        return literal_ids[key]

    def source_issues(index, item):
        for issue in item['syntax'].issues:
            unknown(index, issue['reason'], literal_range=item['literal_range'], decoded_range=issue['decoded_range'])

    def native_exports(index, item):
        source = cone(index)
        carrier = (item['api'], *item['call_range'])
        names, clients, valid = set(), [], True
        for occurrence in analyses[index]['occurrences']:
            receiver = [row for row in occurrence['input_sources'] if row['slot'] == 'receiver']
            if not any(carrier in {tuple(value) for value in row['operation_ranges']} for row in receiver):
                continue
            arguments = []
            for expression in occurrence['input_expressions']:
                if not expression['slot'].startswith('arg'):
                    continue
                node = unwrap(source.at[tuple(expression['range'])])
                if node.type == 'identifier':
                    node, _ = source.resolve(node)
                if node is not None and node.type in STRINGS:
                    decoded, _, _, reason = _decode_literal(source.raw, node, source.suffix)
                    if reason:
                        unknown(index, reason, range=span(node))
                        valid = False
                        continue
                    name = decoded.decode()
                    names.add(name)
                    arguments.append({'name': name, 'range': tuple(expression['range'])})
                elif node is None or node.type not in {'int_literal', 'float_literal', 'integer', 'float', 'nil', 'true', 'false'}:
                    unknown(index, 'scope_native_interface_argument_unproven', api=occurrence['api'],
                            range=tuple(expression['range']))
                    valid = False
            clients.append({'api': occurrence['api'], 'range': tuple(occurrence['range']),
                            'name_arguments': arguments, 'observations': occurrence['observations']})
        return names, clients, valid

    def hosts(index):
        if index in host_cache:
            return host_cache[index]
        candidates, uses = [], defaultdict(set)
        # All actual argument uses count, including an unrooted second carrier.
        for occurrence in analyses[index]['occurrences']:
            for item in inputs(index, occurrence):
                uses[item['literal_range']].add((item['api'], item['call_range'], item['slot']))
                rows = [row for row in projection['programs'][index][item['api']]
                        if row['profile'] == occurrence['profile'] and item['call_range'] in {
                            tuple(r) for r in row['receipt']['operation_ranges']}]
                for row in rows:
                    roots = []
                    for target, bindings in row['target_bindings'].items():
                        for binding in bindings:
                            if (binding['basis'] != 'target_input_recipe' or
                                    (item['api'], *item['call_range']) not in {
                                        tuple(r) for r in binding['provider_ranges']}):
                                continue
                            for target_range in binding['target_ranges']:
                                endpoints = [o for o in analyses[index]['occurrences'] if o['api'] == target
                                    and o['profile'] == binding['target_profile'] and tuple(o['range']) == tuple(target_range)]
                                for endpoint in endpoints:
                                    if endpoint['observations']:
                                        roots.append({'target': target, 'range': tuple(target_range),
                                            'profile': endpoint['profile'], 'binding': binding,
                                            'observations': endpoint['observations']})
                    if roots:
                        candidates.append({**item, 'row': row, 'roots': roots})
        answer = []
        for item in candidates:
            if len(uses[item['literal_range']]) != 1:
                unknown(index, 'scope_literal_has_multiple_independent_carriers', literal_range=item['literal_range'])
                continue
            syntax = copy(item['syntax'])
            syntax.issues = list(syntax.issues)
            if syntax.issues:
                source_issues(index, item)
                continue
            names, clients, valid = native_exports(index, item)
            if not valid:
                continue
            for region in syntax.host_regions(names):
                key = index, item['literal_range'], region['start'], region['end']
                if key not in region_ids:
                    region_ids[key] = len(receipts['host_regions'])
                    receipts['host_regions'].append({'program': programs[index]['id'], 'literal': literal_id(index, item),
                        'carrier': {'api': item['api'], 'range': item['call_range'], 'slot': item['slot'], 'wrapper': item['wrapper']},
                        'region_range': syntax.location(region['start'], region['end']),
                        'export': {'name': region['export']['name'], 'kind': region['export']['value']['kind']},
                        'retained_original_cell': {'name': region['cell']['name'],
                            'declaration_range': syntax.location(region['cell']['start'], region['cell']['end']),
                            'binding': ('original_cell', region['cell']['start'])},
                        'capture_import': [{'function_range': syntax.location(function['value']['start'], function['value']['end']),
                            'references': [syntax.location(position, position + 1) for capture in captures
                                           for position in capture['references']],
                            'binding': ('original_cell', region['cell']['start'])}
                            for function, captures in zip(region['functions'], region['captures'])],
                        'native_clients': clients,
                        'retained_observations': item['occurrence']['observations'],
                        'interface_status': 'static_name_arguments_are_potential_exports_not_API_semantics'})
                answer.append({**item, 'syntax': syntax, 'region': region, 'region_id': region_ids[key]})
            source_issues(index, {**item, 'syntax': syntax})
        host_cache[index] = answer
        return answer

    def donors(index, api, slot, wrapper_type):
        key = index, api, slot, wrapper_type
        if key not in donor_cache:
            answer = []
            for occurrence in analyses[index]['occurrences']:
                if occurrence['api'] != api:
                    continue
                for item in inputs(index, occurrence):
                    current_type = None if item['wrapper'] is None else item['wrapper']['type']
                    if item['slot'] != slot or current_type != wrapper_type:
                        continue
                    syntax = copy(item['syntax'])
                    syntax.issues = list(syntax.issues)
                    if syntax.issues:
                        source_issues(index, item)
                        continue
                    for frame in syntax.donor_frames():
                        record = {'program': programs[index]['id'], 'literal': literal_id(index, item),
                            'carrier': {'api': api, 'range': item['call_range'], 'slot': slot, 'wrapper': item['wrapper']},
                            'factory_range': syntax.location(frame['declaration']['start'], frame['declaration']['end']),
                            'cell_range': syntax.location(frame['cell']['start'], frame['cell']['end']),
                            'initializer': syntax.source(frame['cell']['value']),
                            'return_range': syntax.location(frame['return']['start'], frame['return']['end']),
                            'alternative_call_ranges': [syntax.location(call['start'], call['end']) for call in frame['calls']],
                            'activation': 'one_new_direct_activation; source_calls_are_alternative_proofs_not_a_shared_cell'}
                        frame_id = len(receipts['donor_frames'])
                        receipts['donor_frames'].append(record)
                        answer.append((frame_id, frame, {**item, 'syntax': syntax}))
                    if not answer:
                        unknown(index, 'scope_donor_has_no_supported_frame', literal_range=item['literal_range'])
                    source_issues(index, {**item, 'syntax': syntax})
            donor_cache[key] = answer
        return donor_cache[key]

    pair_relations = {}
    for pair_index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        offers = {}
        for host in hosts(a):
            if host['api'] not in pair['common']:
                continue
            syntax, region = host['syntax'], host['region']
            wrapper_type = None if host['wrapper'] is None else host['wrapper']['type']
            for frame_id, frame, donor in donors(b, host['api'], host['slot'], wrapper_type):
                used_names = {token[0] for token in syntax.tokens if token[1] == 'identifier'}
                fresh, serial = '_scope_factory', 0
                while fresh in used_names:
                    serial += 1
                    fresh = '_scope_factory' + str(serial)
                cell_name, export_name = region['cell']['name'], region['export']['name']
                body = '\n'.join(syntax.source(row) for row in region['members'])
                initializer = donor['syntax'].source(frame['cell']['value'])
                function_word = donor['syntax'].words[frame['function']['start']]
                factory = f'{fresh} := {function_word}() {{\n{cell_name} := {initializer}\n{body}\nreturn {export_name}\n}}'
                replacement = factory + f'\n{export_name} := {fresh}()'
                start, end = syntax.location(region['start'], region['end'])
                after_text = (syntax.raw[:start] + replacement.encode() + syntax.raw[end:]).decode()
                after = parsed(after_text)
                if after.issues:
                    # A generated source outside our own grammar is a program
                    # error, not an unsupported user-source fallback.
                    raise AssertionError(after.issues)
                local_names = {row['name']: ('local_function', number) for number, row in enumerate(region['functions'])}
                local_names[cell_name] = ('new_local_cell', 0)
                local_names[export_name] = ('local_export', 0)
                shape = tuple(('factory_binding', 0) if kind == 'identifier' and word == fresh else
                    local_names[word] if kind == 'identifier' and word in local_names and
                    start <= begin < start + len(factory.encode()) else (kind, word)
                    for word, kind, begin, _ in after.tokens)
                before_record = {'text': syntax.text, 'existing_relations': syntax.existing_relations}
                after_record = {'text': after.text, 'existing_relations': after.existing_relations}
                ports = _after_ports(host['row'], host['slot'], before_record, after_record, shape)
                construction_key = host['region_id'], initializer, function_word
                if construction_key not in construction_ids:
                    construction_ids[construction_key] = len(receipts['constructions'])
                    receipts['constructions'].append({'host_region': host['region_id'], 'after_literal': after_text,
                        'edit_range': (start, end), 'replacement': replacement,
                        'new_scope_range': (start, start + len(factory.encode())),
                        'original_cell': ('original_cell', region['cell']['start']), 'new_cell': ('new_local_cell', 0),
                        'capture_import_rebinding': {'old_name': cell_name, 'new_local_name': cell_name,
                            'original_declaration_is_retained': True},
                        'status': 'source_construction_not_material_or_execution'})
                for root in host['roots']:
                    ordinal = sum(o['api'] == root['target'] and o['range'][0] < root['range'][0]
                                  for o in analyses[a]['occurrences'])
                    carrier_ordinal = sum(o['api'] == host['api'] and o['range'][0] < host['call_range'][0]
                                          for o in analyses[a]['occurrences'])
                    attachment = {'target': root['target'], 'root_ordinal': ordinal, 'carrier': host['api'],
                                  'carrier_ordinal': carrier_ordinal, 'slot': host['slot'], 'wrapper_type': wrapper_type}
                    signature = attachment, ports
                    digest = hashlib.sha256(json.dumps(signature, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
                    if digest not in after_ids:
                        after_ids[digest] = len(receipts['after_graphs'])
                        receipts['after_graphs'].append({'digest': digest, 'ports': ports,
                            'original_cell': ('retained_global_cell', 0), 'new_cell': ('new_local_cell', 0),
                            'attachment': attachment, 'export_kind': region['export']['value']['kind'],
                            'status': 'virtual_source_not_material_or_execution',
                            'obligations': ['historical_oracle_not_proven', 'language_type_compatibility_not_proven',
                                'native_name_argument_semantics_not_proven', 'old_global_observation_is_not_new_local_observation']})
                    root_key = host['region_id'], root['target'], root['range'], root['profile'], repr(root['binding'])
                    if root_key not in root_ids:
                        root_ids[root_key] = len(receipts['native_roots'])
                        receipts['native_roots'].append({'program': programs[a]['id'], 'host_region': host['region_id'],
                                                        **root, 'attachment': attachment})
                    atom = ('scope_region_after', digest)
                    offer = offers.setdefault((root['target'], atom), {'target': root['target'], 'port': 'frame', 'atom': atom,
                        'receipt': {'basis': 'single_export_capture_import_scope_context', 'plans': []}})
                    link = {'host_region': host['region_id'], 'donor_frame': frame_id, 'after_graph': after_ids[digest],
                            'native_root': root_ids[root_key], 'construction': construction_ids[construction_key]}
                    if link not in offer['receipt']['plans']:
                        offer['receipt']['plans'].append(link)
        if offers:
            pair_relations[pair_index] = list(offers.values())
    return {'pair_relations': pair_relations, 'receipts': receipts, 'unknown': unresolved,
        'summary': {'supplied_pairs': len(pairs), 'pairs_with_grafts': len(pair_relations),
            'relation_cells': sum(len(rows) for rows in pair_relations.values()),
            'budget_unit': 'one_actual_A_plus_at_most_one_B', 'unresolved': len(unresolved)}}
