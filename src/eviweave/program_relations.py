"""Source-backed relation abstractions for concrete validation programs.

These keys share search work across different literal payloads. They describe
source patterns, never execution equivalence. Existing program profiles own
host-language def/use analysis; this module only projects their recipes and
examines the embedded literals actually referenced by each recipe.
"""

import ast
from collections import defaultdict
import hashlib
from pathlib import PurePosixPath
import re
from xml.etree import ElementTree

from .anchors import _parser
from .directed_index import _grammar
from .regions import _decode_literal


STRINGS = {"string", "string_literal", "raw_string_literal",
           "interpreted_string_literal", "template_string"}
NUMBERS = {"integer", "integer_literal", "int_literal", "number", "float",
           "float_literal"}
TOKEN = re.compile(
    r'(?P<comment>//[^\n]*|/\*[\s\S]*?\*/|\#[^\n]*)'
    r'|(?P<string>"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|`[^`]*`)'
    r'|(?P<identifier>[A-Za-z_]\w*)|(?P<number>\d+(?:\.\d+)?)'
    r'|(?P<operator>:=|\+=|-=|\+\+|--|==|!=|<=|>=|=>|&&|\|\||[^\s])'
)
KEYWORDS = set("if else for while return break continue func function try catch "
               "finally is in true false nil null undefined var let const".split())


def _embedded_facets(text):
    """Conservative input-program tokens, separate from host-language APIs."""
    text = re.sub(
        r'"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|`[^`]*`|//[^\n]*|/\*[\s\S]*?\*/|\#[^\n]*',
        lambda match: " " * len(match[0]), text,
    )
    calls = set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", text))
    calls.difference_update({"if", "for", "while", "switch", "catch", "func", "function"})
    functions = len(re.findall(r"\b(?:func|function)\s*\(", text))
    facets = [("input_call", call) for call in sorted(calls)]
    if functions:
        facets.append(("input_function_count", str(functions)))
    for operator in (":=", "+=", "-=", "++", "--", "=>"):
        if operator in text:
            facets.append(("input_operator", operator))
    # These are lexical patterns, not proof that the handler ran.
    for handler in re.finditer(
        r"\btry\s*\{(.*?)\}\s*catch\s*(?:\(\s*)?([A-Za-z_]\w*)", text, re.S
    ):
        binding = handler[2]
        if re.search(r"\b" + re.escape(binding) + r"\b", text[handler.end():]):
            facets.append(("input_handler_binding", "used"))
            for producer in re.findall(r"\b([A-Za-z_]\w*)\s*\(", handler[1]):
                facets.append(("input_handler_source", producer))
    return facets


def _selector_parts(text):
    """Lexical combinators outside attributes/functions; no selector matching."""
    scrubbed = re.sub(r'"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27',
                      lambda match: ' ' * len(match[0]), text)
    brackets, parts, start = [], [], 0
    for at, token in enumerate(scrubbed):
        if token in '([':
            brackets.append(token)
        elif token in ')]':
            if brackets:
                brackets.pop()
        elif not brackets and token in '>+~':
            parts.extend((('segment', text[start:at].strip()), ('combinator', token)))
            start = at + 1
    parts.append(('segment', text[start:].strip()))
    return tuple(parts)


def _markup_relations(text):
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        return (('input_structure_unparsed', 'xml', str(error)),)
    facts = set()

    def tag(element):
        return element.tag.rsplit('}', 1)[-1]

    for element in root.iter():
        name, children = tag(element), list(element)
        facts.add(('input_structure', 'node', name, len(children), bool((element.text or '').strip())))
        facts.update(('input_structure', 'parent_child', name, tag(child)) for child in children)
        facts.update(('input_structure', 'next_sibling', tag(a), tag(b))
                     for a, b in zip(children, children[1:]))
        for key in ('id', 'class'):
            if key in element.attrib:
                facts.add(('input_structure', 'qualifier', name, key, element.attrib[key]))
        if name == 'style':
            css = re.sub(r'/\*[\s\S]*?\*/', '', element.text or '')
            for header in re.findall(r'([^{}]+)\{', css):
                if not header.strip().startswith('@'):
                    facts.add(('input_selector_relation', _selector_parts(header.strip())))
    return tuple(sorted(facts, key=repr))


def embedded_syntax(text):
    """Token locations and balanced delimiters in decoded UTF-8 coordinates.

    Located input adapters and relation projection share this one tokenization.
    This is a lexical grammar, not an input-language execution/parser claim.
    """
    byte_offsets = [0]
    for char in text:
        byte_offsets.append(byte_offsets[-1] + len(char.encode()))
    matches = list(TOKEN.finditer(text))
    tokens = tuple((m[0], m.lastgroup, byte_offsets[m.start()], byte_offsets[m.end()])
                   for m in matches if m.lastgroup != 'comment')
    for match in matches:
        if match.lastgroup != 'operator':
            continue
        if match[0] in {'"', "'", '`'} or text.startswith('/*', match.start()):
            reason = 'unterminated_string' if match[0] in {'"', "'", '`'} else 'unterminated_block_comment'
            return {'tokens': tokens, 'matching': {}, 'issues': [{
                'kind': 'embedded_lexical', 'reason': reason,
                'decoded_range': (byte_offsets[match.start()], byte_offsets[-1])}]}
    matching, stack = {}, []
    for index, (token, _, start, end) in enumerate(tokens):
        if token in {'(', '[', '{'}:
            stack.append(index)
        elif token in {')', ']', '}'}:
            if not stack or tokens[stack[-1]][0] != {')': '(', ']': '[', '}': '{'}[token]:
                return {'tokens': tokens, 'matching': matching, 'issues': [{
                    'kind': 'embedded_syntax', 'reason': 'unbalanced_delimiters',
                    'decoded_range': (start, end)}]}
            matching[stack.pop()] = index
    issues = [] if not stack else [{'kind': 'embedded_syntax', 'reason': 'unclosed_delimiter',
                                    'decoded_range': tokens[stack[-1]][2:]}]
    return {'tokens': tokens, 'matching': matching, 'issues': issues}


def _embedded_relations(text, *, syntax=None):
    """Lexical relations in func/function inputs; unresolved syntax stays weak.

    A capture is a lexical candidate. In particular, two functions mentioning
    the same local declaration do not prove that they execute in one activation.
    The distinct/shared distinction refers to declaration sites in this input.
    """
    if text.lstrip().startswith('<'):
        return _markup_relations(text)
    syntax = embedded_syntax(text) if syntax is None else syntax
    if syntax['issues']:
        return (("embedded_syntax", "unbalanced_delimiters"),)
    tokens = [(word, kind) for word, kind, _, _ in syntax['tokens']]
    spelling = [token for token, _ in tokens]
    matching = syntax['matching']

    facts = set()
    calls = {token for i, (token, kind) in enumerate(tokens[:-1])
             if kind == "identifier" and token not in KEYWORDS and spelling[i + 1] == "("}
    facts.update(("input_call", call) for call in calls)
    functions = []
    for i, token in enumerate(spelling):
        if token not in {"func", "function"}:
            continue
        opening = i + 1
        if opening < len(tokens) and tokens[opening][1] == "identifier":
            opening += 1
        if opening not in matching or spelling[opening] != "(":
            facts.add(("capture_binding", "unknown_function_header"))
            continue
        body = matching[opening] + 1
        if body not in matching or spelling[body] != "{":
            facts.add(("capture_binding", "unknown_function_body"))
            continue
        parameters = {spelling[j] for j in range(opening + 1, matching[opening])
                      if tokens[j][1] == "identifier"}
        functions.append((i, body, matching[body], parameters))

    def owner(position):
        enclosing = [i for i, (_, start, end, _) in enumerate(functions)
                     if start < position < end]
        return max(enclosing, key=lambda i: functions[i][1]) if enclosing else None

    declarations = defaultdict(list)
    declaration_positions = set()
    for i, (token, kind) in enumerate(tokens[:-1]):
        if kind == "identifier" and spelling[i + 1] == ":=":
            declarations[token].append((i, owner(i)))
            declaration_positions.add(i)
        elif kind == "identifier" and i and spelling[i - 1] in {"var", "let", "const"}:
            declarations[token].append((i, owner(i)))
            declaration_positions.add(i)
    captured = defaultdict(dict)
    for number, (_, start, end, parameters) in enumerate(functions):
        for i in range(start + 1, end):
            token, kind = tokens[i]
            if (owner(i) != number or kind != "identifier" or token in KEYWORDS
                    or token in parameters or i in declaration_positions
                    or (i and spelling[i - 1] in {".", "::"})
                    or (i + 1 < len(tokens) and spelling[i + 1] == "(")):
                continue
            candidates = [(pos, sc) for pos, sc in declarations[token]
                          if pos < i and (sc is None or sc == number
                                         or functions[sc][1] < start < functions[sc][2])]
            if not candidates:
                facts.add(("capture_binding", "unresolved", token))
                continue
            position, declaration_owner = max(candidates, key=lambda item: item[0])
            if declaration_owner == number:
                continue
            write = i + 1 < len(tokens) and spelling[i + 1] in {"=", "+=", "-=", "++", "--"}
            access = "write" if write else "read"
            captured[position].setdefault(number, set()).add(access)
    local_count = 0
    for position, consumers in captured.items():
        scope = "global" if owner(position) is None else "local"
        local_count += scope == "local"
        access = tuple(sorted(set().union(*consumers.values())))
        facts.add(("capture_cell_candidate", scope,
                   "shared" if len(consumers) > 1 else "single", access))
    if local_count > 1:
        facts.add(("capture_layout_candidate", "distinct_local_declarations"))
    if functions:
        facts.add(("input_function_count", len(functions)))
    # Locate the bodies, rather than treating quoted/commented binding names as
    # uses. Producer and observer remain connected to this one handler.
    for i, token in enumerate(spelling):
        if token != "try" or i + 1 not in matching or spelling[i + 1] != "{":
            continue
        try_end = matching[i + 1]
        catch = try_end + 1
        if catch >= len(tokens) or spelling[catch] != "catch":
            continue
        at, binding = catch + 1, None
        if at < len(tokens) and spelling[at] == "(":
            at += 1
        if at < len(tokens) and tokens[at][1] == "identifier" and spelling[at] not in KEYWORDS:
            binding = spelling[at]
        body = next((j for j in range(at, len(tokens)) if spelling[j] == "{"), None)
        if body is None or body not in matching:
            facts.add(("handler_binding", "unknown_body"))
            continue
        producers = [spelling[j] for j in range(i + 2, try_end - 1)
                     if tokens[j][1] == "identifier" and spelling[j + 1] == "("]
        observers = [spelling[j] for j in range(body + 1, matching[body] - 1)
                     if tokens[j][1] == "identifier" and spelling[j + 1] == "("]
        used = binding is not None and binding in spelling[body + 1:matching[body]]
        if used:
            facts.add(("handler_binding", "used"))
            facts.update(("handler_producer_observer", producer, observer)
                         for producer in producers for observer in observers or ["direct_binding"])
            # Native expressions can produce a caught result without a call.
            # Keep their syntax and operand kinds; do not infer an error type.
            expressions = set()
            for j in range(i + 2, try_end):
                token = spelling[j]
                if token in {'+', '-', '*', '/', '%', '==', '!=', '<', '>', '<=', '>='} and i + 2 < j < try_end - 1:
                    expressions.add(('binary', token, tokens[j - 1][1], tokens[j + 1][1]))
                elif (token == '.' and i + 2 < j < try_end - 1
                      and tokens[j + 1][1] == 'identifier'
                      and (j + 2 == try_end or spelling[j + 2] != '(')):
                    expressions.add(('member_access', tokens[j - 1][1], spelling[j + 1]))
                elif token == '[' and j in matching and j > i + 2:
                    previous = spelling[j - 1]
                    if tokens[j - 1][1] == 'identifier' or previous in {')', ']'}:
                        expressions.add(('index_access', tuple(kind for _, kind in tokens[j + 1:matching[j]])))
            facts.update(('handler_expression_observer', expression, observer)
                         for expression in expressions for observer in observers or ['direct_binding'])
        if "is" in spelling[at:body]:
            facts.add(("handler_filter", tuple(kind for _, kind in tokens[at:body]
                                                if kind in {"string", "number"})))
    return tuple(sorted(facts, key=repr))


def _syntax_tuple(value):
    """An optional array/list separator does not change the input structure."""
    if (len(value) == 2 and isinstance(value[0], str) and isinstance(value[1], tuple)
            and value[0] in {'array', 'array_expression', 'list', 'list_literal'}):
        parts = value[1]
        if (len(parts) >= 4 and parts[-1] == ('token', ']') and parts[-2] == ('token', ',')
                and parts[-3][0] != 'token'
                and parts[-3][1][0] not in {'comment', 'line_comment', 'block_comment'}):
            return value[0], (*parts[:-2], parts[-1])
    return value


def _recipe(value):
    """Remove payload identity while preserving API, unknown names and relations."""
    if not isinstance(value, (list, tuple)):
        return value
    if value and value[0] == "opaque_input":
        return ("input_program",)
    if value and value[0] == "defined":
        return _recipe(value[1])
    if value and value[0] == "same_source_parameter_candidates":
        return (value[0], tuple(sorted({_recipe(item) for item in value[1]}, key=repr)))
    projected = tuple(map(_recipe, value))
    # Control conditions are often already immutable. Keep their subtrees
    # shared when no child projection changed the original structure.
    return _syntax_tuple(value if isinstance(value, tuple) and projected == value else projected)


def _observation(value):
    if not isinstance(value, (list, tuple)):
        return value
    if value and isinstance(value[0], str) and value[0] in NUMBERS:
        return (value[0],)
    if value and isinstance(value[0], str) and value[0] in {
            "historical_predicate", "historical_condition", "assert"}:
        return (value[0], _observation(ast.literal_eval(value[1])))
    return _syntax_tuple(tuple(_observation(item) for item in value))


def project_role(value, *, observation=False):
    """Project an already structured recipe without a serialization round trip."""
    return _observation(value) if observation else _recipe(value)


def program_relations(program, analysis, *, projections=None):
    """Project existing per-operation profiles to hashable transfer-role rows.

    ``analysis`` is ``program_profile(program)``. Each returned
    row references its original profile index. ``source_ranges`` are UTF-8
    offsets in *program['text']*, not offsets in an original historical file.
    Only opaque literals reachable from that row's input recipe contribute
    embedded facts or support ranges. ``embedded_relation_sources`` attributes
    each re-extracted fact and lexical facet to its literals.
    ``occurrence_indices`` addresses analysis['occurrences']; each
    occurrence's observation ``role`` addresses this row's observation_roles.
    Original programs/profiles remain intact.
    """
    prepared, wanted = {}, set()
    # Equal serialized recipes have the same immutable role projection. The
    # caller may share this cache across programs; source ranges stay per row.
    projections = {} if projections is None else projections
    occurrence_indices = defaultdict(list)
    for index, occurrence in enumerate(analysis['occurrences']):
        occurrence_indices[occurrence['api'], occurrence['profile']].append(index)
    return_instances = defaultdict(list)
    for instance in analysis['local_return_instances']:
        return_instances[instance['api'], instance['profile']].append(instance)
        wanted.update(tuple(span) for span in instance['literals'])

    def project(representation, observation=False):
        key = (observation, representation)
        if key not in projections:
            value = ast.literal_eval(representation)
            projections[key] = project_role(value, observation=observation)
        return projections[key]

    for api, rows in analysis["operations"].items():
        prepared[api] = []
        for index, (inputs, observations, facets) in enumerate(rows):
            recipe = project(inputs[0])
            sources = analysis["operation_sources"][api][index]
            wanted.update(tuple(span) for span in sources["literals"])
            prepared[api].append((recipe, project(inputs[1]),
                                  project(observations[0], observation=True),
                                  project(observations[1]), facets, sources))
    literals, literal_facets, literal_facts = {}, {}, {}
    if wanted:
        raw = program["text"].encode()
        pending = [_parser(_grammar(program["path"])).parse(raw).root_node]
        while pending:
            node = pending.pop()
            if node.type in STRINGS:
                span = node.start_byte, node.end_byte
                if span in wanted:
                    digest = hashlib.sha256(raw[node.start_byte:node.end_byte]).hexdigest()
                    if digest not in literal_facts:
                        decoded, _, _, reason = _decode_literal(raw, node, PurePosixPath(program["path"]).suffix)
                        if reason:
                            literal_facts[digest] = ((("embedded_decode", reason),), ())
                        else:
                            try:
                                embedded_text = decoded.decode()
                            except UnicodeDecodeError:
                                literal_facts[digest] = (
                                    (("embedded_decode", "decoded_literal_not_utf8"),), ())
                            else:
                                literal_facts[digest] = (
                                    _embedded_relations(embedded_text), tuple(_embedded_facets(embedded_text)))
                    literals[span], literal_facets[span] = literal_facts[digest]
            # Interpolation expressions can contain their own input literals.
            # The outer template and the nested literal keep distinct spans.
            pending.extend(node.named_children)
    result = {}
    for api, rows in prepared.items():
        result[api] = []
        for index, (recipe, setup, observed, phase, facets, sources) in enumerate(rows):
            supports = {tuple(span) for span in sources["literals"]}
            embedded = {tuple(facet) for facet in facets}
            fact_sources = defaultdict(set)
            input_sources = defaultdict(set)
            for fact, start, end in sources["input_relations"]:
                input_sources[_recipe(fact)].add((start, end))
            for span in supports:
                facts = literals[span]
                embedded.update(facts)
                for fact in facts:
                    fact_sources[fact].add(span)
                for fact in literal_facets[span]:
                    if fact in embedded:
                        fact_sources[fact].add(span)
            result[api].append({
                "profile": index,
                "occurrence_indices": tuple(occurrence_indices[api, index]),
                "input_roles": recipe,
                "input_conditions": tuple(sorted(input_sources, key=repr)),
                "observation_roles": observed,
                "receiver_phase": (setup, phase),
                "embedded_relations": tuple(sorted(embedded, key=repr)),
                "embedded_relation_sources": tuple((fact, tuple(sorted(fact_sources[fact])))
                                                   for fact in sorted(embedded, key=repr)),
                "source_ranges": tuple(sorted(supports)),
                "operation_ranges": tuple(tuple(span) for span in sources["calls"]),
                "call_spellings": tuple(sources['call_spellings']),
                "input_operation_ranges": tuple(tuple(row) for row in sources["input_calls"]),
                "setup_operation_ranges": tuple((api, start, end, _recipe(controls))
                                                 for api, start, end, controls in sources["setup_calls"]),
                "input_relation_sources": tuple((fact, tuple(sorted(spans)))
                                                for fact, spans in sorted(input_sources.items(), key=lambda item: repr(item[0]))),
                "macro_input_candidates": tuple(('macro_opaque_input', name, (a, b), (x, y),
                                                   'expansion_not_interpreted')
                                                  for name, a, b, x, y in sources['macro_inputs']),
                'local_return_instances': [],
            })
            for instance in return_instances[api, index]:
                inputs = defaultdict(set)
                for fact, start, end in instance['input_relations']:
                    inputs[_recipe(fact)].add((start, end))
                embedded = defaultdict(set)
                for span in instance['literals']:
                    for fact in literals[tuple(span)]:
                        embedded[fact].add(tuple(span))
                result[api][-1]['local_return_instances'].append({
                    'input_roles': project(instance['inputs']),
                    # Existing same-scope observations/setup belong to the
                    # static row; this instance establishes its inputs only.
                    'observation_roles': (), 'receiver_phase': ((), ()),
                    'setup_operation_ranges': (), 'occurrence_indices': (),
                    'input_conditions': tuple(sorted(inputs, key=repr)),
                    'input_relation_sources': tuple((fact, tuple(sorted(spans)))
                        for fact, spans in sorted(inputs.items(), key=lambda item: repr(item[0]))),
                    'embedded_relations': tuple(sorted(embedded, key=repr)),
                    'embedded_relation_sources': tuple((fact, tuple(sorted(spans)))
                        for fact, spans in sorted(embedded.items(), key=lambda item: repr(item[0]))),
                    'source_ranges': tuple(tuple(span) for span in instance['literals']),
                    'input_operation_ranges': tuple(tuple(span) for span in instance['input_calls']),
                    'operation_ranges': (tuple(instance['provider_range']),),
                    'return_provenance': {key: instance[key] for key in
                        ('result_slot', 'call_context', 'consumers')},
                })
        result[api] = tuple(result[api])
    return result
