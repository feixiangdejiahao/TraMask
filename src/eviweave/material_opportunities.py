"""Concrete source opportunities under one downstream material budget.

Source facts describe syntax and lexical bindings. They do not establish an
execution, a correct historical assertion, or a valid edit. A selected item
contains one real A and optionally one real B; unary items also cost one.
"""

from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
from pathlib import PurePosixPath
import re

from .program_bindings import JavaScriptBindings
from .program_relations import program_relations
from .program_ranking import _terms
from .regions import _decode_literal


IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z_$0-9]*")
FLAG = re.compile(r"--[a-z][a-z0-9-]*")
NUMBER = re.compile(r"-?\d+(?:\.\d+)?\Z")
TOKEN = re.compile(r"[A-Za-z_]\w*|-?\d+(?:\.\d+)?|[^\s]")
STRINGS = {"string", "string_literal", "interpreted_string_literal", "raw_string_literal"}
CALLBACKS = {"function_expression", "arrow_function", "generator_function"}
PYTHON_SCOPES = {"function_definition", "class_definition", "lambda"}


def _freeze(value):
    return tuple(_freeze(item) for item in value) if isinstance(value, (list, tuple)) else value


def _span(node):
    return node.start_byte, node.end_byte


def _children(node):
    return [child for child in node.named_children if child.type not in {"comment", "line_comment", "block_comment"}]


def _function_shapes(text):
    """Bounded embedded-call syntax: scalar kind/unit and positional order."""
    tokens = TOKEN.findall(text)
    result = []
    for index, name in enumerate(tokens[:-1]):
        if not IDENTIFIER.fullmatch(name) or tokens[index + 1] != "(":
            continue
        depth, arguments, part = 0, [], []
        for token in tokens[index + 2:]:
            if token == "(":
                depth += 1
            elif token == ")":
                if depth == 0:
                    arguments.append(part)
                    break
                depth -= 1
            if token == "," and depth == 0:
                arguments.append(part)
                part = []
            else:
                part.append(token)
        else:
            continue
        shape, numeric = [], []
        for position, argument in enumerate(arguments):
            if (len(argument) in {1, 2} and NUMBER.fullmatch(argument[0])
                    and (len(argument) == 1 or IDENTIFIER.fullmatch(argument[1]))):
                unit = argument[1] if len(argument) == 2 else "unitless"
                shape.append(("number", unit))
                numeric.append((position, Decimal(argument[0]), unit))
            else:
                shape.append(tuple("#" if NUMBER.fullmatch(token) else token for token in argument))
        comparisons = tuple((left, right, "<" if a < b else ">" if a > b else "=")
                            for left, a, unit in numeric for right, b, other in numeric
                            if left < right and unit == other)
        result.append((name, tuple(shape), comparisons, numeric))
    return result


def material_source_facts(program, root):
    """Read source-only opportunity facts from the caller's already parsed root.

    Byte ranges refer to program['text'], including its lexical providers.
    Incomplete syntax remains a named research limitation and is not scanned
    as though the tree were complete. No public task or evaluation label enters.
    """
    if root.has_error:
        return {"records": [], "issues": [{"kind": "material_source_parse_error",
                                             "range": _span(root)}]}
    raw = program["text"].encode()
    suffix = PurePosixPath(program["path"]).suffix
    records, issues, nodes = [], [], []
    pending = [root]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(node.named_children)

    def text(node):
        return raw[node.start_byte:node.end_byte].decode()

    def string(node):
        decoded, _, _, reason = _decode_literal(raw, node, suffix)
        if reason is not None:
            issues.append({"kind": "material_literal_decode", "range": _span(node), "reason": reason})
            return None
        try:
            return decoded.decode()
        except UnicodeDecodeError as error:
            issues.append({"kind": "material_literal_decode", "range": _span(node), "reason": str(error)})
            return None

    if suffix == ".py":
        def scope(node):
            owners = []
            parent = node.parent
            while parent is not None:
                if parent.type in PYTHON_SCOPES:
                    owners.append((parent.type, *_span(parent)))
                parent = parent.parent
            return tuple(reversed(owners))

        declarations = defaultdict(list)
        for node in nodes:
            if node.type == "class_definition":
                declarations[text(node.child_by_field_name("name"))].append(node)

        def value_kind(node):
            if node.type in {"string", "concatenated_string"}:
                strings = [node] if node.type == "string" else _children(node)
                prefixes = [re.match(r"(?i)([rubf]*)['\"]", text(child)).group(1).lower() for child in strings]
                return "JoinedStr" if any("f" in prefix for prefix in prefixes) else "bytes" if any("b" in prefix for prefix in prefixes) else "str"
            kinds = {"integer": "int",
                     "float": "float", "true": "bool", "false": "bool", "none": "NoneType",
                     "dictionary": "mapping", "list": "list", "tuple": "tuple", "set": "set",
                     "unary_operator": "UnaryOp", "identifier": "Name", "subscript": "Subscript"}
            if node.type == "call":
                return "call:" + text(node.child_by_field_name("function"))
            return kinds.get(node.type, node.type)

        bindings = defaultdict(list)
        for node in nodes:
            if node.type == "parameters":
                for parameter in _children(node):
                    name = (parameter if parameter.type == "identifier" else
                            parameter.child_by_field_name("name") or parameter.child_by_field_name("left"))
                    if name is None and parameter.type in {"typed_parameter", "list_splat_pattern", "dictionary_splat_pattern"}:
                        name = next((child for child in _children(parameter) if child.type == "identifier"), None)
                    if name is not None and name.type == "identifier":
                        bindings[text(name)].append((scope(node), node.end_byte, "parameter", node))
            elif node.type in {"assignment", "augmented_assignment"} and node.child_by_field_name("right") is not None:
                left = node.child_by_field_name("left")
                if left is not None and left.type == "identifier":
                    bindings[text(left)].append((scope(node), node.end_byte, "assignment", node))
            elif node.type in {"import_statement", "import_from_statement"}:
                for imported in node.children_by_field_name("name"):
                    alias = imported.child_by_field_name("alias") if imported.type == "aliased_import" else None
                    name = text(alias) if alias is not None else text(imported).split(".")[0]
                    bindings[name].append((scope(node), node.end_byte, "import", node))
            elif node.type == "function_definition":
                bindings[text(node.child_by_field_name("name"))].append((scope(node), node.end_byte, "function", node))

        for call in (node for node in nodes if node.type == "call"):
            argument_list = call.child_by_field_name("arguments")
            arguments = [node for node in _children(argument_list) if node.type != "keyword_argument"]
            target = text(call.child_by_field_name("function")).split(".")[-1]
            for type_slot, type_argument in enumerate(arguments):
                if type_argument.type != "identifier":
                    continue
                call_scope = scope(call)
                visible = [node for node in declarations[text(type_argument)]
                           if node.start_byte < call.start_byte and call_scope[:len(scope(node))] == scope(node)]
                if not visible:
                    continue
                declaration = max(visible, key=lambda node: (len(scope(node)), node.start_byte))
                shadow = [(owner, end, kind, node) for owner, end, kind, node in bindings[text(type_argument)]
                          if call_scope[:len(owner)] == owner
                          and (end < call.start_byte or len(owner) > len(scope(declaration))
                               and owner[-1][0] in {"function_definition", "lambda"})
                          and (len(owner), end) > (len(scope(declaration)), declaration.start_byte)]
                if shadow:
                    _, _, kind, binding = max(shadow, key=lambda item: (len(item[0]), item[1]))
                    issues.append({"kind": "material_schema_binding_shadowed", "name": text(type_argument),
                                   "binding_kind": kind, "binding_range": _span(binding),
                                   "schema_range": _span(declaration), "argument_range": _span(type_argument)})
                    continue
                fields = {}
                for statement in declaration.child_by_field_name("body").named_children:
                    if statement.type != "expression_statement":
                        continue
                    for assignment in statement.named_children:
                        if assignment.type != "assignment":
                            continue
                        name = assignment.child_by_field_name("left")
                        annotation = assignment.child_by_field_name("type")
                        if name.type == "identifier" and annotation is not None:
                            fields[text(name)] = (text(annotation), assignment.child_by_field_name("right") is not None)
                if not fields:
                    continue
                superclass = declaration.child_by_field_name("superclasses")
                bases = [] if superclass is None else [text(n) for n in _children(superclass) if n.type != "keyword_argument"]
                qualifiers = [] if superclass is None else [text(n) for n in _children(superclass) if n.type == "keyword_argument"]
                for data_slot, data in enumerate(arguments):
                    if data.type != "dictionary":
                        continue
                    if any(node.type != "pair" for node in _children(data)):
                        issues.append({"kind": "material_mapping_unpack_unresolved", "range": _span(data)})
                        continue
                    values = {}
                    for pair in _children(data):
                        key, value = pair.child_by_field_name("key"), pair.child_by_field_name("value")
                        if key.type == "string":
                            decoded = string(key)
                            if decoded is not None:
                                values[decoded] = value
                    alignment = tuple(sorted((kind, value_kind(values[name]) if name in values else "absent", default)
                                             for name, (kind, default) in fields.items()))
                    records.append({"kind": "typed_argument_alignment", "target": target, "bases": bases,
                                    "type_slot": type_slot, "data_slot": data_slot, "alignment": alignment,
                                    "class_keywords": qualifiers, "call_range": _span(call),
                                    "schema_range": _span(declaration)})
            cli_arguments = []
            for argument in arguments:
                literal = string(argument) if argument.type in STRINGS else None
                constant = argument.type in STRINGS | {"integer", "float", "true", "false", "none", "ellipsis", "concatenated_string"}
                cli_arguments.append({"literal": literal, "constant": constant,
                                      "expression": text(argument), "range": _span(argument)})
            if any(row["literal"] is not None and FLAG.fullmatch(row["literal"]) for row in cli_arguments):
                records.append({"kind": "cli_arguments", "target": target, "arguments": cli_arguments,
                                "call_range": _span(call), "call": text(call)})

    for node in nodes:
        children = _children(node)
        if node.type not in {"jsx_attribute", "pair", "keyword_argument"} or len(children) < 2:
            continue
        key, value = children[0], children[-1]
        if value.type not in STRINGS:
            continue
        field = text(key).strip("\"'")
        decoded = string(value)
        if decoded is None:
            continue
        for name, shape, comparisons, numeric in _function_shapes(decoded):
            siblings = []
            for sibling in _children(node.parent):
                children = _children(sibling)
                if sibling.type not in {"jsx_attribute", "pair", "keyword_argument"} or len(children) < 2:
                    continue
                sibling_key, sibling_value = children[0], children[-1]
                number = text(sibling_value).strip("{} ")
                if not NUMBER.fullmatch(number):
                    continue
                for position, scalar, unit in numeric:
                    if unit == "unitless":
                        other = Decimal(number)
                        siblings.append({"position": position, "field": text(sibling_key).strip("\"'"),
                                         "comparison": "<" if scalar < other else ">" if scalar > other else "=",
                                         "range": _span(sibling)})
            records.append({"kind": "configuration_expression", "field": field, "function": name,
                            "shape": shape, "comparisons": comparisons, "siblings": siblings, "range": _span(node)})

    if suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}:
        bindings = JavaScriptBindings(raw, root)

        def receiver_key(node):
            if node.type == "identifier":
                return ("binding", bindings.key(text(node), node))
            if node.type == "member_expression":
                return ("member", receiver_key(node.child_by_field_name("object")),
                        text(node.child_by_field_name("property")))
            return ("source_expression", *_span(node))

        def member(call):
            function = call.child_by_field_name("function")
            if function is None or function.type not in {"member_expression", "subscript_expression"}:
                return None
            obj, prop = function.child_by_field_name("object"), function.child_by_field_name("property")
            if obj is None or prop is None:
                return None
            return {"receiver": text(obj), "receiver_key": receiver_key(obj), "name": text(prop)}

        calls = [node for node in nodes if node.type == "call_expression"]
        members = [(node, member(node)) for node in calls]
        members = [(node, value) for node, value in members if value is not None]

        def execution_scope(node):
            parent = node.parent
            while parent is not None and parent.type not in JavaScriptBindings.FUNCTIONS:
                parent = parent.parent
            return _span(root if parent is None else parent)

        writes = defaultdict(list)
        for node in nodes:
            if node.type == "variable_declarator":
                name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
                declaration = True
            elif node.type in {"assignment_expression", "augmented_assignment_expression"}:
                name, value = node.child_by_field_name("left"), node.child_by_field_name("right")
                if node.type == "augmented_assignment_expression":
                    value = None
                declaration = False
            elif node.type == "update_expression":
                name, value = node.child_by_field_name("argument"), None
                declaration = False
            else:
                continue
            if name is not None and name.type == "identifier" and (value is not None or not declaration):
                writes[bindings.key(text(name), node, declaration=declaration)].append((node, value))

        def resolve_alias(value, trail, seen=frozenset()):
            """Follow an unchanged lexical binding, never an arbitrary array."""
            while value.type == "parenthesized_expression":
                value = _children(value)[0]
            if value.type != "identifier":
                return value
            key = bindings.key(text(value), value)
            if key in seen:
                return None
            definitions = [(node, source) for node, source in writes[key] if node.end_byte < value.start_byte]
            if len(definitions) != 1 or definitions[0][1] is None:
                if definitions:
                    issues.append({"kind": "material_record_alias_reassigned", "range": _span(value),
                                   "definition_ranges": [_span(node) for node, _ in definitions]})
                return None
            definition, source = definitions[0]
            trail.append({"binding": key, "definition_range": _span(definition), "use_range": _span(value)})
            return resolve_alias(source, trail, seen | {key})
        for call, entry in members:
            arguments = call.child_by_field_name("arguments")
            funcs = [node for node in arguments.named_children if node.type in CALLBACKS]
            literals = [node for node in arguments.named_children if node.type in STRINGS]
            registrations = [(node, string(node)) for node in literals]
            if funcs and any(value is not None for _, value in registrations):
                records.append({"kind": "callback_registration", **entry, "range": _span(call),
                                "strings": [value for _, value in registrations if value is not None],
                                "callback_ranges": [_span(node) for node in funcs]})
            records.append({"kind": "member_call", **entry, "range": _span(call)})
            parent = call.parent
            while parent is not None and parent.type not in CALLBACKS:
                parent = parent.parent
            if parent is None or parent.parent is None or parent.parent.type != "arguments":
                continue
            consumer = parent.parent.parent
            if consumer is None or consumer.type != "call_expression":
                continue
            consumption = member(consumer)
            if consumption is None:
                continue
            earlier = [node for node, other in members if other["receiver_key"] == entry["receiver_key"]
                       and other["name"] == entry["name"] and node.start_byte < parent.start_byte
                       and consumer.start_byte <= node.start_byte < consumer.end_byte]
            if earlier:
                records.append({"kind": "repeat_in_result_callback", **entry, "consumer": consumption["name"],
                                "first_range": _span(earlier[0]), "callback_range": _span(call)})
        for declaration in nodes:
            if declaration.type != "variable_declarator":
                continue
            name, value = declaration.child_by_field_name("name"), declaration.child_by_field_name("value")
            if name.type != "identifier" or value is None:
                continue
            key = bindings.key(text(name), declaration, declaration=True)
            invoked = [call for call in calls if call.child_by_field_name("function") is not None
                       and call.child_by_field_name("function").type == "identifier"
                       and bindings.key(text(call.child_by_field_name("function")), call) == key
                       and call.start_byte > declaration.end_byte
                       and execution_scope(call) == execution_scope(declaration)]
            if not invoked:
                continue
            invocation = min(invoked, key=lambda call: call.start_byte)
            overwrite = [node for node, _ in writes[key]
                         if declaration.end_byte < node.end_byte < invocation.start_byte
                         and execution_scope(node) == execution_scope(declaration)]
            if overwrite:
                issues.append({"kind": "material_indexed_callable_reassigned", "definition_range": _span(declaration),
                               "overwrite_ranges": [_span(node) for node in overwrite], "invocation_range": _span(invocation)})
                continue
            alias_path = []
            value = resolve_alias(value, alias_path)
            if value is None or value.type != "subscript_expression":
                continue
            arguments = resolve_alias(value.child_by_field_name("object"), alias_path)
            if arguments is None or arguments.type != "member_expression" or text(arguments.child_by_field_name("property")) not in {"args", "arguments"}:
                continue
            recorded = resolve_alias(arguments.child_by_field_name("object"), alias_path)
            if recorded is None:
                continue
            producer = None
            if recorded.type == "member_expression" and text(recorded.child_by_field_name("property")) in {"lastCall", "firstCall"}:
                producer = recorded.child_by_field_name("object")
            elif recorded.type == "call_expression":
                record_call = member(recorded)
                if record_call is not None and record_call["name"] == "getCall":
                    producer = recorded.child_by_field_name("function").child_by_field_name("object")
            if producer is None:
                continue
            producer_path = []
            source = resolve_alias(producer, producer_path)
            if source is None or not producer_path:
                issues.append({"kind": "material_call_record_producer_unresolved", "range": _span(value)})
                continue
            producer_range = producer_path[-1]["definition_range"]
            source_call = member(source) if source.type == "call_expression" else None
            if source_call is None or source_call["name"] not in {"spy", "stub"}:
                issues.append({"kind": "material_call_record_producer_unresolved", "range": _span(value),
                               "producer_range": producer_range})
                continue
            records.append({"kind": "recorded_callback_argument_invocation", "definition_range": _span(declaration),
                            "invocation_range": _span(invocation), "producer_range": producer_range,
                            "producer": source_call, "record_range": _span(recorded),
                            "alias_path": alias_path + producer_path,
                            "argument_slot": text(value.child_by_field_name("index")),
                            "certainty": "recorded_argument_static_stage_candidate_not_target_effect"})
    return {"records": records, "issues": issues}


def _single_opportunities(program, analysis, guidance):
    issue = guidance["issue"]
    names, flags = set(IDENTIFIER.findall(issue)), set(FLAG.findall(issue))
    public = guidance["terms"]
    records = analysis["material_source_facts"]["records"]
    result = []

    def emit(group, key, level, specificity, receipt):
        result.append({"group": group, "key": key, "level": level,
                       "specificity": specificity, "receipt": receipt})

    for record in records:
        kind = record["kind"]
        if kind == "typed_argument_alignment" and _terms(record["target"]) & public:
            bases = tuple(sorted({term for base in record["bases"] for term in _terms(base) & public}))
            alignment = _freeze(record["alignment"])
            key = (kind, record["target"], bases, record["type_slot"], record["data_slot"],
                   tuple(record["class_keywords"]), alignment)
            primitive = {"int", "str", "float", "bool", "bytes", "NoneType"}
            different = sum(declared in primitive and supplied in primitive and declared != supplied
                            for declared, supplied, _ in alignment)
            absent = sum(supplied == "absent" for _, supplied, _ in alignment)
            # This is one isolated source-kind contrast, not a claim that a
            # converter rejects a string supplied to an integer declaration.
            specificity = (bool(bases), different == 1 and absent == 0, different > 0, -absent)
            emit(("typed_argument", record["target"], bases), key, 3, specificity, record)
        elif kind == "configuration_expression" and _terms(record["field"]) & public:
            fact = (kind, record["field"], record["function"], _freeze(record["shape"]),
                    _freeze(record["comparisons"]))
            sibling = tuple(sorted({("configuration_numeric_relation", record["field"], record["function"],
                                     row["position"], row["field"], row["comparison"])
                                    for row in record["siblings"] if _terms(row["field"]) & public}, key=repr))
            emit(("configuration_input", record["field"], record["function"]),
                 (fact, sibling), 3, (bool(sibling),), record)
        elif kind == "cli_arguments":
            arguments = record["arguments"]
            boundaries = [i for i, row in enumerate(arguments) if row["literal"] in flags]
            for start in boundaries:
                stop = next((i for i in boundaries if i > start), len(arguments))
                bound = [row for row in arguments[start + 1:stop] if not row["constant"]]
                if len(bound) < 2:
                    continue
                port = arguments[start]["literal"]
                expressions = tuple(row["expression"] for row in bound)
                distinct = len(set(expressions)) > 1
                companions = tuple(sorted(arguments[i]["literal"] for i in boundaries if i != start))
                key = ("cli_argument_identity", port, len(bound),
                       "distinct_expressions" if distinct else "repeated_expression", companions)
                emit(("cli_input", port), key, 3, (distinct,),
                     {"kind": "public_cli_argument_segment", "port": port, "call_range": record["call_range"],
                      "argument_expressions": expressions, "argument_ranges": [row["range"] for row in bound]})

    relations = program_relations(program, analysis)
    for api, rows in relations.items():
        short = re.split(r"[.:/]", api)[-1]
        if short not in names or not _terms(short):
            continue
        for row in rows:
            if not row["observation_roles"]:
                continue
            observed = tuple(sorted({fact[0] for fact in row["observation_roles"]}))
            before = tuple(sorted({fact[1] for fact in row["receiver_phase"][0]}))
            after = tuple(sorted({fact[1] for fact in row["receiver_phase"][1]}))
            conditions = tuple(row["input_conditions"])
            key = ("observed_public_operation", short, conditions, before, after, observed)
            hard = any(fact[0] in {"assert", "historical_predicate", "historical_condition", "observer_call"}
                       for fact in row["observation_roles"])
            emit(("public_operation", short), key, 1, (hard, bool(before or after), bool(conditions)),
                 {"kind": "operation_profile", "api": api, "profile": row["profile"],
                  "ranges": row["operation_ranges"], "observation_roles": row["observation_roles"],
                  "receiver_phase": row["receiver_phase"]})

    members = [row for row in records if row["kind"] == "member_call"
               and row["name"] in names and _terms(row["name"])]
    registrations = [row for row in records if row["kind"] == "callback_registration"]
    for target in members:
        for registration in registrations:
            if (_freeze(registration["receiver_key"]) != _freeze(target["receiver_key"])
                    or registration["range"][0] >= target["range"][0]):
                continue
            strings = tuple(value for value in registration["strings"] if value in issue)
            if not strings:
                continue
            key = ("registered_callback_then_target", target["name"], registration["name"], strings)
            emit(("callback_observation", target["name"]), key, 3, (True,),
                 {"kind": "same_lexical_receiver_callback_candidate", "receiver": target["receiver"],
                  "receiver_key": target["receiver_key"], "registration_range": registration["range"],
                  "target_range": target["range"], "callback_ranges": registration["callback_ranges"],
                  "certainty": "static_candidate_not_execution_or_effect_ownership"})
    for record in records:
        if (record["kind"] == "repeat_in_result_callback" and record["name"] in names
                and _terms(record["name"])):
            key = ("repeat_in_result_callback", record["name"], record["consumer"])
            emit(("result_callback_repeat", record["name"]), key, 3, (True,), record)
        elif record["kind"] == "recorded_callback_argument_invocation":
            # Capturing and invoking a recorded argument is a source fact even
            # without particular prose words. Public operations in this same
            # validation program supply a stronger retrieval context, not a
            # claim that the callback belongs to or activates those operations.
            targets = [{"api": api, "ranges": row["operation_ranges"]}
                       for api, rows in relations.items()
                       if re.split(r"[.:/]", api)[-1] in names | set(guidance["operation_contract"]["operation_names"])
                       and _terms(re.split(r"[.:/]", api)[-1])
                       for row in rows]
            key = ("recorded_callback_argument_invocation", record["argument_slot"], record["producer"]["name"])
            emit(("deferred_call_stage", "recorded_argument"), key, 3 if targets else 1, (bool(targets),),
                 {**record, "public_operation_context": targets,
                  "task_relation": "same_validation_program" if targets else "generic_recorded_argument"})
    return result


def rank_single_programs(programs, analyses, agent_indices, guidance, *, limit=10):
    """Rotate concrete unary opportunities; unrelated program size adds no gain."""
    available, unresolved = [], []
    for index in agent_indices:
        program, analysis = programs[index], analyses[index]
        problems = analysis["issues"] + analysis["material_source_facts"]["issues"]
        if problems:
            unresolved.append({"program": program["id"], "issues": problems})
        for opportunity in _single_opportunities(program, analysis, guidance):
            available.append({"id": hashlib.sha256((program["id"] + "\0A_only").encode()).hexdigest(),
                              "A": program["id"], "B": None,
                              "connections": [{"kind": "within_validation_program"}],
                              "name": program["name"], "bytes": len(program["text"].encode()), **opportunity})
    chosen, used, seen_keys, group_uses = [], set(), set(), Counter()
    while available and len(chosen) < limit:
        def order(candidate):
            return (-candidate["level"], group_uses[_freeze(candidate["group"])],
                    tuple(-int(value) for value in candidate["specificity"]), candidate["bytes"],
                    candidate["A"], repr(candidate["key"]))
        candidate = min(available, key=order)
        group, key = _freeze(candidate["group"]), _freeze(candidate["key"])
        chosen.append({**candidate, "unary_rank": len(chosen) + 1, "group_visit": group_uses[group]})
        used.add(candidate["A"])
        seen_keys.add(key)
        group_uses[group] += 1
        available = [row for row in available if row["A"] not in used and _freeze(row["key"]) not in seen_keys]
    return {"candidates": chosen, "unresolved": unresolved}


def _condition_slot(fact):
    kind = fact[0]
    if kind == "field_choice":
        return kind, fact[1], fact[2][0]
    if kind == "dispatch_choice":
        return kind, _freeze(fact[1]), fact[2][0]
    if kind == "configuration_choice":
        return kind, fact[1], _freeze(fact[2]), fact[3][0]
    if kind == "controlled_setup":
        return kind, fact[1], tuple(sorted({value[0] for value in fact[2]}))
    if kind == "callback_shared_input":
        return kind, fact[1], fact[2]
    return _freeze(fact)


def _primary_receipt(entry):
    if entry['source_callback_matches']:
        receipt = entry['source_callback_matches'][0]
        return ('source_callback', _freeze(receipt['relation_key'])), receipt, 0
    if entry["source_parameter_matches"]:
        receipt = entry["source_parameter_matches"][0]
        mutation, target = receipt["mutation"], receipt["target"]
        key = ("source_parameter", _freeze(mutation["target"]), _freeze(target["target"]),
               _freeze(receipt["producer_alignment"]), mutation["guard"]["input_slot"], target["guard"]["input_slot"],
               _freeze(target["guard"]["guard"]["state"]), target["guard"]["guard"]["operator"], mutation["operator"],
               "positive" if mutation["delta"] > 0 else "negative" if mutation["delta"] < 0 else "zero")
        return key, receipt, 0
    if entry["source_effect_matches"]:
        receipt = entry["source_effect_matches"][0]
        key = ("source_effect", receipt["target_configuration"], receipt["donor_configuration"],
               tuple(receipt["shared_typed_fields"]), receipt["source_consumer"])
        return key, receipt, 0
    receipt = next((row for row in entry["target_relation_receipts"] if row["key"][1] == "A"), None)
    if receipt is None:
        return None, None, 2
    key = receipt["key"]
    if key[2] == "target_condition":
        phase = tuple(sorted(set(tuple(value) for value in key[3][2])))
        shape = ("condition_slot", _condition_slot(key[4]), phase)
    elif key[2] == "input_ingredients":
        shape = ("ingredient_slots", *sorted((_condition_slot(key[3]), _condition_slot(key[4])), key=repr))
    else:
        raise ValueError(key[2])
    return (key[0], key[2], _freeze(receipt["receiver_producers"]), shape), receipt, 1


def select_material_candidates(programs, analyses, agent_indices, ab_candidates, ab_evidence, guidance, *, budget=10):
    """Alternate AB/U queues, refill empty slots, and preserve dominated material.

    Later AB can replace unary items only when each entire unary program is
    identically one of its two actual endpoints. Existing AB packages remain.
    An old unary opportunity is retained as available material, never claimed
    executed. No two donors or cross-package proof union are synthesized.
    """
    unary = rank_single_programs(programs, analyses, agent_indices, guidance, limit=budget)
    counts, ordered = Counter(), []
    for rank, (candidate, evidence) in enumerate(zip(ab_candidates, ab_evidence), 1):
        primary, receipt, tier = _primary_receipt(evidence)
        group = primary if primary is not None else ("unclassified", rank)
        counts[group] += 1
        ordered.append({**candidate, "original_AB_rank": rank, "opportunity_key": primary,
                        "opportunity_receipt": receipt, "source_receipt_tier": tier, "occurrence": counts[group]})
    ordered.sort(key=lambda row: (row["source_receipt_tier"], row["occurrence"], row["original_AB_rank"]))
    streams = {"AB": list(ordered), "U": list(unary["candidates"])}
    selected, visible, skipped = [], set(), []

    def endpoints(candidate):
        return {identity for identity in (candidate["A"], candidate["B"]) if identity is not None}

    def take(kind):
        while streams[kind]:
            candidate = streams[kind].pop(0)
            if kind == "U" and candidate["A"] in visible:
                skipped.append({"A": candidate["A"], "reason": "identical_program_already_offered",
                                "unary_opportunity_not_claimed_executed": True})
                continue
            return candidate
        return None

    for slot in range(budget):
        requested = "AB" if slot % 2 == 0 else "U"
        actual, candidate = requested, take(requested)
        if candidate is None:
            actual = "U" if requested == "AB" else "AB"
            candidate = take(actual)
        if candidate is None:
            break
        selected.append({**candidate, "stream": actual, "requested_stream": requested})
        visible.update(endpoints(candidate))
    initial = [dict(candidate) for candidate in selected]
    initial_materials = set().union(*(endpoints(candidate) for candidate in initial))
    replacements, redundant = [], set()

    def retained(candidate):
        return {"program": candidate["A"], "old_candidate": candidate["id"], "old_opportunity_key": candidate["key"],
                "old_opportunity_receipt": candidate["receipt"], "basis": "same_exact_program_id_is_one_endpoint"}

    for candidate in selected:
        if candidate["B"] is not None:
            continue
        covering = next((row for row in selected if row["B"] is not None and candidate["A"] in endpoints(row)), None)
        if covering is None:
            continue
        redundant.add(candidate["id"])
        covering.setdefault("retained_unary_materials", []).append(retained(candidate))
        replacements.append({"existing_AB_candidate": covering["id"], "original_AB_rank": covering["original_AB_rank"],
                             "removed_A_only_candidates": [candidate["id"]], "preserved_programs": [candidate["A"]]})
    selected = [candidate for candidate in selected if candidate["id"] not in redundant]

    def refill(reason):
        while len(selected) < budget:
            identities = {candidate["id"] for candidate in selected}
            candidate = next((row for row in ordered if row["id"] not in identities), None)
            if candidate is None:
                break
            selected.append({**candidate, "stream": "AB", "requested_stream": reason})

    refill("refill_redundant_unary")
    for candidate in ordered:
        if any(row["id"] == candidate["id"] for row in selected):
            continue
        positions = [i for i, row in enumerate(selected) if row["B"] is None and row["A"] in endpoints(candidate)]
        if not positions:
            continue
        removed = [selected[i] for i in positions]
        new = {**candidate, "stream": "AB", "requested_stream": "material_domination",
               "retained_unary_materials": [retained(row) for row in removed]}
        selected = [row for i, row in enumerate(selected) if i not in positions]
        selected.insert(min(positions), new)
        replacements.append({"new_AB_candidate": candidate["id"], "original_AB_rank": candidate["original_AB_rank"],
                             "removed_A_only_candidates": [row["id"] for row in removed],
                             "preserved_programs": [row["A"] for row in removed]})
        refill("refill_after_domination")
    offered = {candidate["id"] for candidate in selected}
    assert len(selected) <= budget and len(offered) == len(selected)
    assert initial_materials <= set().union(*(endpoints(candidate) for candidate in selected))
    evidence = []
    for rank, candidate in enumerate(selected, 1):
        candidate["offered_rank"] = rank
        opportunity = ({"key": candidate["key"], "receipt": candidate["receipt"]} if candidate["B"] is None else
                       {"key": candidate["opportunity_key"], "receipt": candidate["opportunity_receipt"]})
        evidence.append({"candidate": candidate["id"], "opportunity": opportunity,
                         "original_AB_rank": None if candidate["B"] is None else candidate["original_AB_rank"]})
    queued = {candidate["A"] for candidate in unary["candidates"]}
    return {"candidates": selected, "evidence": evidence,
            "budget_receipt": {"policy": "alternate_AB_U_with_exact_material_domination", "budget": budget,
                               "AB_order": [{"original_AB_rank": row["original_AB_rank"], "key": row["opportunity_key"],
                                             "source_receipt_tier": row["source_receipt_tier"]} for row in ordered],
                               "single_queue": unary["candidates"], "initial_candidates": initial,
                               "replacements": replacements, "skipped": skipped, "unresolved": unary["unresolved"]},
            "deferred_candidates": [row for row in ordered + unary["candidates"] if row["id"] not in offered],
            "unranked_A_programs": [programs[index]["id"] for index in agent_indices if programs[index]["id"] not in queued]}
