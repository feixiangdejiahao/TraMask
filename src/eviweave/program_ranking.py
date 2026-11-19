"""Public-task guidance for concrete validation-program relation cells.

Guidance orders actual source pairs. Lexical clause matches and source relation
keys are retrieval evidence, never execution facts or a material-coverage proof.
The caller owns program recovery, operation classification and pair admission.
"""

from collections import Counter, defaultdict
import heapq
import hashlib
import math
import re

from .program_relations import program_relations
from .anchors import test_path
from .task_contract import public_contract
from .source_parameter_relations import parameter_program_features, parameter_pair_cells


WORDS = re.compile(r"[A-Za-z_$][A-Za-z_$0-9]*")
COMMON = set("""a an the this that these those is are was were be been being to
of in on for and or not as at by from with it its when if else then while do
any all each every same only also must should can will would may have has had
into than after before once through using use used keep existing current
test tests testing func function def class return var let const import package
public private static void new true false null none self cls err error value
values code script result results implement add please work branch main commit
everything done important outside inside""".split())


def _terms(text):
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    result = set()
    for word in WORDS.findall(text.replace("_", " ")):
        word = word.lower()
        if word in COMMON or len(word) < 2:
            continue
        for suffix in ("ations", "ation", "ments", "ment", "ings", "ing", "ed", "es", "s"):
            if word.endswith(suffix) and len(word) > len(suffix) + 3:
                word = word[:-len(suffix)]
                break
        if word.endswith("e") and len(word) > 4:
            word = word[:-1]
        if word not in COMMON:
            result.add(word)
    return frozenset(result)


def public_guidance(issue, patch, *, exact_operations=False):
    """Parse public prose clauses and changed declaration names once.

    Patch implementation words do not become arbitrary task concepts. Only
    declarations on changed lines or hunk headers supply additional API names.
    No historical test, gap label or expected result is an input here.
    """
    clauses = []
    for text in re.split(r"\n+|(?<=[.!?;])\s+", issue):
        terms = _terms(text)
        if terms:
            clauses.append({"text": text.strip(), "terms": terms})
    snippets = re.findall(r"`+([^`]+)`+", issue)
    explicit = {text.strip() for text in snippets if WORDS.fullmatch(text.strip())}
    explicit.update(name for text in snippets for name in
                    re.findall(r"\b([A-Za-z_$][\w$]*)\s*\(", text))
    contract = public_contract(issue, patch)
    changed = {row['name'] for row in contract['patch_declarations']
               if row['syntax'] == 'js_property_function' and row['basis'] != 'removed'}
    declaration = re.compile(
        r"\b(?:def|func|function|class|struct|enum|type|interface)\s+"
        r"(?:\([^)]*\)\s*)?([A-Za-z_$][\w$]*)"
    )
    path = None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path = line[4:].split("\t", 1)[0]
        elif path is not None and not test_path(path) and line.startswith(("+", "-", "@@")) and not line.startswith("---"):
            changed.update(declaration.findall(line))
    terms = frozenset().union(*(row["terms"] for row in clauses))
    names = explicit | {name for name in changed if _terms(name) & terms}
    if exact_operations:
        names = set(contract['operation_names'])
    return {"issue": issue, "clauses": tuple(clauses), "terms": terms,
            "api_names": frozenset(names),
            "explicit_api_names": frozenset(explicit),
            "changed_declarations": frozenset(changed),
            "operation_contract": contract,
            "api_terms": frozenset().union(*(_terms(name) for name in names))}


def named_validation_intents(programs, agent_indices, projection, issue):
    """Expose author-named scenarios as retrieval cues, not behavior facts.

    A scenario word must occur in both the actual validation name and the public
    issue. Operation-name words are removed, so merely naming the tested API
    supplies no additional intent. Anonymous program labels supply no name.
    No class dictionary, gap labels, or fitted weights are used here.
    """
    issue_terms = _terms(issue)
    result = {}
    for index in agent_indices:
        program = programs[index]
        if program['name'] == '<program>':
            continue
        operations = projection['programs'][index]
        targets = {target for rows in operations.values() for row in rows for target in row['targets']}
        api_terms = frozenset().union(*(_terms(repr(target)) for target in targets))
        intent = tuple(sorted((_terms(program['name']) & issue_terms) - api_terms))
        if not intent:
            continue
        if targets:
            result[index] = {'terms': intent,
                'receipt': {'basis': 'authored_validation_name_public_issue_word_overlap',
                            'program': program['id'], 'source': program['source'],
                            'body_range': program['body_range'], 'name': program['name'],
                            'is_behavior_or_execution_claim': False}}
    return result


def _context_atoms(row):
    atoms = {fact for fact in row["observation_roles"]
             if fact[0] in {"consumer", "observer_call", "field", "syntax", "macro_observer"}}
    atoms.update(("before", fact[1], fact[2]) for fact in row["receiver_phase"][0])
    atoms.update(("after", fact[1]) for fact in row["receiver_phase"][1])
    return tuple(sorted(atoms, key=repr))


def _bridge_receipts(bridges, allowed):
    return [{key: bridge[key] for key in ("target", "target_profile", "basis", "provider_ranges", "literal_ranges")}
            for bridge in bridges if bridge["terms"] & allowed]


def _scalar_terms(scalar):
    return frozenset() if scalar[0] == "opaque_string" else _terms(str(scalar[1]))


def _input_condition_terms(fact):
    if fact[0] == "field_choice":
        return _terms(fact[1]) | _scalar_terms(fact[2])
    if fact[0] == "dispatch_choice":
        return _scalar_terms(fact[1]) | _scalar_terms(fact[2])
    if fact[0] == "configuration_choice":
        return _terms(repr(fact[2])) | _scalar_terms(fact[3])
    if fact[0] == 'callback_shared_input':
        return _terms(repr(fact))
    raise ValueError(f"Unknown input condition: {fact[0]}")


def _historical_text_predicates(term):
    atoms = set()
    pending = [term]
    while pending:
        node = pending.pop()
        if not isinstance(node, tuple) or not node:
            continue
        if node[0] in {"call", "call_expression"}:
            fields = {child[0]: child[1] for child in node[1] if child[0] != "token"}
            names, fragments = set(), [fields["function"]]
            while fragments:
                part = fragments.pop()
                if isinstance(part, tuple) and len(part) == 2:
                    if part[0] in {"identifier", "field_identifier", "property_identifier"} and isinstance(part[1], str):
                        names.add(part[1].lower())
                    elif isinstance(part[1], tuple):
                        fragments.extend(child[1] for child in part[1] if len(child) == 2)
            matchers = names & {"contains", "notcontains", "errorcontains", "equalerror", "startswith",
                                "endswith", "hasprefix", "hassuffix", "matchstring", "match", "regexp"}
            fragments = [fields["arguments"]]
            while fragments:
                part = fragments.pop()
                if isinstance(part, tuple) and len(part) == 2:
                    if part[0] in {"string", "string_literal", "interpreted_string_literal", "raw_string_literal"}:
                        atoms.update(("historical_text_predicate", matcher, part[1]) for matcher in matchers)
                    elif isinstance(part[1], tuple):
                        fragments.extend(child[1] for child in part[1] if len(child) == 2)
        for children in node[1:]:
            if isinstance(children, tuple):
                pending.extend(child[1] for child in children if isinstance(child, tuple) and len(child) == 2)
    return atoms


def _relation_namespace(fact):
    if fact[0] == "field_choice":
        return "input_field", fact[1], fact[2][0]
    if fact[0] == "dispatch_choice":
        return "dispatch", fact[1][0], fact[2][0]
    if fact[0] == "configuration_choice":
        return "configuration", fact[1], fact[3][0]
    if fact[0] == 'callback_shared_input':
        return 'callback_shared_input', fact[1], fact[2]
    if fact[0] == 'input_selector_relation':
        return fact[0], tuple(value for kind, value in fact[1] if kind == 'combinator')
    if fact[0] == 'input_structure':
        return fact[0], fact[1]
    if fact[0].startswith("capture_"):
        return fact
    if fact[0].startswith("handler_"):
        return "handler"
    return "embedded_operation" if fact[0] == "input_call" else fact[0]


def _coverage_group(cell):
    if cell[3] == "lexical_context":
        role = ("lexical_context",)
    elif cell[4] == "cross_input_ingredients":
        role = ("input_ingredients", *(_relation_namespace(fact) for fact in cell[5]))
    else:
        role = ("source_context", cell[4], _relation_namespace(cell[5]), cell[6][0])
    return cell[2], cell[1], role


def _source_owners(operations):
    """Attribute facts to their nearest source consumer, before propagation.

    Literal containment gives an exact lexical consumer. For a previously
    assigned input, use the supporting row with the fewest producer calls.
    These are source dependencies, not proof of a runtime activation.
    """
    rows = [(api, row) for api, members in operations.items() for row in members]
    spans, supports = [], defaultdict(list)
    for api, row in rows:
        structure = tuple(fact for fact in row['roles']['embedded_relations']
                          if fact[0] in {'input_structure', 'input_selector_relation'})
        recipe = hashlib.sha256(repr((row['roles']['input_roles'], structure)).encode()).hexdigest()
        owner = api, recipe
        spans.extend((end-start, start, end, owner) for start, end in row['roles']['operation_ranges'])
        for fact, ranges in row['fact_sources'].items():
            for span in ranges:
                supports[fact, span].append((len(row['roles']['input_operation_ranges']), owner))
    by_source = {}
    for (fact, (start, end)), providers in supports.items():
        enclosing = [(size, owner) for size, a, b, owner in spans if a <= start < end <= b]
        candidates = enclosing if enclosing else providers
        closest = min(size for size, _ in candidates)
        by_source[fact, (start, end)] = {owner for size, owner in candidates if size == closest}
    for _, row in rows:
        row['fact_owners'] = {
            fact: tuple(sorted(set().union(*(by_source[fact, span] for span in ranges))))
            for fact, ranges in row['fact_sources'].items() if ranges}


def _source_cell(cell, left, right):
    anchors = tuple(sorted({anchor.split(':', 1)[1] for anchor in cell[2]}))
    if cell[3] == 'lexical_context':
        origin = ('task_context',)
    elif cell[4] == 'cross_input_ingredients':
        a, b = cell[5]
        origin = ('input_roots', left['fact_owners'][a], right['fact_owners'][b])
    else:
        source = left if cell[4].startswith('A_') else right
        origin = ('source_context', source['fact_owners'][cell[5]])
    return cell[0], origin, anchors, *cell[3:]


def _source_group(cell):
    origin = cell[1]
    roots = () if origin[0] == 'task_context' else tuple(sorted({
        api for owners in origin[1:] for api, _ in owners}))
    return _coverage_group((cell[0], roots, cell[2], *cell[3:]))


def _receiver_producers(roles):
    """Nearest source producers of a receiver, not a claimed nominal type."""
    found = set()

    def visit(value):
        if not isinstance(value, tuple) or not value:
            return
        kind = value[0]
        if kind == 'call':
            found.add(value[1])
        elif kind == 'definition' and len(value) == 3:
            # A value definition is (tag, identity, expression). Generic AST
            # fields also use ('definition', child), e.g. decorated methods.
            visit(value[2])
        elif kind == 'controlled_definition':
            visit(value[1])
        elif kind not in {'func_literal', 'function_definition', 'function_declaration',
                          'method_definition', 'class_definition', 'class_declaration'}:
            for item in value:
                visit(item)

    for slot, value in roles:
        if slot == 'receiver':
            visit(value)
    return frozenset(found)


def prepare_program_guidance(programs, analyses, guidance, *, source_relations=False):
    """Project operation-local source roles once, before enumerating pairs.

    ``analyses`` is aligned with ``programs`` and contains complete source-backed
    program profiles. Exact payloads and source SHA values remain intact.
    """
    prepared, projections = [], {}
    frequencies = Counter()
    for program, analysis in zip(programs, analyses):
        relations = program_relations(program, analysis, projections=projections)
        name = _terms(program["name"]) & guidance["terms"]
        operations = {}
        present = set(name)
        for api, rows in relations.items():
            operations[api] = []
            for row in rows:
                role_terms = {
                    "input": _terms(repr((row["input_roles"], row["embedded_relations"]))) & guidance["terms"],
                    "setup": _terms(repr(row["receiver_phase"])) & guidance["terms"],
                    "observation": _terms(repr(row["observation_roles"])) & guidance["terms"],
                }
                present.update(set().union(*role_terms.values()))
                supports = dict(row["embedded_relation_sources"])
                fact_terms = {fact: _terms(fact[1] if fact[0] == "input_call" else repr(fact))
                              for fact in row["embedded_relations"]}
                for fact, ranges in row["input_relation_sources"]:
                    fact_terms[fact] = _input_condition_terms(fact) & guidance["terms"]
                    supports[fact] = ranges
                for callee, start, end in row["input_operation_ranges"]:
                    terms = _terms(re.split(r"[.:/]", callee)[-1]) & guidance["terms"]
                    if terms:
                        fact = ("host_provider", callee)
                        fact_terms[fact] = terms
                        supports[fact] = tuple(sorted(set(supports.get(fact, ())) | {(start, end)}))
                public_target = (re.split(r"[.:/]", api)[-1] in guidance["api_names"]
                                 or any(name in guidance['api_names'] for name in row['call_spellings']))
                if public_target:
                    for callee, start, end, controls in row["setup_operation_ranges"]:
                        if controls:
                            fact = ("controlled_setup", callee, controls)
                            fact_terms[fact] = _terms(repr(fact)) & guidance["terms"]
                            supports[fact] = tuple(sorted(set(supports.get(fact, ())) | {(start, end)}))
                clause_facts = []
                for clause in guidance["clauses"]:
                    clause_facts.append(tuple(fact for fact in fact_terms
                                              if supports[fact] and fact_terms[fact] & clause["terms"]
                                              and fact[0] in {"capture_cell_candidate", "capture_layout_candidate",
                                                              "handler_producer_observer", "handler_expression_observer", "handler_binding",
                                                              "handler_filter", "input_call", "host_provider", "controlled_setup",
                                                              "field_choice", "dispatch_choice", "configuration_choice",
                                                              'callback_shared_input',
                                                              "input_selector_relation"}))
                public_facts = tuple(sorted(set().union(*(set(facts) for facts in clause_facts)), key=repr))
                bridges = [{"target": "embedded:" + fact[1], "target_profile": row["profile"],
                            "basis": "embedded_public_operation", "terms": fact_terms[fact],
                            "provider_ranges": (), "literal_ranges": supports[fact]}
                           for fact in row["embedded_relations"]
                           if fact[0] == "input_call" and fact[1] in guidance["api_names"] and supports[fact]]
                operations[api].append({"roles": row, "terms": role_terms, "target_bridges": bridges,
                                        'public_target': public_target,
                                        'receiver_producers': _receiver_producers(row['input_roles']),
                                        "clause_facts": tuple(clause_facts), "context_atoms": _context_atoms(row),
                                        "text_predicates": tuple(sorted(set().union(*(_historical_text_predicates(fact[1])
                                                                                     for fact in row["observation_roles"]
                                                                                     if fact[0] in {"historical_predicate", "historical_condition", "assert"})), key=repr)),
                                        "fact_sources": supports, "fact_terms": fact_terms,
                                        "public_facts": public_facts,
                                        "fact_clauses": {fact: tuple(i for i, facts in enumerate(clause_facts) if fact in facts)
                                                         for fact in public_facts}})
        targets = {api for api, rows in operations.items() if any(row['public_target'] for row in rows)}
        for target in sorted(targets):
            for target_row in operations[target]:
                relation = target_row["roles"]
                dependencies = set(relation["input_operation_ranges"])
                supports = set(relation["source_ranges"])
                target_terms = set().union(*target_row["terms"].values()) | (_terms(target) & guidance["terms"])
                for api, rows in operations.items():
                    for row in rows:
                        shared = row["roles"]
                        provider = dependencies & {(api, start, end) for start, end in shared["operation_ranges"]}
                        literals = supports & set(shared["source_ranges"])
                        basis = "same_operation" if api == target and shared["profile"] == relation["profile"] else (
                            "target_input_recipe" if provider else "shared_input_source" if literals else None)
                        if basis is not None:
                            row["target_bridges"].append({"target": target, "target_profile": relation["profile"],
                                                          "basis": basis, "terms": frozenset(target_terms),
                                                          "provider_ranges": tuple(sorted(provider)),
                                                          "literal_ranges": tuple(sorted(literals))})
        if source_relations:
            _source_owners(operations)
        frequencies.update(present)
        prepared.append({"name_terms": name, "operations": operations})
    weights = {term: math.log1p(len(programs) / (1 + frequencies[term]))
               for term in guidance["terms"]}
    return prepared, weights


def pair_guidance(a, b, common, guidance, weights, *, collect_evidence=True, source_relations=False,
                  novel_relations=False, target_relations=False):
    """Return joint role cells and auditable public-clause matches for one pair.

    A name match receives half the weight of an operation-local role match.
    Each cell contains contributions from both source programs; broad unary
    task relevance cannot consume another A's interaction opportunity.
    """
    cells, matches, target_cells, direct_cells, target_receipts = {}, [], set(), set(), {}
    direct_names = set(guidance['operation_contract']['operation_names'])
    visited_targets = set()

    def target_condition(key, left, right):
        if key[3] != 'concrete_relation':
            return
        identity = (key[1], left['roles']['profile'], right['roles']['profile'], key[4], key[5])
        if identity in visited_targets:
            return
        visited_targets.add(identity)
        left_origins, right_origins = left['receiver_producers'], right['receiver_producers']
        if left_origins and right_origins and left_origins.isdisjoint(right_origins):
            # Different known construction routes do not establish a matching
            # receiver. This only withholds primary priority: neither material
            # nor the exact secondary relation is removed.
            return
        cross = key[4] == 'cross_input_ingredients'
        if cross:
            first, second = key[5]
            if any(set(row['fact_sources'].get(first, ())) & set(row['fact_sources'].get(second, ()))
                   & set(row['roles']['source_ranges']) for row in (left, right)):
                return
        for side, program, context in (('A', a, left), ('B', b, right)):
            if not cross and key[4].startswith(side + '_'):
                continue
            if not cross and key[5] in context['fact_sources']:
                continue
            for bridge in context['target_bridges']:
                if bridge['basis'] == 'shared_input_source':
                    continue
                target = bridge['target']
                direct = (target.removeprefix('embedded:') in direct_names if target.startswith('embedded:') else
                          bool(set(program['operations'][target][bridge['target_profile']]['roles']['call_spellings'])
                               & direct_names))
                if cross:
                    typed = (target, side, 'input_ingredients', first, second)
                else:
                    if target.startswith('embedded:'):
                        lifecycle = ()
                    else:
                        entry = program['operations'][target][bridge['target_profile']]['roles']
                        lifecycle = tuple((phase, fact[1])
                                          for phase, facts in zip(('before', 'after'), entry['receiver_phase'])
                                          for fact in facts)
                    typed = (target, side, 'target_condition',
                             ('entry_context', target, lifecycle), key[5])
                target_cells.add(typed)
                if direct:
                    direct_cells.add(typed)
                if collect_evidence and typed not in target_receipts:
                    target_receipts[typed] = {'key': typed, 'api': key[1], 'direct_task_target': direct,
                        'A_profile': left['roles']['profile'], 'B_profile': right['roles']['profile'],
                        'receiver_producers': [sorted(left_origins), sorted(right_origins)],
                        'target_bridge': {name: bridge[name] for name in
                                          ('target', 'target_profile', 'basis', 'provider_ranges', 'literal_ranges')},
                        'A_source_ranges': left['roles']['source_ranges'],
                        'B_source_ranges': right['roles']['source_ranges']}

    def add(key, weight, left, right):
        if target_relations:
            target_condition(key, left, right)
        if novel_relations and key[3] == 'concrete_relation' and key[4] == 'cross_input_ingredients':
            first, second = key[5]
            # Same literal is shared source syntax, not proof of co-execution.
            # It contributes no new syntax-pair priority; raw material remains.
            if any(set(row['fact_sources'].get(first, ())) & set(row['fact_sources'].get(second, ()))
                   for row in (left, right)):
                return
        if source_relations:
            key = _source_cell(key, left, right)
        if novel_relations and key[3] == 'concrete_relation':
            key = (('joint_source_relation',), *key[1:])
            if key[4] != 'cross_input_ingredients' and key[2]:
                # The same condition attached to one target does not gain once
                # per downstream helper/observer. Target identities stay typed
                # by source direction; detailed observation receipts stay below.
                key = (*key[:6], ('target_context', key[2]))
        cells[key] = max(cells.get(key, 0.0), weight)
    for api in common:
        leaf = re.split(r"[.:/]", api)[-1]
        explicit_api = leaf in guidance["api_names"]
        api_terms = _terms(api) & guidance["terms"]
        for left in a["operations"][api]:
            bridges = left["target_bridges"]
            for right in b["operations"][api]:
                lr, rr = left["roles"], right["roles"]
                changed = tuple(kind for kind, field in (
                    ("input", "input_roles"), ("embedded", "embedded_relations"),
                    ("observation", "observation_roles"), ("phase", "receiver_phase")
                    ) if lr[field] != rr[field])
                if (source_relations or target_relations) and lr['input_conditions'] != rr['input_conditions']:
                    changed += ('input_conditions',)
                if not changed:
                    continue
                public_anchors = tuple(sorted({"A:" + bridge["target"] for bridge in bridges}
                                              | {"B:" + bridge["target"] for bridge in right["target_bridges"]}))
                cross_support = []
                if source_relations:
                    left_config = [fact for fact in left['fact_sources']
                                   if fact[0] == 'configuration_choice' and len(fact[2]) == 1]
                    right_config = [fact for fact in right['fact_sources']
                                    if fact[0] == 'configuration_choice' and len(fact[2]) == 1]
                    relevance = (set().union(*left['terms'].values(), *right['terms'].values())
                                 | a['name_terms'] | b['name_terms']) & guidance['terms']
                    for left_fact in left_config:
                        for right_fact in right_config:
                            if left_fact == right_fact:
                                continue
                            key = (('structured_input_contrast',), api, public_anchors,
                                   'concrete_relation', 'cross_input_ingredients', (left_fact, right_fact))
                            add(key, 1.0 + sum(weights[term] for term in relevance), left, right)
                            if collect_evidence:
                                cross_support.append({'A_fact': left_fact, 'A_clauses': (),
                                                      'A_source_ranges': left['fact_sources'][left_fact],
                                                      'B_fact': right_fact, 'B_clauses': (),
                                                      'B_source_ranges': right['fact_sources'][right_fact]})
                for left_fact in left["public_facts"]:
                    for right_fact in right["public_facts"]:
                        if left_fact == right_fact:
                            continue
                        left_clauses = left["fact_clauses"][left_fact]
                        right_clauses = right["fact_clauses"][right_fact]
                        clause_source = ("public_ingredients", left_clauses, right_clauses)
                        terms = (left["fact_terms"][left_fact] | right["fact_terms"][right_fact]) & guidance["terms"]
                        weight = sum(weights[term] for term in terms)
                        weight += 0.5 * sum(weights[term] for term in a["name_terms"] | b["name_terms"])
                        relation_key = (clause_source, api, public_anchors, "concrete_relation", "cross_input_ingredients",
                                        (left_fact, right_fact))
                        add(relation_key, weight, left, right)
                        if collect_evidence:
                            cross_support.append({"A_fact": left_fact, "A_clauses": left_clauses,
                                                  "A_source_ranges": left["fact_sources"][left_fact],
                                                  "B_fact": right_fact, "B_clauses": right_clauses,
                                                  "B_source_ranges": right["fact_sources"][right_fact]})
                if collect_evidence and cross_support:
                    matches.append({"clause": None, "api": api, "changed_roles": changed,
                                    "A_profile": lr["profile"], "B_profile": rr["profile"],
                                    "A_terms": tuple(sorted(set().union(*(left["fact_terms"][fact] for fact in left["public_facts"])))),
                                    "B_terms": tuple(sorted(set().union(*(right["fact_terms"][fact] for fact in right["public_facts"])))),
                                    "A_target_bridges": _bridge_receipts(bridges, guidance["terms"]),
                                    "B_target_bridges": _bridge_receipts(right["target_bridges"], guidance["terms"]),
                                    "concrete_relation_support": [], "cross_input_relation_support": cross_support})
                for direction, source_row, context_row in (("A_controlled_setup_B_context", left, right),
                                                           ("B_controlled_setup_A_context", right, left)):
                    for fact in source_row["public_facts"]:
                        if fact[0] != "controlled_setup":
                            continue
                        for atom in context_row["text_predicates"]:
                            context_terms = _terms(atom[2]) & guidance["terms"]
                            context_clauses = tuple(i for i, clause in enumerate(guidance["clauses"])
                                                    if context_terms & clause["terms"])
                            clause_source = ("controlled_setup_context", source_row["fact_clauses"][fact], context_clauses)
                            weight = sum(weights[term] for term in source_row["fact_terms"][fact] | context_terms)
                            key = (clause_source, api, public_anchors, "concrete_relation", direction, fact, atom)
                            add(key, weight, left, right)
                            if collect_evidence:
                                matches.append({"clause": None, "api": api, "changed_roles": changed,
                                                "A_profile": lr["profile"], "B_profile": rr["profile"],
                                                "A_terms": (), "B_terms": (), "historical_context": atom,
                                                "concrete_relation_support": [{"direction": direction, "fact": fact,
                                                    "profile": source_row["roles"]["profile"],
                                                    "source_ranges": source_row["fact_sources"][fact],
                                                    "context_profile": context_row["roles"]["profile"]}],
                                                "cross_input_relation_support": [],
                                                "A_target_bridges": _bridge_receipts(bridges, guidance["terms"]),
                                                "B_target_bridges": _bridge_receipts(right["target_bridges"], guidance["terms"])})
                for number, clause in enumerate(guidance["clauses"]):
                    allowed = clause["terms"]
                    left_roles = {kind: terms & allowed for kind, terms in left["terms"].items()}
                    right_roles = {kind: terms & allowed for kind, terms in right["terms"].items()}
                    target_terms = set().union(*(bridge["terms"] for bridge in bridges)) & allowed
                    left_source = set().union(*left_roles.values()) | target_terms
                    right_source = set().union(*right_roles.values())
                    left_name = a["name_terms"] & allowed
                    right_name = b["name_terms"] & allowed
                    left_terms = left_source | left_name
                    right_terms = right_source | right_name
                    if not left_terms or not right_terms:
                        continue
                    # A clause must contribute a difference, not only a shared
                    # generic word such as "compiled" on both endpoints.
                    complementary = left_terms ^ right_terms
                    if not complementary and not explicit_api:
                        continue
                    lexical = sum(weights[x] for x in left_source | right_source)
                    lexical += 0.5 * sum(weights[x] for x in (left_name | right_name) - (left_source | right_source))
                    lexical += sum(weights[x] for x in api_terms & allowed)
                    lexical += 1.0 if explicit_api else 0.0
                    lexical *= 1 + bool(bridges)
                    anchors = tuple(sorted({"A:" + bridge["target"] for bridge in bridges if bridge["terms"] & allowed}
                                           | {"B:" + bridge["target"] for bridge in right["target_bridges"] if bridge["terms"] & allowed}))
                    key = (number, api, anchors, "lexical_context", changed,
                           tuple((kind, tuple(sorted(terms))) for kind, terms in sorted(left_roles.items())),
                           tuple((kind, tuple(sorted(terms))) for kind, terms in sorted(right_roles.items())),
                           tuple(sorted(left_name)), tuple(sorted(right_name)))
                    add(key, lexical / len(changed), left, right)
                    # The concrete relation remains attached to the row whose
                    # input recipe actually reaches its literal source ranges.
                    # Program names influence weight, never relation identity.
                    relation_support = []
                    for direction, source_row, context_row in (
                            ("A_embedded_B_context", left, right),
                            ("B_embedded_A_context", right, left)):
                        source, context = source_row["roles"], context_row["roles"]
                        for fact in source_row["clause_facts"][number]:
                            source_kind = "input_condition" if fact[0] in {"field_choice", "dispatch_choice", "configuration_choice"} else fact[0]
                            source_direction = direction.replace("embedded", source_kind) if source_kind in {"host_provider", "controlled_setup", "input_condition"} else direction
                            for atom in context_row["context_atoms"]:
                                relation_key = (number, api, anchors, "concrete_relation", source_direction, fact, atom)
                                add(relation_key, lexical, left, right)
                            if collect_evidence:
                                relation_support.append({"direction": source_direction, "fact": fact,
                                                         "profile": source["profile"],
                                                         "source_ranges": source_row["fact_sources"][fact],
                                                         "context_profile": context["profile"]})
                    if collect_evidence:
                        matches.append({"clause": number, "api": api, "changed_roles": changed,
                                    "A_terms": tuple(sorted(left_terms)), "B_terms": tuple(sorted(right_terms)),
                                    "A_profile": lr["profile"], "B_profile": rr["profile"],
                                    "A_input_source_ranges": lr["source_ranges"],
                                    "B_input_source_ranges": rr["source_ranges"],
                                    "concrete_relation_support": relation_support,
                                    "cross_input_relation_support": [],
                                    "A_target_bridges": _bridge_receipts(bridges, allowed),
                                    "B_target_bridges": _bridge_receipts(right["target_bridges"], allowed)})
    return {"cells": cells, "matches": matches, 'target_cells': target_cells, 'direct_cells': direct_cells,
            'target_receipts': list(target_receipts.values()),
            "priority": sum(cells.values())}


def rank_program_pairs(programs, analyses, pairs, guidance, *, budget=100, source_relations=False,
                       source_effects=None, concrete_first=False, novel_relations=False,
                       parameter_relations=None, callback_connections=None):
    """Select concrete pairs by public joint relation coverage, then raw factors.

    ``pairs`` use the search module's index fields ``a``, ``b``, ``common``,
    ``bits`` and ``bytes``. The returned indices refer to this exact list.
    Maximize sum_group sqrt(covered_weight / total_weight). A group is one
    actual target/API and a typed source relation role. No namespace receives a
    fixed priority. Original exact factor gain breaks ties and fills exhausted
    relation coverage; each selected record has exactly one host direction.
    """
    prepared, weights = prepare_program_guidance(programs, analyses, guidance, source_relations=source_relations)
    callback_connections = {} if callback_connections is None else callback_connections
    callback_cells = [{row['relation_key']: row for row in callback_connections.get(index, [])}
                      for index in range(len(pairs))]
    effects = (None if source_effects is None else
               prepare_effect_guidance(prepared, source_effects, guidance))
    parameter_features = (None if parameter_relations is None or not parameter_relations['targets'] else
                          [parameter_program_features(program, parameter_relations)
                           for program in programs])
    parameter_cells = []
    effect_cells, effect_weights, pair_targets, pair_direct = [], {}, [], []
    cell_ids, group_ids = {}, {}
    cell_weights, cell_groups, pair_cells, concrete_cells = [], [], [], []
    for pair in pairs:
        a, b = pair['a'], pair['b']
        parameter_cells.append({} if parameter_features is None else parameter_pair_cells(
            programs[a], programs[b], parameter_features[a], parameter_features[b]))
        local_effects = ({} if effects is None else pair_effect_guidance(
            effects['programs'][pair['a']], effects['programs'][pair['b']], effects)['cells'])
        effect_cells.append(local_effects)
        effect_weights.update(local_effects)
        joint = pair_guidance(prepared[pair["a"]], prepared[pair["b"]], pair["common"],
                              guidance, weights, collect_evidence=False, source_relations=source_relations,
                              target_relations=novel_relations)
        local = joint['cells']
        pair_targets.append(joint['target_cells'])
        pair_direct.append(joint['direct_cells'])
        references = []
        for cell, weight in local.items():
            if cell not in cell_ids:
                cell_ids[cell] = len(cell_weights)
                group = _source_group(cell) if source_relations else _coverage_group(cell)
                if group not in group_ids:
                    group_ids[group] = len(group_ids)
                cell_groups.append(group_ids[group])
                cell_weights.append(weight)
                concrete_cells.append(cell[3] == 'concrete_relation')
            identity = cell_ids[cell]
            cell_weights[identity] = max(cell_weights[identity], weight)
            references.append(identity)
        pair_cells.append(tuple(references))
        del local
    totals = [0.0] * len(group_ids)
    for identity, weight in enumerate(cell_weights):
        totals[cell_groups[identity]] += weight
    # Selection needs only the interned identities. Original source support is
    # reconstructed for the chosen concrete pairs below.
    del cell_ids, group_ids
    covered_cells, covered_bits, chosen = set(), 0, set()
    covered_effects, covered_targets = set(), set()
    covered_parameters = set()
    covered_callbacks = set()
    covered_weights = [0.0] * len(totals)
    endpoints = {(pair["a"], pair["b"]): index for index, pair in enumerate(pairs)}

    def marginal(index, *, concrete=False):
        added = defaultdict(float)
        for identity in pair_cells[index]:
            if identity in covered_cells or (concrete and not concrete_cells[identity]):
                continue
            added[cell_groups[identity]] += cell_weights[identity]
        return sum(math.sqrt((covered_weights[group] + weight) / totals[group])
                   - math.sqrt(covered_weights[group] / totals[group]) for group, weight in added.items())

    def effect_gain(index):
        return sum(effect_weights[cell] for cell in effect_cells[index] if cell not in covered_effects)

    def concrete_gain(index):
        if novel_relations:
            return len(pair_targets[index] - covered_targets)
        return marginal(index, concrete=True) if concrete_first else 0.0

    def direct_gain(index):
        return len(pair_direct[index] - covered_targets)

    def source_link_order(index):
        fresh = [receipt for key, receipt in parameter_cells[index].items()
                 if key not in covered_parameters]
        callbacks = set(callback_cells[index]) - covered_callbacks
        if not fresh and not callbacks:
            return (0, 0, 0, 0, 0)
        host = programs[pairs[index]['a']]['id']
        return (-len(fresh) - len(callbacks), -sum(bool(row['producer_alignment']) for row in fresh) - len(callbacks),
                sum(row['provider'] != host for row in fresh),
                min((abs(row['mutation']['delta']) for row in fresh), default=0), pairs[index]['bytes'])

    heap = [(source_link_order(i), -effect_gain(i), -direct_gain(i), -concrete_gain(i), -marginal(i), -p["bits"].bit_count(), p["bytes"], i)
            for i, p in enumerate(pairs)]
    heapq.heapify(heap)
    choices, evidence = [], []
    while heap and len(choices) < budget:
        *_, cost, index = heapq.heappop(heap)
        if index in chosen:
            continue
        relation_gain = marginal(index)
        source_gain = effect_gain(index)
        source_relation_gain = concrete_gain(index)
        public_target_gain = direct_gain(index)
        raw_gain = (pairs[index]["bits"] & ~covered_bits).bit_count()
        source_priority = source_link_order(index)
        order = (source_priority, -source_gain, -public_target_gain, -source_relation_gain, -relation_gain, -raw_gain, cost, index)
        if heap and order > heap[0]:
            heapq.heappush(heap, order)
            continue
        if not source_priority[0] and not source_gain and not relation_gain and not raw_gain:
            break
        chosen.add(index)
        reverse = endpoints.get((pairs[index]["b"], pairs[index]["a"]))
        # A selected record has exactly one host. Skipping duplicate material
        # in the opposite host direction does not cover that direction's work.
        if reverse is not None:
            chosen.add(reverse)
        for identity in pair_cells[index]:
            if identity not in covered_cells:
                covered_weights[cell_groups[identity]] += cell_weights[identity]
                covered_cells.add(identity)
        covered_bits |= pairs[index]["bits"]
        covered_effects.update(effect_cells[index])
        covered_targets.update(pair_targets[index])
        new_parameters = [receipt for key, receipt in parameter_cells[index].items()
                          if key not in covered_parameters]
        covered_parameters.update(parameter_cells[index])
        new_callbacks = [receipt for key, receipt in callback_cells[index].items()
                         if key not in covered_callbacks]
        covered_callbacks.update(callback_cells[index])
        choices.append((index, raw_gain))
        selected_guidance = pair_guidance(prepared[pairs[index]['a']], prepared[pairs[index]['b']],
                                          pairs[index]['common'], guidance, weights,
                                          source_relations=source_relations, target_relations=novel_relations)
        evidence.append({"pair": index, "normalized_relation_gain": relation_gain,
                         "source_effect_gain": source_gain,
                         "concrete_relation_gain": source_relation_gain,
                         'direct_public_target_gain': public_target_gain,
                         "exact_secondary_gain": raw_gain,
                         "covered_search_directions": [index],
                         "matches": selected_guidance['matches'],
                         'target_relation_receipts': selected_guidance['target_receipts'],
                         'source_effect_matches': []})
        evidence[-1]['source_parameter_matches'] = new_parameters
        evidence[-1]['source_callback_matches'] = new_callbacks
        if effects is not None:
            evidence[-1]['source_effect_matches'] = pair_effect_guidance(
                effects['programs'][pairs[index]['a']], effects['programs'][pairs[index]['b']],
                effects, collect_evidence=True)['matches']
    return {"choices": choices, "covered": covered_bits, "evidence": evidence,
            "public_relation_cells": len(cell_weights), 'source_effect_cells': len(effect_weights),
            'target_relation_cells': len(set().union(*pair_targets)),
            'source_parameter_cells': len(set().union(*(set(row) for row in parameter_cells))),
            'source_callback_cells': len(set().union(*(set(row) for row in callback_cells))),
            'source_parameter_unresolved': ([] if parameter_features is None else
                [{'program': program['id'], **issue}
                 for program, features in zip(programs, parameter_features)
                 for issue in features['unresolved']])}


def prepare_effect_guidance(prepared, footprint, guidance):
    consumers = {row['configuration_key']: row for row in footprint['consumers']}
    changed_owners = {row['owner'] for row in footprint['target_entry_definitions']
                      if row['owner'] is not None}
    targets = {key for key, row in consumers.items() if row['type'] in changed_owners}
    terms = {key: (_terms(row['type']) | set().union(*(
        _terms(footprint['definition_summaries'][identity]['definition']['name'])
        for identity in row['footprint']['definitions'])))
        & guidance['terms'] for key, row in consumers.items()}
    counts = Counter(term for values in terms.values() for term in values)
    relevance = {key: 1 + sum(math.log1p(len(consumers) / counts[term]) for term in values)
                 for key, values in terms.items()}
    programs = []
    for program in prepared:
        configurations = defaultdict(list)
        owners = defaultdict(list)
        candidates = []
        for api, rows in program['operations'].items():
            for row in rows:
                for fact, spans in row['fact_sources'].items():
                    if fact[0] != 'configuration_choice' or len(fact[2]) != 1:
                        continue
                    key = fact[2][0]
                    if key not in consumers or fact[3] in {('boolean', False), ('null', None)}:
                        continue
                    candidates.append((api, row, key, spans))
                    for span in spans:
                        owners[tuple(span)].append((api, row))
        for api, row, key, spans in candidates:
            dependencies = set(row['roles']['input_operation_ranges'])
            # A later observer may repeat the producer's full input recipe.
            # Match the exact source fact span, then retain its first consumer,
            # as in the material-port configuration ownership projection.
            owned = tuple(span for span in spans if not any(
                other is not row and any((other_api, *location) in dependencies
                                        for location in other['roles']['operation_ranges'])
                for other_api, other in owners[tuple(span)]))
            if not owned:
                continue
            predicates = tuple(fact for fact in row['roles']['embedded_relations']
                               if fact[0] == 'input_selector_relation')
            configurations[key].append({'api': api, 'profile': row['roles']['profile'],
                                        'literal_ranges': owned, 'predicates': predicates})
        programs.append(dict(configurations))
    return {'programs': programs, 'consumers': consumers, 'targets': targets,
            'relevance': relevance}


def pair_effect_guidance(a, b, prepared, *, collect_evidence=False):
    cells, matches = {}, []
    for target in sorted(prepared['targets'] & a.keys()):
        for donor in sorted(b.keys() - {target}):
            consumer = prepared['consumers'][donor]
            fields = consumer['target_read_consumer_write_overlap']
            if not fields:
                continue
            predicates = set().union(*(set(row['predicates']) for row in a[target]))
            # An input without a parsed selector remains an operation context.
            # This is a retrieval distinction, not an inferred path predicate.
            if not predicates:
                predicates = {('operation_context',)}
            for predicate in predicates:
                for field in fields:
                    cells[target, predicate, donor, field] = prepared['relevance'][donor]
            if collect_evidence:
                matches.append({'target_configuration': target, 'donor_configuration': donor,
                                'A_inputs': a[target], 'B_inputs': b[donor],
                                'shared_typed_fields': fields,
                                'source_consumer': consumer['type']})
    return {'cells': cells, 'matches': matches}
