"""Concrete validation-program search before oracle inference.

Programs retain exact source ranges. Normalized input/setup and observation
profiles share selection work; they do not establish execution equivalence.
"""

from collections import defaultdict
import collections
import hashlib
import heapq
import math
from pathlib import Path
import re
from time import perf_counter

from .anchors import _call_name, _parser, js_test_registration, rust_macro_calls
from .regions import COMMENTS, _decode_literal
from .program_ranking import rank_program_pairs
from .callback_relations import callback_relations
from .program_bindings import GoBindings, JavaScriptBindings
from .program_source_facts import SourceFacts
from .program_relations import project_role, program_relations, _embedded_facets
from .material_opportunities import material_source_facts, select_material_candidates
from .callback_source_relations import recover_callback_donors
from .source_declaration_links import recover_declaration_donors, link_go_imported_constants
from .python_source_links import recover_python_declarations
from .source_rust_links import link_rust_program_sources
from .source_return_ports import recover_return_ports
from .go_call_sites import closed_call_sites
from .uniform_search import rank_uniform_programs
from .rust_footprints import imports as rust_imports
from .directed_index import (
    _grammar,
    _aliases,
    _canonical,
    DECLARATIONS,
    ANONYMOUS,
    ASSIGNMENTS,
)

SCOPE_NODES = DECLARATIONS | ANONYMOUS
REF = {"identifier", "type_identifier", "package_identifier"}
SELECTORS = {"field_identifier", "property_identifier"}
NUM = {"integer", "integer_literal", "int_literal", "number", "float", "float_literal"}
STRING = {
    "string",
    "string_literal",
    "raw_string_literal",
    "interpreted_string_literal",
    "template_string",
}
FRAMEWORK = re.compile(
    r"^(?:pytest(?:\.|$)|unittest(?:\.|$)|(?:[^/]+/)*testify/(?:assert|require)(?:\.|$)|@jest/globals(?:\.|$)|vitest(?:\.|$)|insta(?:\.|::)(?:assert_))"
)
PROGRAM_ASSIGNMENTS = ASSIGNMENTS | {"assignment_statement", "assignment_expression", "augmented_assignment", "receive_statement", "const_spec"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _tuple_tree(value):
    """Freeze recipe containers and reuse existing immutable subtrees."""
    if not isinstance(value, (list, tuple)):
        return value
    frozen = tuple(map(_tuple_tree, value))
    return value if isinstance(value, tuple) and value == frozen else frozen


def program_profile(p, *, collect_material_facts=False, relation_projections=None,
                    field_bindings=None, fixture_context=None, map_read_states=None, call_sites=()):
    """Keep serialized profiles; optionally seed this run's pure role cache.

    The cache shares structural projection work, never program/source identity
    or attachments. Nested historical predicates retain their existing format.
    ``occurrences`` references each grouped API/profile without repeating its
    recipe. Its input slots carry recursive static provider, literal and fact
    ranges; observations
    locate existing syntax/may-flow roles, not proven executions or direct flow.
    ``source_indices`` preserves that occurrence's contribution to the grouped
    operation_sources arrays, including setup and callback input conditions.
    ``scalar_literals`` records scalar nodes already visited by the same input
    recipe; their source positions do not participate in profile grouping.
    ``input_expressions`` locates each actual argument, receiver or callable.
    These are syntax cuts, independent of the recursive provider summaries.
    ``local_return_instances`` supplements Go rows with callsite-bound provider
    inputs and explicit return paths to exact consumer slots. It does not alter
    the grouped static profiles or establish dynamic/path equivalence.
    ``field_bindings`` optionally maps Go fixture field-read byte ranges to
    ground scalar value ranges from one row in this same text. The fixture
    extractor owns lexical identity and read-only checks. Dynamic initializers
    are outside this interface: their evaluation context cannot move to a read.
    ``fixture_context`` supplies that instance's loop/row source ranges. Its
    range-loop context uses the selected row's fields instead of the full table.
    Operation coordinates stay original; field/value receipts remain separate.
    ``map_read_states`` optionally supplies source-only Go map snapshots keyed
    by original identifier-read spans. Known keys use their current explicit
    value source; uncertain keys remain unknown. Historical values and effect
    receipts stay in the returned sidecar, never substituted as current values.
    This does not resolve callback activation or merge distinct helper callers.
    All ranges and scopes use UTF-8 offsets in the closed program text.
    """
    def role_repr(value, *, observation=False):
        representation = repr(value)
        if relation_projections is not None:
            key = observation, representation
            if key not in relation_projections:
                relation_projections[key] = project_role(value, observation=observation)
        return representation

    raw = p["text"].encode()
    grammar = _grammar(p['path'])
    if grammar is None:
        # A recorded executable input remains a material even when its own
        # language has no parser. Do not interpret it as TypeScript.
        result = {'operations': {}, 'operation_sources': {}, 'occurrences': [],
                  'callback_links': [], 'local_return_instances': [],
                  'issues': [{'kind': 'unsupported_source_format', 'path': p['path']} ]}
        if collect_material_facts:
            result['material_source_facts'] = {'records': [], 'issues': result['issues']}
        return result
    source_facts = SourceFacts(raw, p["path"])
    root = _parser(grammar).parse(raw).root_node
    bound_sites = closed_call_sites(p, call_sites) if call_sites and p['path'].endswith('.go') else {}

    def bound_call(node):
        if not bound_sites:
            return None
        site = bound_sites.get((node.start_byte, node.end_byte))
        return site if site is not None and site['ast_type'] == node.type else None

    def is_call(node):
        return node.type in {'call', 'call_expression', 'new_expression'} or bound_call(node) is not None

    def call_function(node):
        return (node.child_by_field_name('type') if bound_call(node) is not None and node.type == 'type_conversion_expression'
                else node.child_by_field_name('function') or node.child_by_field_name('constructor'))

    def call_values(node):
        if bound_call(node) is not None and node.type == 'type_conversion_expression':
            return [node.child_by_field_name('operand')]
        args = node.child_by_field_name('arguments')
        if args is None:
            return []
        # In Python f(x for x in xs) the generator itself occupies the
        # arguments field. Its body and clauses belong to one input slot.
        if args.type == 'generator_expression':
            return [args]
        return [value for value in args.named_children if value.type not in COMMENTS]

    def call_receiver(node):
        fn = call_function(node)
        return (None if fn is None or bound_call(node) is not None else
                fn.child_by_field_name('object') or fn.child_by_field_name('value') or fn.child_by_field_name('operand'))

    def type_arguments(node):
        site = bound_call(node)
        return ([] if site is None else [root.descendant_for_byte_range(a, b - 1)
                                        for a, b in site['type_argument_ranges']])
    javascript = p["path"].endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"))
    language_bindings = (GoBindings(raw, root) if p["path"].endswith(".go") else
                         JavaScriptBindings(raw, root) if javascript else None)
    nodes = []
    todo = [root]
    imports = []
    while todo:
        n = todo.pop()
        nodes.append(n)
        todo.extend(reversed(n.named_children))
        if n.type in {
            "import_statement",
            "import_from_statement",
            "import_spec",
            "use_declaration",
        }:
            imports.append(raw[n.start_byte : n.end_byte].decode())
    # A fixture instance supplies source-backed reads and values from one row.
    # Keeping the original tree preserves call locations and literal provenance.
    # The fixture extractor owns binding/immutability checks; this entry resolves
    # its byte ranges once. It does not trust historical expected values.
    if field_bindings is not None or map_read_states is not None:
        located = {(n.start_byte, n.end_byte): n for n in nodes}
    if map_read_states is not None and not p['path'].endswith('.go'):
        raise ValueError('Map read states currently support Go')
    if field_bindings is not None:
        if not p['path'].endswith('.go'):
            raise ValueError('Fixture field bindings currently support Go')
        if fixture_context is None:
            raise ValueError('Fixture field bindings require their loop/row context')
        field_values = {tuple(use): located[tuple(value)] for use, value in field_bindings.items()}
    else:
        field_values = {}
    macro_entries = rust_macro_calls(raw, root) if p["path"].endswith(".rs") else []
    macro_basis = {}
    macro_unresolved = []
    literal_issues = []
    binding_issues = []
    literal_profiles = {}
    active_input_sources, active_input_calls = set(), set()
    active_scalar_sources = set()
    active_input_relations = set()
    active_macro_inputs, macro_literals = set(), {}
    input_provenance_frames, input_provenance_definitions = [], {}

    def provenance_frame():
        return {'operation_ranges': set(), 'literal_ranges': set(),
                'input_relations': set(), 'references': set()}

    def provenance_add(kind, values):
        for frame in input_provenance_frames:
            frame[kind].update(values)

    def provenance_slots(frames):
        # Definitions may be shared by several argument slots. Resolve their
        # memo references for every slot, including cyclic may-recipes.
        result = []
        for slot, frame in frames:
            owned = {kind: set(frame[kind]) for kind in
                     ('operation_ranges', 'literal_ranges', 'input_relations')}
            pending, visited = list(frame['references']), set()
            while pending:
                reference = pending.pop()
                if reference in visited:
                    continue
                visited.add(reference)
                supplied = input_provenance_definitions[reference]
                for kind in owned:
                    owned[kind].update(supplied[kind])
                pending.extend(supplied['references'] - visited)
            result.append({'slot': slot, **{kind: sorted(values, key=repr)
                                           for kind, values in owned.items()}})
        return result

    macro_binding_nodes = []
    if macro_entries:
        macro_ranges = {tuple(entry['macro_range']) for entry in macro_entries}
        shadow = bytearray(raw)
        for n in nodes:
            if n.type == "macro_invocation" and (n.start_byte, n.end_byte) in macro_ranges:
                macro = n.child_by_field_name("macro")
                if macro is not None:
                    position = raw.find(b"!", macro.end_byte, n.end_byte)
                    if position != -1:
                        shadow[position] = 32
                    tree = next(child for child in n.named_children if child.type == 'token_tree')
                    # Braced/bracketed macro arguments are token groups, not
                    # struct/index syntax. Project their delimiters at the
                    # same byte positions so neighbouring scopes stay intact.
                    shadow[tree.start_byte] = ord('(')
                    shadow[tree.end_byte - 1] = ord(')')
        shadow_root = _parser(_grammar(p["path"])).parse(bytes(shadow)).root_node
        pending = [shadow_root]
        hidden = {}
        while pending:
            n = pending.pop()
            pending.extend(n.named_children)
            if n.type == "call_expression":
                hidden[(n.start_byte, n.end_byte)] = n
            if (n.type in SCOPE_NODES | PROGRAM_ASSIGNMENTS
                    | {'for_expression', 'use_declaration', 'let_condition', 'match_arm'}
                    and not n.has_error
                    and any(start <= n.start_byte and n.end_byte <= end
                            for start, end in macro_ranges)):
                macro_binding_nodes.append(n)
        original_scopes = {(node.type, node.start_byte, node.end_byte) for node in nodes
                           if node.type in SCOPE_NODES}
        for entry in macro_entries:
            n = hidden.get(tuple(entry["range"]))
            if n is None or n.has_error:
                macro_unresolved.append({**entry, 'reason': 'macro_projection_syntax_unresolved'})
                continue
            owner = n.parent
            coherent = True
            while owner is not None:
                if owner.type in SCOPE_NODES:
                    inside = any(start <= owner.start_byte and owner.end_byte <= end
                                 for start, end in macro_ranges)
                    if ((inside and owner.has_error) or
                            not inside and (owner.type, owner.start_byte, owner.end_byte) not in original_scopes):
                        coherent = False
                        break
                owner = owner.parent
            if not coherent:
                macro_unresolved.append({**entry, 'reason': 'macro_projection_scope_unresolved'})
                continue
            nodes.append(n)
            macro_basis[n.id] = entry
    # Macro tokens expose calls separately from ordinary syntax. Their full
    # local binding context is still needed to avoid borrowing an unrelated
    # outer helper. This does not add projected calls to the operation domain.
    binding_nodes = nodes
    if macro_binding_nodes:
        merged = {(node.type, node.start_byte, node.end_byte): node for node in nodes}
        merged.update({(node.type, node.start_byte, node.end_byte): node
                       for node in macro_binding_nodes})
        binding_nodes = list(merged.values())
    aliases = _aliases(imports)

    def text(n):
        return "" if n is None else raw[n.start_byte : n.end_byte].decode()

    scope_cache = {None: (None, 0, len(raw))}

    def scope(n):
        # Siblings often walk back through the same expression to the same owner.
        # Only scope membership is invariant across these traversals.
        key = n.id if n is not None else None
        if key in scope_cache:
            return scope_cache[key]
        path = []
        while key not in scope_cache:
            if n.type in SCOPE_NODES:
                scope_cache[key] = (n.type, n.start_byte, n.end_byte)
                break
            path.append(key)
            n = n.parent
            key = n.id if n is not None else None
        owner = scope_cache[key]
        for child in path:
            scope_cache[child] = owner
        return owner

    refs_cache = {}

    def reference_key(name, node):
        return name if language_bindings is None else language_bindings.key(name, node)

    def declared_here(node):
        return (node.type in {"short_var_declaration", "var_spec", "const_spec", "type_spec", "type_alias", "variable_declarator"}
                or javascript and node.type == "for_in_statement" and node.child_by_field_name("kind") is not None
                or node.type in {"range_clause", "receive_statement"}
                and any(child.type == ":=" for child in node.children))

    def definition_key(name, node, owner=None):
        if language_bindings is not None:
            return language_bindings.key(name, node, declaration=declared_here(node))
        return (scope(node) if owner is None else owner, name)

    def bound_values(left, statement):
        if language_bindings is None:
            return bindings(left)
        return {language_bindings.key(name, statement, declaration=declared_here(statement))
                for name in bindings(left) if name != "_" or javascript}

    def refs(n):
        if n.id in refs_cache:
            return refs_cache[n.id]
        out = set()
        pending = [n]
        while pending:
            x = pending.pop()
            if x.type in REF:
                out.add(reference_key(text(x), x))
            elif bound_call(x) is not None:
                pending.extend(call_values(x))
            else:
                pending.extend(x.named_children)
        refs_cache[n.id] = out
        return out

    def bindings(n):
        if n is None:
            return set()
        if n.type in REF or n.type == "shorthand_property_identifier_pattern":
            return {text(n)}
        if n.type in {"pair_pattern", "assignment_pattern", "object_assignment_pattern"}:
            return bindings(n.child_by_field_name("value") or n.child_by_field_name("left"))
        if n.type in {
            "attribute",
            "member_expression",
            "selector_expression",
            "field_expression",
            "subscript",
            "index_expression",
        }:
            return set()
        return set().union(*(bindings(child) for child in n.named_children))

    callname_cache = {}

    def callname(n):
        if n.id not in callname_cache:
            callname_cache[n.id] = resolve_callname(n)
        return callname_cache[n.id]

    def resolve_callname(n):
        if bound_call(n) is not None:
            return bound_call(n)['nominal']
        short = _call_name(raw, n)
        fn = (
            n.child_by_field_name("function")
            or n.child_by_field_name("constructor")
            or n.child_by_field_name("macro")
        )
        spelling = text(fn) if fn else short
        if spelling is None:
            return None
        short = short or spelling
        head = spelling.replace("::", ".").split(".")[0]
        canonical = (_canonical(spelling, aliases)
                     if head in aliases and not locally_bound(head, n) else short)
        return canonical

    def domain(api):
        return api is not None and not FRAMEWORK.search(api)

    def observation_term(node, names, selector=False):
        """Keep a historical predicate and expected literals without trusting it."""
        node = field_values.get((node.start_byte, node.end_byte), node)
        if node.type in SELECTORS:
            return [node.type, text(node)]
        if node.type in REF:
            return [
                node.type,
                text(node) if selector else names.setdefault(text(node), len(names)),
            ]
        if node.type in NUM | STRING | {"none", "null", "true", "false"}:
            return [node.type, text(node)]
        children = []
        for number, child in enumerate(node.children):
            role = node.field_name_for_child(number)
            if child.is_named:
                children.append(
                    [
                        role,
                        observation_term(
                            child,
                            names,
                            selector
                            or role
                            in {
                                "function",
                                "constructor",
                                "attribute",
                                "field",
                                "property",
                                "key",
                                "name",
                            },
                        ),
                    ]
                )
            elif text(child).strip():
                children.append(["token", text(child)])
        return [node.type, children]

    def assignment_operator(node):
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        operator = node.child_by_field_name("operator")
        return text(operator) if operator is not None else (
            raw[left.end_byte:right.start_byte].decode().strip()
            if left is not None and right is not None else "=")

    def evaluation_position(node):
        """An assignment RHS reads the binding state before that assignment."""
        position, parent = node.start_byte, node.parent
        owner = scope(node)
        while parent is not None and scope(parent) == owner:
            if parent.type in PROGRAM_ASSIGNMENTS:
                right = parent.child_by_field_name("right") or parent.child_by_field_name("value")
                if right is not None and right.start_byte <= node.start_byte and node.end_byte <= right.end_byte:
                    position = parent.start_byte
            parent = parent.parent
        return position

    # Reaching provider within an original lexical scope; unknown stores remain references.
    definitions = collections.defaultdict(list)
    for n in nodes:
        if n.type in PROGRAM_ASSIGNMENTS:
            left = (
                n.child_by_field_name("left")
                or n.child_by_field_name("name")
                or n.child_by_field_name("pattern")
            )
            right = n.child_by_field_name("right") or n.child_by_field_name("value")
            if left is not None and right is not None:
                for name in bindings(left):
                    value = (n if n.type in {"assignment_statement", "assignment_expression", "augmented_assignment"}
                             and assignment_operator(n) != "=" else right)
                    definitions[definition_key(name, n)].append((n.start_byte, value, n))
        elif n.type in {
            "range_clause",
            "for_in_clause",
            "for_in_statement",
            "for_statement",
            "for_expression",
        }:
            left = n.child_by_field_name("left") or n.child_by_field_name("pattern")
            right = n.child_by_field_name("right") or n.child_by_field_name("value")
            if left is not None and right is not None:
                for name in bindings(left):
                    definitions[definition_key(name, n)].append((n.start_byte, right, n))
    for n in nodes:
        if n.type in {
            "class_definition",
            "class_declaration",
            "struct_item",
            "type_declaration",
            "type_spec",
        }:
            declared = n.child_by_field_name("name")
            if declared is not None:
                definitions[definition_key(text(declared), n, scope(n.parent))].append((n.start_byte, n, n))
    scope_parents = {(None, 0, len(raw)): None}
    parameters, parameter_sources = set(), defaultdict(list)
    parameter_owners = {}
    helper_parameters, helper_bindings = {}, defaultdict(lambda: defaultdict(list))
    helper_arguments, helper_calls = {}, {}
    helper_nodes, helper_formals = {}, {}
    python = p["path"].endswith(".py")
    rust = p['path'].endswith('.rs')

    def rust_pattern_names(pattern):
        if pattern.type in {'identifier', 'shorthand_field_identifier'}:
            return [pattern]
        if pattern.type in {'scoped_identifier', 'type_identifier', 'scoped_type_identifier'}:
            return []
        names = []
        for child in pattern.named_children:
            if child == pattern.child_by_field_name('type'):
                continue
            names.extend(rust_pattern_names(child))
        return names

    def helper_scope(node):
        while (node.parent is not None and node.type not in SCOPE_NODES
               and not (rust and node.type == 'match_arm')
               and (python or node.type not in {"block", "statement_block", "declaration_list"})):
            node = node.parent
        return node

    def helper_identity(node):
        # The ordinary tree and a macro syntax projection share coordinates.
        return node.type, node.start_byte, node.end_byte

    for node in binding_nodes:
        if node.type in SCOPE_NODES:
            owner = (node.type, node.start_byte, node.end_byte)
            helper_nodes[owner] = node
            scope_parents[owner] = scope(node.parent)
            params = node.child_by_field_name("parameters")
            function_name = node.child_by_field_name("name")
            declared = [] if params is None else [p for p in params.named_children if p.type not in COMMENTS]
            if p['path'].endswith('.go'):
                helper_formals[owner] = [name for param in declared
                                         for name in param.children_by_field_name('name')]
            parameter_names = []
            parameter_slots = []
            positional_parameters, keyword_parameters = [], set()
            keyword_only = False
            for param in declared:
                splat = next((child for child in [param, *param.named_children]
                              if child.type in {"list_splat_pattern", "dictionary_splat_pattern"}), None)
                if python and param.type == "positional_separator":
                    keyword_parameters.clear()
                if python and (param.type == "keyword_separator" or splat is not None and splat.type == "list_splat_pattern"):
                    keyword_only = True
                names = param.children_by_field_name("name")
                binding = param.child_by_field_name("pattern")
                if rust:
                    pattern = binding if binding is not None else param
                    names = rust_pattern_names(pattern)
                    parameter_slots.append(text(pattern) if pattern.type == 'identifier' else None)
                    if names and pattern.type != 'identifier':
                        binding_issues.append({'kind': 'destructured_parameter_flow_unresolved',
                                               'projection_range': [pattern.start_byte, pattern.end_byte]})
                elif not names:
                    names = (
                        splat.named_children if python and splat is not None else [binding]
                        if binding is not None
                        else [param]
                        if param.type in REF
                        else [
                            child for child in param.named_children if child.type in REF
                        ][:1]
                    )
                for name in names:
                    parameter_names.append(text(name))
                    if python and splat is None:
                        keyword_parameters.add(text(name))
                        if not keyword_only:
                            positional_parameters.append(text(name))
                    parameters.add((owner, text(name)))
                    if language_bindings is not None:
                        parameter_owners[language_bindings.key(text(name), name, declaration=True)] = owner
            helper_parameters[owner] = parameter_slots if rust else parameter_names
            helper_arguments[owner] = (positional_parameters, keyword_parameters)
            for name in parameter_names:
                helper_bindings[helper_identity(node)][name].append((node.start_byte, None))
            declaration_parent = node.parent
            if declaration_parent.type == "decorated_definition":
                declaration_parent = declaration_parent.parent
            if (function_name is not None and node.type not in ANONYMOUS
                    | {"method_declaration", "method_definition", "method_elem", "function_signature_item"}
                    and not (python and declaration_parent.type == "block"
                             and declaration_parent.parent.type == "class_definition")
                    and not (node.type == "function_item" and declaration_parent.type == "declaration_list"
                             and declaration_parent.parent.type in {"impl_item", "trait_item"})):
                container = helper_scope(node.parent)
                visible = node.end_byte if python else container.start_byte
                helper_bindings[helper_identity(container)][text(function_name)].append((visible, owner))

    # A local parameter/variable blocks an outer helper with the same spelling.
    for node in binding_nodes:
        if node.type in PROGRAM_ASSIGNMENTS:
            left = (node.child_by_field_name("left") or node.child_by_field_name("name")
                    or node.child_by_field_name("pattern"))
            if left is not None:
                for name in bindings(left):
                    helper_bindings[helper_identity(helper_scope(node))][name].append((node.end_byte, None))
        elif node.type == 'for_expression':
            body = node.child_by_field_name('body')
            for name in rust_pattern_names(node.child_by_field_name('pattern')):
                helper_bindings[helper_identity(body)][text(name)].append((body.start_byte, None))
        elif node.type == 'let_condition':
            owner = node.parent
            while owner.type not in {'if_expression', 'while_expression'}:
                owner = owner.parent
            body = owner.child_by_field_name('consequence') or owner.child_by_field_name('body')
            for name in rust_pattern_names(node.child_by_field_name('pattern')):
                helper_bindings[helper_identity(body)][text(name)].append((body.start_byte, None))
        elif node.type == 'match_arm':
            for name in rust_pattern_names(node.child_by_field_name('pattern')):
                helper_bindings[helper_identity(node)][text(name)].append((node.start_byte, None))
        elif node.type == 'use_declaration':
            container = helper_scope(node)
            for name in rust_imports(raw, container):
                helper_bindings[helper_identity(container)][name].append((container.start_byte, None))
    for call in nodes:
        if call.type not in {"call", "call_expression"}:
            continue
        callee, args = call.child_by_field_name("function"), call.child_by_field_name("arguments")
        if callee is None or callee.type != "identifier" or args is None:
            continue
        name = text(callee)
        if p["path"].endswith(".go") and language_bindings.key(name, call) != (*language_bindings.file, name):
            continue
        container = initial = helper_scope(call)
        while True:
            entries = helper_bindings[helper_identity(container)].get(name, ())
            if entries:
                visible = [row for row in entries if row[0] <= call.start_byte or container != initial]
                if rust and not visible:
                    container = helper_scope(container.parent)
                    continue
                owner = max(reversed(visible), key=lambda row: row[0])[1] if visible else None
                if owner is not None:
                    actuals = call_values(call)
                    if p['path'].endswith('.go'):
                        helper_calls[call.id] = (owner, tuple(actuals))
                    if python:
                        positional, keywords = helper_arguments[owner]
                        positions = iter(positional)
                        for value in actuals:
                            if value.type == "list_splat":
                                # Subsequent positional offsets depend on expansion.
                                positions = iter(())
                            elif value.type == "keyword_argument":
                                parameter = text(value.child_by_field_name("name"))
                                if parameter in keywords:
                                    parameter_sources[owner, parameter].append(value.child_by_field_name("value"))
                            elif value.type != "dictionary_splat":
                                parameter = next(positions, None)
                                if parameter is not None:
                                    parameter_sources[owner, parameter].append(value)
                    else:
                        for parameter, value in zip(helper_parameters[owner], actuals):
                            if parameter is not None:
                                parameter_sources[owner, parameter].append(value)
                break
            if container.parent is None:
                break
            container = helper_scope(container.parent)

    def provider(name, sc, pos, node):
        if language_bindings is not None:
            key = language_bindings.key(name, node)
            rows = [row for row in definitions[key] if row[0] < pos or
                    row[2].type == 'const_spec' and key[:-1] == language_bindings.file]
            return max(rows, key=lambda row: row[0]) if rows else None
        while sc is not None:
            rows = [row for row in definitions[(sc, name)] if row[0] < pos]
            if rows:
                return max(rows, key=lambda x: x[0])
            if (sc, name) in parameters:
                return None
            sc = scope_parents[sc]
        return None

    # The return sidecar uses unique lexical definitions, never the ordinary
    # may-recipe's latest assignment or union of all callers' actuals.
    return_environment = None
    return_issues = {}

    def return_unknown(reason, node):
        return_issues[reason, node.start_byte, node.end_byte] = {
            'kind': 'local_return_unresolved', 'reason': reason,
            'range': (node.start_byte, node.end_byte)}

    def return_definition(node):
        rows = [row for row in definitions[language_bindings.key(text(node), node)]
                if row[0] < evaluation_position(node)]
        if len(rows) != 1:
            return None
        _, value, statement = rows[0]
        if statement.type not in {'short_var_declaration', 'var_spec', 'const_spec', 'assignment_statement'}:
            return None
        if assignment_operator(statement) not in {'=', ':='}:
            return None
        left = statement.child_by_field_name('left')
        names = (left.named_children if left is not None and left.type == 'expression_list'
                 else [left] if left is not None else statement.children_by_field_name('name'))
        positions = [at for at, name in enumerate(names)
                     if name.type == 'identifier' and text(name) == text(node)]
        if len(positions) != 1:
            return None
        values = value.named_children if value.type == 'expression_list' else [value]
        if len(values) == len(names):
            return values[positions[0]], 0
        if len(values) == 1 and is_call(values[0]):
            return values[0], positions[0]
        return None

    def locally_bound(name, node):
        if javascript:
            return language_bindings.bound(name, node)
        if language_bindings is not None:
            return language_bindings.key(name, node) != (*language_bindings.file, name)
        owner = scope(node)
        while owner is not None:
            if (owner, name) in parameters or any(start < node.start_byte
                                                   for start, _, _ in definitions[(owner, name)]):
                return True
            owner = scope_parents[owner]
        return name in declared_functions

    def value_callee(function, call):
        if function is None or function.type != "identifier":
            return False
        name = text(function)
        supplied = provider(name, scope(call), evaluation_position(call), function)
        if supplied is not None:
            return supplied[1].type not in {"class_definition", "class_declaration", "struct_item", "type_spec"}
        if language_bindings is not None:
            return language_bindings.key(name, function) in parameter_owners
        owner = scope(function)
        while owner is not None:
            if (owner, name) in parameters:
                return True
            owner = scope_parents[owner]
        return False

    testing_receivers = set()
    declared_functions = set()
    for node in nodes:
        if node.type in DECLARATIONS:
            name = node.child_by_field_name("name")
            if name is not None:
                declared_functions.add(text(name))
        if node.type == "parameter_declaration":
            declared_type = text(node.child_by_field_name("type")).lstrip("*")
            if _canonical(declared_type, aliases) in {"testing.T", "testing.B", "testing.F"}:
                testing_receivers.update((scope(node), text(name))
                                         for name in node.children_by_field_name("name"))

    def testing_receiver(name, owner, node):
        actual_owner = parameter_owners.get(language_bindings.key(name, node)) if language_bindings is not None else owner
        while owner is not None:
            if (owner, name) in parameters:
                return actual_owner == owner and (owner, name) in testing_receivers
            owner = scope_parents[owner]
        return False

    def assertion_origin(origin):
        roots = {"chai.expect", "chai.assert", "chai.should", "chai.default.expect",
                 "chai.default.assert", "chai.default.should", "@jest/globals.expect",
                 "vitest.expect", "assert", "assert.default", "node:assert",
                 "assert/strict", "node:assert/strict", "test_global.expect", "test_global.assert"}
        return origin is not None and any(origin == root or origin.startswith(root + ".") for root in roots)

    def javascript_assertion_origin(node, seen=frozenset()):
        """Follow the callable/receiver chain, never the assertion's arguments."""
        if node is None or node.id in seen:
            return None
        seen = seen | {node.id}
        if node.type == "identifier":
            name = text(node)
            supplied = provider(name, scope(node), evaluation_position(node), node)
            if supplied is not None:
                return javascript_assertion_origin(supplied[1], seen)
            if not locally_bound(name, node):
                if name in aliases:
                    return aliases[name]
                if name in {"expect", "assert"}:
                    return "test_global." + name
        elif node.type == "member_expression":
            origin = javascript_assertion_origin(node.child_by_field_name("object"), seen)
            if origin is not None:
                return origin + "." + text(node.child_by_field_name("property"))
        elif node.type == "parenthesized_expression":
            return javascript_assertion_origin(node.named_children[0], seen)
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            if (text(function) == "require" and "require" not in aliases
                    and not locally_bound("require", function) and len(arguments := call_values(node)) == 1):
                module = re.fullmatch(r"['\"](chai|@jest/globals|vitest|(?:node:)?assert(?:/strict)?)['\"]",
                                      text(arguments[0]))
                if module is not None:
                    return module[1]
            origin = javascript_assertion_origin(function, seen)
            if assertion_origin(origin):
                return origin
        return None

    def subject_call(node, api):
        """Keep harness/observer calls as context, not independent join keys.

        Imported assertion packages and testing receivers establish the Go
        roles. JavaScript assertions follow their imported callable and matcher
        receiver; local project bindings with these names stay usable.
        """
        if not domain(api) or js_test_registration(raw, node):
            return False
        function = call_function(node)
        spelling = text(function)
        if p["path"].endswith(".go"):
            receiver, _, method = spelling.partition(".")
            if testing_receiver(receiver, scope(node), node):
                return False
            imported = aliases.get(receiver, "")
            if (not locally_bound(receiver, node)
                    and imported.rsplit("/", 1)[-1] in {"require", "assert"}
                    and (values := call_values(node)) and testing_receiver(text(values[0]), scope(node), node)
                    and method in {"Equal", "EqualValues", "Exactly", "NotEqual", "NoError",
                                   "Error", "ErrorIs", "ErrorAs", "Contains", "NotContains",
                                   "True", "False", "Nil", "NotNil", "Len", "Empty", "NotEmpty",
                                   "Panics", "NotPanics", "IsType", "Fail", "FailNow"}):
                return False
        if p["path"].endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")):
            if assertion_origin(javascript_assertion_origin(function)):
                return False
            name = spelling.split(".")[0]
            owner = scope(node)
            parameter_bound = False
            while owner is not None:
                parameter_bound |= (owner, name) in parameters
                owner = scope_parents[owner]
            unbound = (name not in declared_functions
                       and provider(name, scope(node), node.start_byte, node) is None
                       and not parameter_bound
                       and name not in aliases)
            if unbound and name == "require" and (values := call_values(node)) and values[0].type in STRING:
                return False
            if unbound and name in {"beforeEach", "afterEach", "beforeAll", "afterAll", "before", "after"}:
                return False
            if unbound and name in {"expect", "assert"}:
                return False
        return True

    def macro_input(node, names, sc, pos, seen, memo):
        """Retain lexical string operands without interpreting macro expansion.

        Rust token trees are not ordinary argument lists. Their string tokens
        remain candidate payloads even when a macro transforms or ignores them.
        Only a macro reached by the current recipe contributes to this row.
        """
        if node.id not in macro_literals:
            pending = [child for child in node.named_children if child.type == 'token_tree']
            literals = []
            while pending:
                child = pending.pop()
                if child.type in STRING:
                    literals.append(child)
                else:
                    pending.extend(reversed(child.named_children))
            macro_literals[node.id] = sorted(literals, key=lambda child: child.start_byte)
        name, payloads = callname(node), []
        for literal in macro_literals[node.id]:
            span = literal.start_byte, literal.end_byte
            active_input_sources.add(span)
            provenance_add('literal_ranges', (span,))
            active_macro_inputs.add((name, node.start_byte, node.end_byte, *span))
            payloads.append(shape(literal, names, sc, pos, seen, memo=memo))
        return ['macro_opaque_input', name, payloads]

    # A pure formal-parameter read may recurse to the already indexed actual
    # caller sources. Any local map effect belongs to the callee snapshot.
    forwarding_map_reads = set()
    if map_read_states is not None:
        forwarding_map_reads = {span for span, state in map_read_states.items()
            if state['definition_range'] is None and not state['history']
            and not state['read_unknown'] and not state['ownership_unknown']
            and not any(entry['known'] for entry in state['entries'])
            and language_bindings.key(text(located[span]), located[span]) in parameter_owners}

    def shape(n, names, sc, pos, seen=frozenset(), selector=False, relation=False, memo=None):
        nonlocal return_environment
        if memo is None:
            memo = {}
        if n is None:
            return "missing"
        if field_values:
            n = field_values.get((n.start_byte, n.end_byte), n)
        facts = source_facts.at(n)
        if facts:
            active_input_relations.update(facts)
            provenance_add('input_relations', facts)
        # Composite recipes consume their children, not the source text
        # of every enclosing expression.
        kind = n.type
        if kind in SELECTORS:
            return [kind, text(n)]
        if kind in REF:
            txt = text(n)
            if selector:
                return [kind, txt if locally_bound(txt, n) else _canonical(txt, aliases)]
            if txt in aliases and not locally_bound(txt, n):
                return [kind, _canonical(txt, aliases)]
            if (map_read_states is not None and (n.start_byte, n.end_byte) in map_read_states
                    and (n.start_byte, n.end_byte) not in forwarding_map_reads
                    and n.id not in seen):
                state = map_read_states[n.start_byte, n.end_byte]
                entries = []
                for entry in state['entries']:
                    if entry['known'] and not entry['present']:
                        entries.append(('absent_key', tuple(entry['key'])))
                    elif entry['known']:
                        value = located[tuple(entry['source_value_range'])]
                        source = entry['last_explicit']
                        key_node = located[tuple(source['key_range'])]
                        if source['basis'] == 'initial_map_literal':
                            owner = key_node.parent
                            while owner.type != 'keyed_element':
                                owner = owner.parent
                        else:
                            owner = located[tuple(source['assignment_range'])]
                        facts = source_facts.map_value(key_node, value, owner)
                        active_input_relations.update(facts)
                        provenance_add('input_relations', facts)
                        recipe = shape(value, names, scope(value), evaluation_position(value),
                                       seen | {n.id}, memo=memo)
                        entries.append(('known_key', tuple(entry['key']), recipe))
                    else:
                        entries.append(('unknown_key', tuple(entry['key']),
                            tuple(sorted({issue['reason'] for issue in entry['unknown']}))))
                supplied = provider(txt, sc, pos, n)
                origin = []
                if supplied is not None:
                    evaluated_at, initializer, _ = supplied
                    # A literal map's old entries are not current values. Keep
                    # a nonliteral producer recipe for its source connection.
                    unwrapped = initializer
                    while unwrapped is not None and unwrapped.type in {'expression_list', 'parenthesized_expression'} and len(unwrapped.named_children) == 1:
                        unwrapped = unwrapped.named_children[0]
                    if unwrapped is not None and unwrapped.type == 'type_assertion_expression':
                        unwrapped = unwrapped.child_by_field_name('operand')
                    if unwrapped is not None and is_call(unwrapped):
                        operation = callname(unwrapped)
                        span = (operation, unwrapped.start_byte, unwrapped.end_byte)
                        active_input_calls.add(span)
                        provenance_add('operation_ranges', (span,))
                        origin = ['producer_operation', operation]
                return ['map_at_read', state['closed'], entries, ['source_origin', origin],
                    tuple(sorted({issue['reason'] for issue in state['read_unknown']})),
                    tuple(sorted({issue['reason'] for issue in state['unknown_contents']})),
                    tuple(sorted({issue['reason'] for issue in state['ownership_unknown']}))]
            if return_environment is not None:
                binding = language_bindings.key(txt, n)
                if binding in return_environment:
                    actual, caller_environment = return_environment[binding]
                    saved = return_environment
                    return_environment = caller_environment
                    try:
                        return shape(actual, names, scope(actual), evaluation_position(actual),
                                     seen, selector, relation, memo)
                    finally:
                        return_environment = saved
            supplied = provider(txt, sc, pos, n)
            evaluated_at, init, statement = (pos, None, None) if supplied is None else supplied
            if return_environment is not None and init is not None:
                definition = return_definition(n)
                if definition is None:
                    return_unknown('non_unique_or_unsupported_input_definition', n)
                    return ['local_return_input_unresolved', 'definition']
                resolved, output_slot = definition
                # Keep the ordinary recipe's single-value assignment wrapper.
                # Resolving a tuple slot must not manufacture a new shape for
                # an otherwise unchanged local construction.
                if init.type != 'expression_list' or len(init.named_children) != 1:
                    init = resolved
                if output_slot:
                    return_unknown('input_tuple_result_not_expanded', n)
                    return ['local_return_input_unresolved', 'tuple_result', output_slot]
            owner = parameter_owners.get(language_bindings.key(txt, n)) if language_bindings is not None else sc
            if language_bindings is None:
                while owner is not None and (owner, txt) not in parameters:
                    owner = scope_parents[owner]
            if init is None and owner is not None:
                if return_environment is not None:
                    return ['parameter', names.setdefault(txt, len(names))]
                values = parameter_sources[owner, txt]
                parameter_key = ("parameter", owner, txt, selector, relation)
                if parameter_key in memo:
                    provenance_add('references', (memo[parameter_key],))
                    return ["definition_ref", memo[parameter_key]]
                if values and (owner, txt) not in seen:
                    memo[parameter_key] = len(memo)
                    tracking = bool(input_provenance_frames)
                    if tracking:
                        frame = provenance_frame()
                        input_provenance_definitions[memo[parameter_key]] = frame
                        input_provenance_frames.append(frame)
                    candidates = [shape(value, names, scope(value), evaluation_position(value),
                                        seen | {(owner, txt)}, memo=memo) for value in values]
                    if tracking:
                        input_provenance_frames.pop()
                    return [
                        "defined", ["definition", memo[parameter_key],
                        ["same_source_parameter_candidates", candidates]],
                    ]
                return ["parameter", names.setdefault(txt, len(names))]
            key = None if init is None else (init.id, selector, relation, id(return_environment))
            if key in memo:
                provenance_add('references', (memo[key],))
                return ["definition_ref", memo[key]]
            if init is not None and init.id not in seen:
                memo[key] = len(memo)
                tracking = bool(input_provenance_frames)
                if tracking:
                    frame = provenance_frame()
                    input_provenance_definitions[memo[key]] = frame
                    input_provenance_frames.append(frame)
                value = shape(init, names, scope(init), evaluated_at, seen | {init.id}, memo=memo)
                if init != statement:
                    controls = control_context(statement, scope(statement), seen | {init.id}, memo)
                    if controls:
                        value = ["controlled_definition", value, controls]
                if tracking:
                    input_provenance_frames.pop()
                return [
                    "defined",
                    ["definition", memo[key], value],
                ]
            if init is None:
                return ["unresolved_reference", txt]
            return ["value", names.setdefault(txt, len(names))]
        if kind in NUM:
            active_scalar_sources.add((n.start_byte, n.end_byte))
            return [kind, text(n)] if relation else ["$number"]
        if kind in STRING:
            txt = text(n)
            key = n.start_byte, n.end_byte
            opaque = (
                any(mark in txt for mark in ("\\n", "\n", "{", "}", ";", "<", ">"))
                or re.search(r"\b[A-Za-z_]\w*\s*\(", txt) is not None
            )
            if not opaque:
                active_scalar_sources.add(key)
            if selector:
                return [kind, txt]
            if relation and not opaque:
                return [kind, txt]
            if opaque:
                active_input_sources.add(key)
                provenance_add('literal_ranges', (key,))
            if key in literal_profiles:
                return [kind, literal_profiles[key]]
            facets = []
            if opaque:
                decoded, _, _, reason = _decode_literal(raw, n, Path(p["path"]).suffix)
                if reason is None:
                    try:
                        embedded_text = decoded.decode()
                    except UnicodeDecodeError as error:
                        literal_issues.append({
                            "kind": "opaque_input_decode",
                            "reason": "decoded_literal_not_utf8",
                            "projection_range": [n.start_byte, n.end_byte],
                            "decode_error": str(error),
                            "decoded_bytes_hex": decoded.hex(),
                        })
                    else:
                        facets = _embedded_facets(embedded_text)
                else:
                    literal_issues.append(
                        {
                            "kind": "opaque_input_decode",
                            "reason": reason,
                            "projection_range": [n.start_byte, n.end_byte],
                        }
                    )
            literal_profiles[key] = (
                ["opaque_input", sha(txt), facets] if opaque else "$string"
            )
            return [kind, literal_profiles[key]]
        if kind in {"true", "false", "none", "null"}:
            return [kind, text(n)]
        if kind in {"assignment_statement", "assignment_expression", "augmented_assignment"} and assignment_operator(n) != "=":
            left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
            return ["augmented_update", assignment_operator(n),
                    shape(left, names, sc, n.start_byte, seen, memo=memo),
                    shape(right, names, sc, n.start_byte, seen, memo=memo),
                    control_context(n, scope(n), seen | {n.id}, memo)]
        if kind == 'macro_invocation' or is_call(n):
            api = callname(n)
            span = (api, n.start_byte, n.end_byte)
            active_input_calls.add(span)
            provenance_add('operation_ranges', (span,))
            if kind == 'macro_invocation':
                return macro_input(n, names, sc, pos, seen, memo)
            function = call_function(n)
            receiver = call_receiver(n)
            module_loader = (p["path"].endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"))
                             and text(function) == "require" and not locally_bound("require", n))
            return [
                "call",
                api,
                shape(receiver, names, sc, pos, seen, memo=memo),
                [shape(c, names, sc, pos, seen, selector=module_loader, relation=relation, memo=memo)
                 for c in call_values(n)],
                *([['static_type_arguments', [[text(c), shape(c, names, sc, pos, seen, memo=memo)]
                                             for c in type_arguments(n)]]] if bound_call(n) is not None else []),
            ]
        children = []
        for i, c in enumerate(n.children):
            f = n.field_name_for_child(i)
            if c.is_named:
                children.append(
                    [
                        f,
                        shape(
                            c,
                            names,
                            sc,
                            pos,
                            seen,
                            selector
                            or f in {"attribute", "field", "property", "key", "name"},
                            relation
                            or kind
                            in {
                                "binary_expression",
                                "binary_operator",
                                "comparison_operator",
                                "switch_case",
                                "case_clause",
                                "return_statement",
                            },
                            memo,
                        ),
                    ]
                )
            elif (token := text(c)).strip():
                children.append(["token", token])
        return [kind, children]

    def control_context(node, owner, seen=frozenset(), memo=None):
        """Keep symbolic conditions on a source-ordered state operation.

        A loop bound describes the setup recipe; it does not assert that the
        loop executed or that a static before edge is a runtime ordering edge.
        """
        if memo is None:
            memo = {}
        frames = []
        parent = node.parent
        while parent is not None and scope(parent) == owner:
            if parent.type in {
                "for_statement",
                "for_expression",
                "for_in_statement",
                "while_statement",
                "while_expression",
                "if_statement",
                "if_expression",
                "ternary_expression",
                "elif_clause",
                "else_if_clause",
            }:
                if fixture_context is not None and (parent.start_byte, parent.end_byte) == tuple(fixture_context['loop_range']):
                    fields = {(text(located[tuple(use)].child_by_field_name('field')), tuple(value))
                              for use, value in field_bindings.items()}
                    row = tuple((field, _tuple_tree(shape(located[value], {}, owner, located[value].start_byte,
                                  seen, relation=True, memo=memo))) for field, value in sorted(fields))
                    frames.append((parent.type, ('fixture_row', row)))
                    parent = parent.parent
                    continue
                children = [(child, parent.field_name_for_child(index))
                            for index, child in enumerate(parent.children) if child.is_named]
                header = [
                    shape(child, {}, owner, child.start_byte, seen, relation=True, memo=memo)
                    for child, role in children
                    if child.type not in {"block", "statement_block", "else_clause", "elif_clause", "else_if_clause"}
                    and role not in {"body", "consequence", "alternative"}
                    and not (child.start_byte <= node.start_byte and node.end_byte <= child.end_byte)
                ]
                alternative = any(role == "alternative" and child.start_byte <= node.start_byte
                                  and node.end_byte <= child.end_byte for child, role in children)
                frames.append((parent.type + (":alternative" if alternative else ""), _tuple_tree(header)))
            parent = parent.parent
        return tuple(frames)

    branch_frames = {}

    def exclusive_branches(left, right, owner):
        """Prove different arms of one conditional, within this activation.

        Distinct conditionals stay may-flow. A conditional repeated by an
        enclosing loop may take both arms in different iterations as well.
        """
        def frames(node):
            if node.id not in branch_frames:
                answer = {}
                parent = node.parent
                while parent is not None and scope(parent) == owner:
                    if parent.type in {"if_statement", "if_expression", "ternary_expression"}:
                        consequence = (parent.child_by_field_name("consequence")
                                       or parent.child_by_field_name("body"))
                        alternative = parent.child_by_field_name("alternative")
                        if consequence is not None and alternative is not None:
                            for arm, child in (("consequence", consequence), ("alternative", alternative)):
                                if child.start_byte <= node.start_byte and node.end_byte <= child.end_byte:
                                    answer[parent.id] = arm
                    if parent.type in {"for_statement", "for_expression", "for_in_statement",
                                       "while_statement", "while_expression", "do_statement",
                                       "loop_expression"}:
                        answer.clear()
                    parent = parent.parent
                branch_frames[node.id] = answer
            return branch_frames[node.id]

        left_frames, right_frames = frames(left), frames(right)
        return any(right_frames.get(branch, arm) != arm for branch, arm in left_frames.items())

    macro_scopes = {(node.start_byte, node.end_byte): scope(node) for node in nodes
                    if node.type == 'macro_invocation'}
    allcalls = []
    for n in nodes:
        if not is_call(n) and n.type != 'macro_invocation':
            continue
        api = callname(n)
        if api is None:
            continue
        sc = scope(n)
        vals = call_values(n)
        fn = call_function(n)
        recv = call_receiver(n)
        names = {}
        active_input_sources, active_input_calls = set(), set()
        active_scalar_sources = set()
        active_input_relations = set()
        active_macro_inputs = set()
        input_memo = {}
        input_provenance_definitions = {}
        evaluated_at = evaluation_position(n)
        subject = subject_call(n, api)
        inputs = []
        input_provenance = []
        if subject:
            slots = []
            if recv is not None:
                slots.append(("receiver", recv))
            if bound_call(n) is None and value_callee(fn, n):
                slots.append(("callable", fn))
            slots.extend(("arg" + str(i), value) for i, value in enumerate(vals))
            if n.type == 'macro_invocation':
                slots.append(('macro_tokens', n))
            for slot, value in slots:
                frame = provenance_frame()
                input_provenance_frames.append(frame)
                recipe = (macro_input(value, names, sc, evaluated_at, frozenset(), input_memo)
                          if slot == 'macro_tokens' else
                          shape(value, names, sc, evaluated_at, memo=input_memo))
                input_provenance_frames.pop()
                inputs.append((slot, recipe))
                input_provenance.append((slot, frame))
        input_sources = provenance_slots(input_provenance)
        if subject and bound_call(n) is not None:
            inputs.extend(('typearg' + str(i), ['static_type_argument', text(value), shape(value, names, sc, evaluated_at)])
                          for i, value in enumerate(type_arguments(n)))
        used = refs(n)
        allcalls.append(
            {
                "api": api,
                "node": n,
                "argument_nodes": vals,
                "scope": sc,
                "start": n.start_byte,
                "input": inputs,
                "read": used,
                "receiver": refs(recv) if recv is not None else set(),
                "domain": subject,
                "macro_basis": macro_basis.get(n.id),
                "input_source_ranges": tuple(sorted(active_input_sources)),
                "scalar_source_ranges": tuple(sorted(active_scalar_sources)),
                "input_call_ranges": tuple(sorted(active_input_calls, key=repr)),
                "input_sources": input_sources,
                "input_nodes": slots if subject else [],
                "input_relations": tuple(sorted(active_input_relations, key=repr)),
                "macro_inputs": tuple(sorted(active_macro_inputs, key=repr)),
            }
        )
    return_instances = {}
    if p['path'].endswith('.go') and helper_calls:
        returns = defaultdict(list)
        for node in nodes:
            if node.type == 'return_statement':
                returns[scope(node)].append(node)

        def origins(node, output, environment, context, seen=frozenset()):
            marker = node.id, output, tuple((frame['call_range'], frame['result_slot']) for frame in context)
            if marker in seen:
                return_unknown('cyclic_return_definition', node)
                return []
            seen = seen | {marker}
            if node.type == 'identifier':
                key = language_bindings.key(text(node), node)
                if key in environment:
                    actual, caller_environment = environment[key]
                    return origins(actual, 0, caller_environment, context, seen)
                definition = return_definition(node)
                if definition is not None:
                    value, result_slot = definition
                    return origins(value, result_slot, environment, context, seen)
                if context:
                    return_unknown('non_unique_or_unsupported_return_definition', node)
                return []
            if node.type in {'parenthesized_expression', 'expression_list'} and len(node.named_children) == 1:
                return origins(node.named_children[0], output, environment, context, seen)
            if is_call(node):
                if node.id not in helper_calls:
                    return [(node, output, environment, context)] if context else []
                owner, actuals = helper_calls[node.id]
                declaration = helper_nodes[owner]
                if any(frame['callee_range'] == (declaration.start_byte, declaration.end_byte)
                       for frame in context):
                    return_unknown('recursive_return_not_expanded', node)
                    return []
                formals = helper_formals[owner]
                if (declaration.type != 'function_declaration' or len(formals) != len(actuals)
                        or any(child.type == 'variadic_parameter_declaration'
                               for child in declaration.child_by_field_name('parameters').named_children)):
                    return_unknown('unsupported_return_call_binding', node)
                    return []
                bound = {language_bindings.key(text(formal), formal, declaration=True): (actual, environment)
                         for formal, actual in zip(formals, actuals)}
                frame = {'call_range': (node.start_byte, node.end_byte),
                         'callee_range': (declaration.start_byte, declaration.end_byte),
                         'result_slot': output,
                         'actual_bindings': tuple((text(formal), actual.start_byte, actual.end_byte)
                                                  for formal, actual in zip(formals, actuals))}
                answers = []
                for ret in returns[owner]:
                    values = ret.named_children
                    if len(values) == 1 and values[0].type == 'expression_list':
                        values = values[0].named_children
                    if output >= len(values):
                        return_unknown('implicit_or_unresolved_return_slot', ret)
                        continue
                    current = {**frame, 'return_range': (ret.start_byte, ret.end_byte)}
                    answers.extend(origins(values[output], 0, bound, context + (current,), seen))
                return answers
            if context and node.type not in NUM | STRING | {'nil', 'true', 'false'}:
                return_unknown('unsupported_return_expression', node)
            return []

        for consumer in allcalls:
            for slot, value in consumer['input_nodes']:
                for producer, output, environment, context in origins(value, 0, {}, ()):
                    api = callname(producer)
                    if not subject_call(producer, api):
                        continue
                    key = (producer.id, output, tuple((frame['call_range'], frame['result_slot'])
                                                      for frame in context))
                    if key not in return_instances:
                        fn = call_function(producer)
                        receiver = call_receiver(producer)
                        values = call_values(producer)
                        slots = ([('receiver', receiver)] if receiver is not None else [])
                        slots += [('arg' + str(at), argument) for at, argument in enumerate(values)]
                        active_input_sources, active_input_calls = set(), set()
                        active_scalar_sources = set()
                        active_input_relations, active_macro_inputs = set(), set()
                        input_provenance_definitions = {}
                        names, memo = {}, {}
                        return_environment = environment
                        inputs, provenance = [], []
                        for port, argument in slots:
                            frame = provenance_frame()
                            input_provenance_frames.append(frame)
                            inputs.append((port, shape(argument, names, scope(argument),
                                                       evaluation_position(argument), memo=memo)))
                            input_provenance_frames.pop()
                            provenance.append((port, frame))
                        return_environment = None
                        return_instances[key] = {
                            'api': api, 'provider_range': (producer.start_byte, producer.end_byte),
                            'result_slot': output, 'call_context': context, 'consumers': set(),
                            'inputs': role_repr(inputs),
                            'input_sources': provenance_slots(provenance),
                            'literals': tuple(sorted(active_input_sources)),
                            'input_calls': tuple(sorted(active_input_calls, key=repr)),
                            'input_relations': tuple(sorted(active_input_relations, key=repr))}
                    return_instances[key]['consumers'].add((consumer['api'],
                        consumer['node'].start_byte, consumer['node'].end_byte, slot))
    callback_links = (callback_relations(raw, nodes, language_bindings, allcalls)
                      if p['path'].endswith('.go') else {})
    for op in allcalls:
        for link in callback_links.get((op['node'].start_byte, op['node'].end_byte), ()):
            fact = ('callback_shared_input', link['consumer_port'], link['storage'], link['field'])
            facts = tuple((fact, *link[key]) for key in ('field_range', 'input_range'))
            op['input_relations'] += facts
            source = next(source for source in op['input_sources'] if source['slot'] == link['consumer_port'])
            source['input_relations'] = sorted(set(source['input_relations']) | set(facts), key=repr)
    by_scope = collections.defaultdict(list)
    flow_events = collections.defaultdict(list)

    def flow_value(value):
        while value.type in {'parenthesized_expression', 'expression_list'}:
            children = [child for child in value.named_children if child.type != 'comment']
            if len(children) != 1:
                break
            value = children[0]
        return value

    def pointer_targets(value, aliases):
        """Explicit local addresses and copies name storage, not its old value."""
        value = flow_value(value)
        if value.type == 'identifier':
            return aliases.get(reference_key(text(value), value))
        if value.type == 'unary_expression':
            operator = text(value.child_by_field_name('operator'))
            operand = flow_value(value.child_by_field_name('operand'))
            if operator == '&':
                if operand.type == 'identifier':
                    binding = reference_key(text(operand), operand)
                    return {binding} if binding[:-1] != language_bindings.file else None
                if (operand.type == 'unary_expression'
                        and text(operand.child_by_field_name('operator')) == '*'):
                    return pointer_targets(operand.child_by_field_name('operand'), aliases)
            if operator == '*':
                targets = {target for name in pointer_targets(operand, aliases) or ()
                           for target in aliases.get(name, ())}
                return targets or None
        return None

    plain_reads = {}

    def flow_reads(value, aliases, *, exposed=False):
        # With no pointer aliases this read set is fixed for this exact syntax
        # node. A caller can extend a returned set while following a receiver.
        if aliases:
            return read_expression(value, aliases, exposed)
        key = value.id, exposed
        if key not in plain_reads:
            plain_reads[key] = frozenset(read_expression(value, aliases, exposed))
        return set(plain_reads[key])

    def read_expression(value, aliases, exposed):
        value = flow_value(value)
        reads = None
        if value.type == 'unary_expression':
            operator = text(value.child_by_field_name('operator'))
            operand = flow_value(value.child_by_field_name('operand'))
            if operator == '&' and operand.type == 'identifier':
                reads = set()
            if operator == '&' and operand.type == 'unary_expression' and text(
                    operand.child_by_field_name('operator')) == '*':
                reads = flow_reads(operand.child_by_field_name('operand'), aliases)
            if operator == '*':
                reads = flow_reads(operand, aliases) | (pointer_targets(operand, aliases) or set())
        if is_call(value):
            function = call_function(value)
            reads = (set() if bound_call(value) is not None else flow_reads(function, aliases, exposed=True))
            reads.update(set().union(*(flow_reads(argument, aliases, exposed=True)
                                       for argument in call_values(value))))
        if reads is None:
            reads = (set().union(*(flow_reads(child, aliases) for child in value.named_children))
                     if value.named_children else set(refs(value)))
            if value.type in {'selector_expression', 'index_expression', 'slice_expression'}:
                operand = value.child_by_field_name('operand')
                reads.update(pointer_targets(operand, aliases) or ())
        if exposed:
            # A callee may inspect a passed pointer's current storage. A plain
            # pointer copy or identity comparison only reads the pointer value.
            pending = list(pointer_targets(value, aliases) or ())
            while pending:
                target = pending.pop()
                if target not in reads:
                    reads.add(target)
                    pending.extend(aliases.get(target, ()))
        return reads

    for op in allcalls:
        by_scope[op["scope"]].append(op)
        flow_events[op["scope"]].append((op["start"], "call", op))
        if p['path'].endswith('.go') and op['node'].parent.type != 'defer_statement':
            addressed = []
            for slot, argument in enumerate(op['argument_nodes']):
                value = flow_value(argument)
                if value.type != 'unary_expression' or text(value.child_by_field_name('operator')) != '&':
                    continue
                operand = flow_value(value.child_by_field_name('operand'))
                if operand.type != 'identifier':
                    continue
                binding = reference_key(text(operand), operand)
                if binding[:-1] == language_bindings.file:
                    continue
                addressed.append((binding, (op['api'], 'arg' + str(slot),
                    op['node'].start_byte, op['node'].end_byte,
                    argument.start_byte, argument.end_byte, binding)))
            if addressed:
                # Taking a local's address permits a write through the call;
                # it does not prove that the callee writes or affects a return.
                flow_events[op['scope']].append((op['node'].end_byte, 'address_effect',
                                                 {'call': op, 'addressed': addressed}))
    for same_scope in by_scope.values():
        same_scope.sort(key=lambda op: op["start"])
    for x in nodes:
        if x.type in PROGRAM_ASSIGNMENTS:
            left = (x.child_by_field_name("left") or x.child_by_field_name("name")
                    or x.child_by_field_name("pattern"))
            right = x.child_by_field_name("right") or x.child_by_field_name("value")
            if left is not None and right is not None:
                controlled, parent = False, x.parent
                while parent is not None and scope(parent) == scope(x):
                    controlled |= parent.type in {"if_statement", "if_expression", "for_statement",
                                                 "for_expression", "for_in_statement", "while_statement",
                                                 "while_expression", "switch_statement", "match_expression",
                                                 "expression_switch_statement", "type_switch_statement",
                                                 "select_statement", "try_statement"}
                    parent = parent.parent
                operator = assignment_operator(x)
                reads = refs(right)
                if operator not in {"=", ":="}:
                    reads = reads | refs(left)
                flow_events[scope(x)].append((x.end_byte, "assignment",
                    {"right": right, "bound": bound_values(left, x), "read": reads,
                     "controlled": controlled, "left": left, "statement": x,
                     "operator": operator}))
        if x.type in {
            "attribute",
            "member_expression",
            "field_expression",
            "assert_statement",
            "if_statement",
            "if_expression",
        }:
            flow_events[scope(x)].append((x.start_byte, "observer", x))
    for events in flow_events.values():
        events.sort(key=lambda event: (event[0], event[1]))
    go_flow = p["path"].endswith(".go")
    setup_control_cache = {}
    result = collections.defaultdict(list)
    for op in allcalls:
        if not op["domain"]:
            continue
        sc = op["scope"]
        outputnames = set()
        pointer_aliases = {}
        address_origins = collections.defaultdict(set)
        consuming_calls = {}
        obs = set()
        observed_at = set()
        observation_effects = collections.defaultdict(set)

        def observe(role, node, basis, effects=()):
            if effects:
                basis = 'same_scope_address_argument_may_flow'
            obs.add(role)
            receipt = role, node.start_byte, node.end_byte, scope(node), basis
            observed_at.add(receipt)
            observation_effects[receipt].update(effects)

        phase = set()
        setup = set()
        setup_calls = []
        n = op["node"]
        if op["macro_basis"] is not None:
            role = ("macro_observer", op["macro_basis"]["macro"])
            obs.add(role)
            macro_span = tuple(op['macro_basis']['macro_range'])
            observed_at.add((role, *macro_span, macro_scopes[macro_span], 'macro_token_containment'))
        # Direct nesting in assertions/returns is explicit syntax.
        parent = n.parent
        while parent is not None and scope(parent) == sc:
            if is_call(parent):
                consumer = callname(parent)
                if consumer is not None:
                    if subject_call(parent, consumer):
                        observe(("consumer", consumer), parent, 'nested_syntax')
                    else:
                        observe(("observer_call", consumer), parent, 'nested_syntax')
                        observe(("historical_predicate", repr(observation_term(parent, {}))), parent, 'nested_syntax')
            if parent.type in {
                "assert_statement",
                "return_statement",
                "await_expression",
                "if_statement",
            }:
                observe(("syntax", parent.type), parent, 'nested_syntax')
            parent = parent.parent
        # Bind results when the assignment finishes. Unconditional overwrites
        # kill old values; controlled assignments retain both may-flow sources.
        for position, kind, event in flow_events[sc]:
            # A pointer may already name the local before this producer runs.
            if position <= op["start"] and not (go_flow and kind == "assignment"):
                continue
            if kind == 'address_effect':
                called = event['call']
                enclosing = (called['node'].start_byte <= n.start_byte
                             and n.end_byte <= called['node'].end_byte)
                if (enclosing or called['node'].id in consuming_calls) and not exclusive_branches(n, called['node'], sc):
                    carried = consuming_calls.get(called['node'].id, set())
                    for binding, receipt in event['addressed']:
                        outputnames.add(binding)
                        address_origins[binding].update((*carried, receipt))
                continue
            if kind == "assignment":
                right = event["right"]
                # Outside Go, the only effects are binding this call's result,
                # propagating a prior binding or overwriting a tracked name.
                if (not go_flow and outputnames.isdisjoint(event["read"])
                        and outputnames.isdisjoint(event["bound"])
                        and not (right.start_byte <= n.start_byte and n.end_byte <= right.end_byte)):
                    continue
                if exclusive_branches(n, right, sc):
                    continue
                assignments = [(event['bound'], right, event['read'], None, True)]
                if go_flow:
                    left = event['left']
                    if event['statement'].type in {'var_spec', 'const_spec'}:
                        lefts = list(event['statement'].children_by_field_name('name'))
                    else:
                        lefts = ([child for child in left.named_children if child.type != 'comment']
                                 if left.type == 'expression_list' else [left])
                    rights = ([child for child in right.named_children if child.type != 'comment']
                              if right.type == 'expression_list' else [right])
                    if len(lefts) != len(rights):
                        rights = [right] * len(lefts)
                    assignments = []
                    for left, value in zip(lefts, rights):
                        target = flow_value(left)
                        indirect = (target.type == 'unary_expression'
                                    and text(target.child_by_field_name('operator')) == '*')
                        bound = (pointer_targets(target.child_by_field_name('operand'), pointer_aliases) or set()
                                 if indirect else bound_values(left, event['statement']))
                        reads = flow_reads(value, pointer_aliases) if outputnames else set()
                        if outputnames and event['operator'] not in {'=', ':='}:
                            reads = reads | flow_reads(left, pointer_aliases)
                        assignments.append((bound, value, reads, pointer_targets(value, pointer_aliases),
                                            not indirect or len(bound) == 1))
                transfers = [(bound,
                    bool(outputnames & reads) or value.start_byte <= n.start_byte < n.end_byte <= value.end_byte,
                    {source for name in outputnames & reads for source in address_origins[name]}, targets, certain)
                    for bound, value, reads, targets, certain in assignments]
                if not event["controlled"]:
                    for bound, _, _, _, certain in transfers:
                        # A pointer with several possible targets does not
                        # prove that every target was overwritten.
                        if not certain:
                            continue
                        outputnames.difference_update(bound)
                        for name in bound:
                            address_origins.pop(name, None)
                            pointer_aliases.pop(name, None)
                for bound, flows, effects, targets, _ in transfers:
                    if flows:
                        outputnames.update(bound)
                        for name in bound:
                            address_origins[name].update(effects)
                    if targets is not None:
                        for name in bound:
                            pointer_aliases.setdefault(name, set()).update(targets)
                continue
            if kind == "call":
                later = event
                shared_receiver = not op["receiver"].isdisjoint(later["receiver"])
                if (not outputnames and not shared_receiver) or exclusive_branches(n, later['node'], sc):
                    continue
                reads = later['read']
                if outputnames and p['path'].endswith('.go'):
                    reads = flow_reads(later['node'], pointer_aliases)
                if outputnames & reads:
                    effects = {source for name in outputnames & reads
                               for source in address_origins[name]}
                    consuming_calls[later['node'].id] = effects
                    if not later["domain"]:
                        observe(("observer_call", later["api"]), later["node"], 'same_scope_may_flow', effects)
                        observe(("historical_predicate", repr(observation_term(later["node"], {}))),
                                later["node"], 'same_scope_may_flow', effects)
                    else:
                        observe(("consumer", later["api"]), later["node"], 'same_scope_may_flow', effects)
                if shared_receiver:
                    phase.add(("same_receiver_after", later["api"]))
                continue
            x = event
            if not outputnames or exclusive_branches(n, x, sc):
                continue
            reads = flow_reads(x, pointer_aliases) if p['path'].endswith('.go') else refs(x)
            effects = {source for name in outputnames & reads
                       for source in address_origins[name]}
            if x.type in {
                "attribute",
                "member_expression",
                "field_expression",
            } and outputnames & reads:
                attr = (
                    x.child_by_field_name("attribute")
                    or x.child_by_field_name("field")
                    or x.child_by_field_name("property")
                )
                if attr is not None:
                    observe(("field", text(attr)), x, 'same_scope_may_flow', effects)
            if x.type == "assert_statement" and outputnames & reads:
                observe(("assert", repr(observation_term(x, {}))), x, 'same_scope_may_flow', effects)
            if x.type in {"if_statement", "if_expression"}:
                condition = x.child_by_field_name("condition")
                if condition is not None and outputnames & (flow_reads(condition, pointer_aliases)
                        if p['path'].endswith('.go') else refs(condition)):
                    observe(("historical_condition", repr(observation_term(condition, {}))),
                            condition, 'same_scope_may_flow', effects)
        for before in by_scope[sc]:
            if not op["receiver"] or before["start"] >= op["start"]:
                break
            if (not op["receiver"].isdisjoint(before["receiver"])
                    and not exclusive_branches(before["node"], n, sc)):
                # Only these fresh-context queries share results. Recursive
                # provider queries carry their own seen set and binding memo.
                key = before["node"].id, sc
                if key not in setup_control_cache:
                    setup_control_cache[key] = control_context(before["node"], sc)
                controls = setup_control_cache[key]
                setup.add(
                    (
                        "same_receiver_before",
                        before["api"],
                        controls,
                    )
                )
                setup_calls.append((before["api"], before["node"].start_byte,
                                    before["node"].end_byte, controls))
        inp = (role_repr(op["input"]), role_repr(sorted(setup, key=repr)))
        ordered_observations = sorted(obs)
        observation_indices = {role: index for index, role in enumerate(ordered_observations)}
        out = (role_repr(ordered_observations, observation=True), role_repr(sorted(phase)))
        embedded = set()
        pending = list(op["input"])
        while pending:
            item = pending.pop()
            if isinstance(item, (list, tuple)):
                if item and item[0] == "opaque_input":
                    embedded.update(tuple(facet) for facet in item[2])
                else:
                    pending.extend(item)
        result[op["api"]].append(
            {
                "input_setup": inp,
                "observation_phase": out,
                "embedded_input": tuple(sorted(embedded)),
                "occurrence": {
                    **({'source_callable': bound_call(n)['declaration'],
                        'type_arguments': [{'kind': 'static_type_argument', 'range': span}
                                           for span in bound_call(n)['type_argument_ranges']]}
                       if bound_call(n) is not None else {}),
                    'range': (n.start_byte, n.end_byte), 'scope': sc,
                    'input_sources': op['input_sources'],
                    'input_expressions': [
                        {'slot': slot, 'range': (value.start_byte, value.end_byte)}
                        for slot, value in op['input_nodes']],
                    'observations': [
                        {'role': observation_indices[role], 'kind': role[0], 'range': (start, end),
                         'scope': owner, 'basis': basis,
                         **({'possible_address_effects': [
                             {'api': api, 'slot': slot, 'call_range': (a, b),
                              'argument_range': (x, y), 'binding': binding,
                              'basis': 'address_argument_may_write'}
                             for api, slot, a, b, x, y, binding in sorted(
                                 observation_effects[role, start, end, owner, basis], key=repr)]}
                            if observation_effects[role, start, end, owner, basis] else {})}
                        for role, start, end, owner, basis in sorted(observed_at, key=repr)],
                    'unresolved': ([] if observed_at else ['no_existing_observation']) +
                        (['callee_nominal_binding_not_established'] if p['path'].endswith('.go')
                         and bound_call(n) is None and call_function(n) is not None
                         and call_function(n).type in {'generic_type', 'index_expression'} else []),
                },
                "sources": {"calls": [(n.start_byte, n.end_byte)],
                            "call_spellings": [bound_call(n)['name'] if bound_call(n) is not None else _call_name(raw, n)],
                            "input_calls": op["input_call_ranges"],
                            "literals": op["input_source_ranges"],
                            "scalar_literals": op["scalar_source_ranges"],
                            "setup_calls": setup_calls,
                            "input_relations": op["input_relations"],
                            "macro_inputs": op["macro_inputs"]},
            }
        )
    for entry in macro_unresolved:
        api = _canonical(entry["spelling"], aliases)
        result[api].append(
            {
                "input_setup": (
                    role_repr(
                        [
                            ("arg" + str(i), "unparsed_exact:" + sha(raw[a:b].decode()))
                            for i, (a, b) in enumerate(entry["arguments"])
                        ]
                    ),
                    role_repr([]),
                ),
                "observation_phase": (role_repr([("macro_observer", entry["macro"])], observation=True), role_repr([])),
                "embedded_input": (),
                "occurrence": {
                    'range': tuple(entry['range']), 'scope': None,
                    'input_sources': [{'slot': 'arg' + str(i), 'operation_ranges': [],
                                       'literal_ranges': [], 'input_relations': []}
                                      for i in range(len(entry['arguments']))],
                    'input_expressions': [{'slot': 'arg' + str(i), 'range': tuple(span)}
                                          for i, span in enumerate(entry['arguments'])],
                    'observations': [{'role': 0, 'kind': 'macro_observer',
                                      'range': tuple(entry['macro_range']),
                                      'scope': macro_scopes[tuple(entry['macro_range'])],
                                      'basis': 'macro_token_containment'}],
                    'unresolved': [entry['reason'], 'input_provenance_unresolved', 'scope_unresolved'],
                },
                "sources": {"calls": [tuple(entry["range"])],
                            "call_spellings": [entry['spelling']],
                            "input_calls": [], "literals": [], "scalar_literals": [],
                            "setup_calls": [], "input_relations": [], "macro_inputs": []},
            }
        )
    operations, operation_sources, occurrences = {}, {}, []
    for api, rows in result.items():
        grouped = {}
        for row in rows:
            key = (tuple(row["input_setup"]), tuple(row["observation_phase"]), row["embedded_input"])
            if key not in grouped:
                grouped[key] = {"calls": set(), "call_spellings": set(), "input_calls": set(), "literals": set(), "scalar_literals": set(),
                                "setup_calls": set(), "input_relations": set(), "macro_inputs": set()}
            for kind, ranges in row["sources"].items():
                grouped[key][kind].update(ranges)
        operations[api] = sorted(grouped, key=repr)
        operation_sources[api] = [{kind: sorted(ranges, key=repr) for kind, ranges in grouped[key].items()}
                                  for key in operations[api]]
        profile_indices = {key: index for index, key in enumerate(operations[api])}
        source_indices = [{kind: {value: index for index, value in enumerate(values)}
                           for kind, values in sources.items()}
                          for sources in operation_sources[api]]
        for row in rows:
            key = (tuple(row['input_setup']), tuple(row['observation_phase']), row['embedded_input'])
            index = profile_indices[key]
            occurrences.append({
                'api': api, 'profile': index, **row['occurrence'],
                'source_indices': {kind: sorted({source_indices[index][kind][value] for value in values})
                                   for kind, values in row['sources'].items() if values},
            })
    occurrence_profiles = {(row['api'], *row['range']): row['profile'] for row in occurrences}
    local_returns = []
    for instance in return_instances.values():
        api = instance['api']
        local_returns.append({**instance,
            'profile': occurrence_profiles[api, *instance['provider_range']],
            'consumers': [{'api': target, 'profile': occurrence_profiles[target, start, end],
                           'range': (start, end), 'slot': slot}
                          for target, start, end, slot in sorted(instance['consumers'])]})
    result = {
        "operations": operations,
        "operation_sources": operation_sources,
        # All offsets refer to the closed program text. Slots retain recursive
        # static provenance and observations retain existing syntactic/may-flow
        # attribution; neither establishes direct flow or runtime identity.
        "occurrences": sorted(occurrences, key=lambda row: (row['range'], row['api'], row['profile'])),
        'callback_links': [link for links in callback_links.values() for link in links],
        'local_return_instances': local_returns,
        "issues": (
            [{"kind": "program_projection_parse_error"}] if root.has_error else []
        )
        + [{"kind": "unparsed_macro_call", **entry} for entry in macro_unresolved]
        + literal_issues + binding_issues + source_facts.issues + list(return_issues.values()),
    }
    if map_read_states is not None:
        result['map_read_states'] = [map_read_states[span] for span in sorted(map_read_states)]
    if collect_material_facts:
        result['material_source_facts'] = material_source_facts(p, root)
    if field_bindings is not None:
        result['fixture_field_bindings'] = [
            {'read_range': tuple(use), 'value_range': tuple(value)}
            for use, value in sorted(field_bindings.items())]
        result['fixture_row_context'] = {key: tuple(fixture_context[key])
                                         for key in ('loop_range', 'row_range')}
    return result


def analyze_programs(programs, *, cache=None, projections=None, call_sites=()):
    """Reuse text-local profiles and roles across successive material pools.

    The caller may retain ``cache`` in memory between updates. Source identities,
    attachments and task guidance are not part of these text-local results and
    are rebuilt by search. Retain only keys used by the current supplied pool;
    callers include historical versions explicitly when they remain materials.
    Returned analyses and roles are read-only inputs to the ranking stages.
    """
    cache = {} if cache is None else cache
    projections = {} if projections is None else projections
    current, analyses, relations = {}, [], []
    computed = 0
    for program in programs:
        collect = program['agent_eligible']
        sites = closed_call_sites(program, call_sites) if call_sites and program['path'].endswith('.go') else {}
        # Receipts stay per source. Reuse only when both exact bindings and
        # source-coordinate projections are identical.
        key = program['path'], program['text'], collect, repr(sites)
        if key in current:
            result = current[key]
        elif key in cache:
            result = cache[key]
        else:
            profile = program_profile(program, collect_material_facts=collect,
                                      relation_projections=projections, call_sites=call_sites)
            result = profile, program_relations(program, profile, projections=projections)
            computed += 1
        current[key] = result
        analyses.append(result[0])
        relations.append(result[1])
    cache.clear()
    cache.update(current)
    return analyses, relations, {'computed': computed, 'reused': len(programs) - computed,
                                'retained_keys': len(current)}


def search_program_pairs(
    agent_programs,
    counterpart_programs,
    *,
    budget=1000,
    selection="normalized_coverage",
    guidance=None,
    source_effects=None,
    parameter_relations=None,
    sources=None,
    submitted_sha=None,
    analysis_cache=None,
    source_entry_patch=None,
    observed_executions=None,
    callback_setup_outcome=None,
    include_called_definitions=False,
    semantic=None,
):
    """Select concrete program pairs by joint operation-factor coverage.

    Equal primary text and explicit source parts share scheduling. Runtime
    inputs also retain their execution references. Every emitted endpoint
    names one original program/source version; deferred copies are not hidden
    binding choices or a claim of equivalent execution environments.
    ``uniform_relations`` can reuse text-local analyses via ``analysis_cache``;
    source connections, candidate admission and selection are still recomputed.
    'validation_usage' uses the same domain with source-bound context ranking.
    ``include_called_definitions`` is an opt-in Go candidate-domain pilot:
    a resolved A call also offers its exact submitted callee as B. These B
    definitions enter through explicit edges, not the global peer postings.
    """
    uniform = selection in {'uniform_relations', 'validation_usage'}
    if observed_executions is not None and not uniform:
        raise ValueError('Recorded input ports require uniform_relations selection')
    if include_called_definitions and not uniform:
        raise ValueError('Called definition edges require uniform_relations selection')
    search_started = perf_counter()
    programs, groups, deferred = [], {}, []

    def add(program, agent):
        signature = (program["path"], sha(program["text"]),
                     tuple((part['source'], tuple(map(tuple, part['ranges']))) for part in program.get('parts', ())),
                     tuple(program['execution_refs'])
                     if observed_executions is not None and program['kind'] == 'validation_input' else ())
        if signature in groups:
            index = groups[signature]
            if programs[index]["id"] != program["id"]:
                deferred.append(
                    {
                        "program": program["id"],
                        "selected": programs[index]["id"],
                        "basis": "same_closed_material_text",
                    }
                )
            return index
        index = len(programs)
        groups[signature] = index
        programs.append(
            {
                **program,
                "agent_eligible": agent,
                "agent_carrier_ids": program["carrier_ids"] if agent else [],
            }
        )
        return index

    agents = sorted(
        {add(p, True) for p in sorted(agent_programs, key=lambda p: p["id"])}
    )
    peers = sorted(
        {add(p, False) for p in sorted(counterpart_programs, key=lambda p: p["id"])}
        | set(agents)
    )
    native_agents = [programs[index] for index in agents
                     if programs[index].get('kind') != 'validation_input']
    recovered_started = perf_counter()
    callback_recovery = {'programs': [], 'connections': [], 'unresolved': []}
    if sources is not None:
        callback_recovery = recover_callback_donors(
            native_agents, sources, submitted_sha, setup_outcome=callback_setup_outcome)
    declaration_recoveries = {}
    returned_recovery = None
    if uniform:
        rust_materials = link_rust_program_sources(programs, sources, submitted_sha)
        programs = rust_materials.pop('programs')
        agent_materials = [programs[index] for index in agents
                           if programs[index]['kind'] != 'validation_input']
        declaration_recoveries = {
            'go': recover_declaration_donors(agent_materials, sources, submitted_sha,
                                           include_called_definitions=include_called_definitions),
            'python': recover_python_declarations(agent_materials, sources, submitted_sha)}
        returned_recovery = recover_return_ports(agent_materials, sources, submitted_sha)
    recovered_programs = callback_recovery['programs'] + [
        program for recovery in declaration_recoveries.values() for program in recovery['programs']]
    recovered_connections = callback_recovery['connections'] + [
        link for recovery in declaration_recoveries.values() for link in recovery['connections']]
    if returned_recovery is not None:
        returned_connections = [row for row in returned_recovery['connections']
                                if row['kind'] == 'returned_object_consumer_declaration']
        returned_ids = {row['B'] for row in returned_connections}
        recovered_programs.extend(p for p in returned_recovery['programs'] if p['id'] in returned_ids)
        recovered_connections.extend(returned_connections)
    explicit_pairs = defaultdict(list)
    program_indices = {program['id']: index for index, program in enumerate(programs)}
    for donor in recovered_programs:
        # These edges name an exact submitted declaration. Equal text in a
        # validation program is not a replacement for that source identity.
        if donor['id'] not in program_indices:
            program_indices[donor['id']] = len(programs)
            programs.append({**donor, 'agent_eligible': False, 'agent_carrier_ids': []})
    for connection in recovered_connections:
        explicit_pairs[program_indices[connection['A']], program_indices[connection['B']]].append(connection)
    explicit_donors = defaultdict(set)
    for a, b in explicit_pairs:
        explicit_donors[a].add(b)
    if uniform:
        go_constants = link_go_imported_constants(programs, sources, submitted_sha)
        programs = go_constants.pop('programs')
    profiles_started = perf_counter()
    relation_projections = {} if uniform else None
    if uniform:
        analyses, relation_rows, analysis_reuse = analyze_programs(
            programs, cache=analysis_cache, projections=relation_projections,
            call_sites=returned_recovery['call_sites'])
    else:
        analyses = [program_profile(p, collect_material_facts=(selection == 'material_budget' and p['agent_eligible']))
                    for p in programs]
    profiles = [analysis["operations"] for analysis in analyses]
    pairs_started = perf_counter()
    postings = defaultdict(set)
    for index in peers:
        for api in profiles[index]:
            postings[api].add(index)
    feature_ids, potential, callback_connections = {}, [], {}
    api_masks = defaultdict(int)

    def token(value, api=None):
        if value not in feature_ids:
            feature_ids[value] = len(feature_ids)
        bit = 1 << feature_ids[value]
        if api is not None:
            api_masks[api] |= bit
        return bit

    if uniform:
        text_sizes = [len(p['text'].encode()) for p in programs]
        donor_sizes = [size + sum(end - start for part in p['parts'] for start, end in part['ranges'])
                       for p, size in zip(programs, text_sizes, strict=True)]
    for a in agents:
        matched = set().union(*(postings[api] for api in profiles[a])) | explicit_donors[a]
        for b in sorted(matched - {a}):
            common = sorted(profiles[a].keys() & profiles[b].keys())
            if uniform:
                returned_only = False
                if (a, b) in explicit_pairs:
                    callback_connections[len(potential)] = explicit_pairs[a, b]
                    if all(link['kind'] == 'returned_object_consumer_declaration'
                           for link in explicit_pairs[a, b]):
                        common = []
                        returned_only = True
                potential.append({'a': a, 'b': b, 'common': common,
                                  'returned_consumer_only': returned_only,
                                  'bytes': text_sizes[a] + donor_sizes[b]})
                continue
            bits = token(("A", a)) | token(("B", b))
            for api in common:
                for a_input, a_observation, a_embedded in profiles[a][api]:
                    for b_input, b_observation, b_embedded in profiles[b][api]:
                        bits |= token(
                            (
                                "retain_A_input_transfer_B_observer",
                                api,
                                a_input,
                                b_observation,
                            ),
                            api,
                        )
                        for left in a_embedded:
                            for right in b_embedded:
                                bits |= token(
                                    ("input_program_relation", api, left, right), api
                                )
                        bits |= token(
                            (
                                "transfer_B_input_retain_A_observer",
                                api,
                                b_input,
                                a_observation,
                            ),
                            api,
                        )
            cost = len(programs[a]["text"].encode()) + len(programs[b]["text"].encode())
            if (a, b) in explicit_pairs:
                callback_connections[len(potential)] = explicit_pairs[a, b]
            potential.append(
                {"a": a, "b": b, "common": common, "bits": bits, "bytes": cost}
            )

    if uniform:
        ranking_started = perf_counter()
        task_entries = None
        if source_entry_patch is not None:
            from .source_task_entries import source_task_entries
            task_entries = source_task_entries(programs, analyses, source_entry_patch, sources, submitted_sha)
        execution_inputs = None
        if observed_executions is not None:
            from .execution_input_ports import execution_input_materials, add_execution_input_pairs
            execution_inputs = execution_input_materials(
                programs, observed_executions, sources, consumer_source_context=True)
            add_execution_input_pairs(potential, execution_inputs, agents)
        ranked = rank_uniform_programs(programs, analyses, agents, potential, guidance,
                                      budget=budget, source_effects=source_effects,
                                      parameter_relations=parameter_relations,
                                      connections=callback_connections, projections=relation_projections,
                                      relation_rows=relation_rows,
                                      task_entries=None if task_entries is None else task_entries['entries'],
                                      execution_inputs=execution_inputs,
                                      sources=sources, submitted_sha=submitted_sha,
                                      observed_executions=observed_executions,
                                      returned_recovery=returned_recovery,
                                      validation_usage=selection == 'validation_usage',
                                      semantic=semantic,
                                      rust_connections=rust_materials['connections'])
        candidates = ranked['candidates']
        return {'programs': programs if execution_inputs is None else execution_inputs['programs'],
                **ranked, 'source_task_entries': task_entries, 'execution_inputs': execution_inputs,
                'program_profiles': [{'program': p['id'], **analysis} for p,analysis in zip(programs,analyses)],
                'deferred_exact_text_copies': deferred,
                'source_callback_relations': {key: value for key,value in callback_recovery.items() if key != 'programs'},
                'source_declaration_relations': {language: {key: value for key,value in recovery.items() if key != 'programs'}
                                                 for language,recovery in declaration_recoveries.items()},
                'source_material_links': {'rust': rust_materials, 'go_constants': go_constants},
                'summary': {'original_A': len(agent_programs), 'original_B': len(counterpart_programs),
                            'selected_material_A': len(agents), 'selected_material_pool': len(programs),
                            'connected_AB_domain': len(potential), 'selection': selection,
                            'emitted_AB': sum(c['B'] is not None for c in candidates),
                            'emitted_A_only': sum(c['B'] is None for c in candidates),
                            'emitted_material_packages': len(candidates), 'material_package_budget': budget,
                            'source_declaration_donors': sum(len(r['programs']) for r in declaration_recoveries.values()),
                            'analysis_reuse': analysis_reuse,
                            **ranked['uniform_selection'],
                            'phase_seconds': {'deduplicate': recovered_started - search_started,
                                              'source_connections': profiles_started - recovered_started,
                                              'program_analysis': pairs_started - profiles_started,
                                              'pair_admission': ranking_started - pairs_started,
                                              **ranked['uniform_selection']['phase_seconds']}}}

    if selection in {"task_relations", "source_relations", "effect_relations", "concrete_relations", "novel_relations", "material_budget"}:
        ranked = rank_program_pairs(programs, analyses, potential, guidance, budget=budget,
                                    source_relations=selection == 'source_relations',
                                    source_effects=source_effects,
                                    concrete_first=selection in {"concrete_relations", "novel_relations", "material_budget"},
                                    novel_relations=selection in {"novel_relations", "material_budget"},
                                    parameter_relations=parameter_relations,
                                    callback_connections=callback_connections)
        choices, covered = ranked["choices"], ranked["covered"]
    else:
        choices, covered = _select_pairs(potential, api_masks, budget, selection)
    selected = []
    for choice_number, (index, gain) in enumerate(choices):
        pair = potential[index]
        a, b = programs[pair["a"]], programs[pair["b"]]
        selected.append(
            {
                "id": sha(a["id"] + "\0" + b["id"]),
                "A": a["id"],
                "B": b["id"],
                "connections": [
                    {"kind": "same_operation_program_context", "api": api}
                    for api in pair["common"]
                ] + [{'kind': row['kind'], 'relation_key': row['relation_key']}
                     for row in callback_connections.get(index, [])],
                "marginal_joint_factor_gain": gain,
            }
        )
        if selection in {"task_relations", "source_relations", "effect_relations", "concrete_relations", "novel_relations", "material_budget"}:
            selected[-1]["proposal_directions"] = [
                {"host": programs[potential[direction]["a"]]["id"],
                 "donor": programs[potential[direction]["b"]]["id"],
                 "common_operations": potential[direction]["common"]}
                for direction in ranked["evidence"][choice_number]["covered_search_directions"]
            ]
    singles = [
        {
            "id": sha(programs[a]["id"] + "\0A_only"),
            "A": programs[a]["id"],
            "B": None,
            "connections": [{"kind": "within_validation_program"}],
        }
        for a in agents
    ]
    result = {
        "programs": programs,
        "candidates": singles + selected,
        "program_profiles": [
            {"program": p["id"], **analysis} for p, analysis in zip(programs, analyses)
        ],
        "deferred_exact_text_copies": deferred,
        "source_callback_relations": {key: value for key, value in callback_recovery.items()
                                      if key != 'programs'},
        "summary": {
            "original_A": len(agent_programs),
            "original_B": len(counterpart_programs),
            "selected_material_A": len(agents),
            "selected_material_pool": len(programs),
            "connected_AB_domain": len(potential),
            "emitted_AB": len(selected),
            "emitted_A_only": len(singles),
            "joint_factor_cells": len(feature_ids),
            "covered_joint_factor_cells": covered.bit_count(),
            "AB_budget": budget,
            "selection": selection,
            "source_callback_donors": len(callback_recovery['programs']),
            "source_callback_connections": len(callback_recovery['connections']),
        },
    }
    if selection in {"task_relations", "source_relations", "effect_relations", "concrete_relations", "novel_relations", "material_budget"}:
        result["ranking_evidence"] = ranked["evidence"]
        result["summary"]["public_relation_cells"] = ranked["public_relation_cells"]
        result["summary"]["source_effect_cells"] = ranked["source_effect_cells"]
        result["summary"]["source_parameter_cells"] = ranked["source_parameter_cells"]
        result["summary"]["source_callback_cells"] = ranked["source_callback_cells"]
        result['source_parameter_unresolved'] = ranked['source_parameter_unresolved']
    if selection == 'material_budget':
        offered = select_material_candidates(programs, analyses, agents, selected,
                                             ranked['evidence'], guidance, budget=budget)
        result['initial_AB_ranking_evidence'] = [
            {'candidate': candidate['id'], **evidence}
            for candidate, evidence in zip(selected, ranked['evidence'])
        ]
        result['candidates'] = offered['candidates']
        result['ranking_evidence'] = offered['evidence']
        result['material_budget'] = {key: value for key, value in offered.items()
                                     if key not in {'candidates', 'evidence'}}
        result['summary'].update(
            emitted_AB=sum(candidate['B'] is not None for candidate in offered['candidates']),
            emitted_A_only=sum(candidate['B'] is None for candidate in offered['candidates']),
            emitted_material_packages=len(offered['candidates']),
            material_package_budget=budget,
            initial_AB_pool=len(selected),
        )
    return result


def _select_pairs(pairs, api_masks, budget, policy):
    """Select source-factor coverage under one concrete-pair budget.

    Normalized coverage maximizes sum_api sqrt(covered_cells / all_cells).
    Concavity values further relations without letting large helper groups
    monopolize the budget. Cell coverage is a search objective, not a proof
    that the paired historical behaviors already execute together.
    """
    assert policy in {"global", "operation_balanced", "normalized_coverage"}
    choices, chosen, covered = [], set(), 0
    api_sizes = {api: mask.bit_count() for api, mask in api_masks.items()}

    def marginal(pair, mask):
        if policy != "normalized_coverage":
            return (pair["bits"] & mask & ~covered).bit_count()
        total = 0.0
        for api in pair["common"]:
            own_mask = api_masks[api]
            current = (covered & own_mask).bit_count()
            new = (pair["bits"] & own_mask & ~covered).bit_count()
            total += math.sqrt((current + new) / api_sizes[api]) - math.sqrt(
                current / api_sizes[api]
            )
        return total

    if policy in {"global", "normalized_coverage"}:
        masks = {"all": -1}
        heaps = {
            "all": [(-marginal(p, -1), p["bytes"], i) for i, p in enumerate(pairs)]
        }
    else:
        masks = api_masks
        heaps = {api: [] for api in masks}
        for i, pair in enumerate(pairs):
            for api in pair["common"]:
                heaps[api].append(
                    (-(pair["bits"] & masks[api]).bit_count(), pair["bytes"], i)
                )
    for heap in heaps.values():
        heapq.heapify(heap)
    active = sorted(heaps)
    while active and len(choices) < budget:
        remaining = []
        for api in active:
            heap, mask = heaps[api], masks[api]
            while heap:
                _, cost, i = heapq.heappop(heap)
                if i in chosen:
                    continue
                gain = marginal(pairs[i], mask)
                if heap and -gain > heap[0][0]:
                    heapq.heappush(heap, (-gain, cost, i))
                    continue
                if gain:
                    choices.append((i, (pairs[i]["bits"] & ~covered).bit_count()))
                    chosen.add(i)
                    covered |= pairs[i]["bits"]
                    remaining.append(api)
                break
            if len(choices) == budget:
                break
        active = remaining
    return choices, covered
