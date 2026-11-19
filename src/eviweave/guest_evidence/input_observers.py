from collections import Counter, defaultdict
from functools import lru_cache

from ..source_parameter_relations import _nodes, _span


def material_contains(material, source, span):
    return any(
        piece["source"] == source
        and any(a <= span[0] < span[1] <= b for a, b in piece["ranges"])
        for piece in [material, *material["parts"]]
    )


def testing_receiver(source, node):
    if node is None or node.type != "identifier":
        return False
    kind = source.types.get(source.key(node))
    if kind is None:
        return False
    return source.text(kind) == "*testing.T" and "testing" in source.unnamed_imports


def observed_uses(source, declaration, *, indexed=False):
    """Reference a unique direct result slot. Unrelated calls and rebinding get no credit."""
    found = defaultdict(list)
    for node in _nodes(declaration):
        if node.type == "if_statement":
            cond = node.child_by_field_name("condition")
            if cond is None:
                continue
            errors = []
            for op in _nodes(node.child_by_field_name("consequence")):
                if op.type != "call_expression":
                    continue
                fn = op.child_by_field_name("function")
                if fn.type == "selector_expression" and testing_receiver(
                    source, fn.child_by_field_name("operand")
                ):
                    if source.text(fn.child_by_field_name("field")) in {
                        "Fatal",
                        "Fatalf",
                        "Fail",
                        "FailNow",
                        "Error",
                        "Errorf",
                    }:
                        errors.append(source.receipt(op))
            if not errors:
                continue
            arguments = [cond]
            family = "test_failure_condition"
        elif node.type == "call_expression":
            fn = node.child_by_field_name("function")
            if fn.type != "selector_expression":
                continue
            operand = fn.child_by_field_name("operand")
            if operand.type != "identifier" or not source.unbound_function_name(
                operand
            ):
                continue
            alias = source.text(operand)
            imported = list(source.imports[alias]) + [
                path for path in source.unnamed_imports if path.split("/")[-1] == alias
            ]
            if len(imported) != 1:
                continue
            member = source.text(fn.child_by_field_name("field"))
            args = node.child_by_field_name("arguments").named_children
            if imported[0] == "fmt" and member in {"Print", "Printf", "Println"}:
                family = "stdout@fmt." + member
            elif (
                imported[0].split("/")[-1] in {"require", "assert"}
                and args
                and testing_receiver(source, args[0])
                and member
                in {
                    "Equal",
                    "NotEqual",
                    "NoError",
                    "Error",
                    "ErrorContains",
                    "ErrorIs",
                    "Nil",
                    "NotNil",
                    "True",
                    "False",
                    "Contains",
                    "NotContains",
                    "Len",
                    "Same",
                    "Empty",
                    "NotEmpty",
                    "EqualError",
                }
            ):
                family = "assertion_call@" + imported[0] + "." + member
            else:
                continue
            arguments, errors = args, []
        else:
            continue
        # Do not credit identifiers inside unrelated computations, selectors or nested calls.
        for arg_no, argument in enumerate(arguments):
            nodes = (
                [argument]
                if argument.type == "identifier"
                else [
                    child
                    for child in argument.named_children
                    if child.type == "identifier"
                ]
                if node.type == "if_statement" and argument.type == "binary_expression"
                else []
            )
            if (
                indexed
                and argument.type == "index_expression"
                and argument.child_by_field_name("operand").type == "identifier"
            ):
                nodes = [argument.child_by_field_name("operand")]
            for identifier in nodes:
                definition = source.definition(identifier)
                if definition is None or definition[0].type != "call_expression":
                    continue
                provider, slot = definition
                observer_node = argument if node.type == "if_statement" else node
                found[_span(provider)].append(
                    {
                        "source": source.sid,
                        "path": source.path,
                        "observer": source.receipt(observer_node),
                        "text": source.text(observer_node),
                        "consumer": family,
                        "argument": arg_no,
                        "result_slot": slot,
                        "identifier": source.text(identifier),
                        "binding_use": source.receipt(identifier),
                        "producer_call": {
                            **source.receipt(provider),
                            "text": source.text(provider),
                        },
                        "failure_calls": errors,
                    }
                )
    return found


def receipt(source, node):
    return {**source.receipt(node), "text": source.text(node)}


def syntax_node(index, record):
    node = index.file(record["source"]).root.descendant_for_byte_range(*record["range"])
    assert _span(node) == tuple(record["range"])
    return node


def bindings(source, decl):
    return [
        source.key(name, declaration=True)
        for parameter in decl.child_by_field_name("parameters").named_children
        for name in parameter.children_by_field_name("name")
    ]


def bound_observer_arguments(index, outer, source, decl, obs):
    """Resolve the other assertion arguments to this wrapper's concrete caller."""
    call = syntax_node(index, obs["observer"])
    if call.type != "call_expression":
        return (), []
    args = call.child_by_field_name("arguments").named_children
    if not obs["consumer"].startswith("assertion_call@") or len(args) < 3:
        return (), []
    params = bindings(source, decl)
    values = []
    for i, arg in enumerate(args[1:3], 1):
        if i == obs["argument"]:
            continue
        value = arg
        if value.type == "identifier":
            defined = source.definition(value)
            if defined and defined[1] == 0:
                value = defined[0]
        if outer:
            caller = index.file(outer["call"]["source"])
            site = syntax_node(index, outer["call"])
            actuals = site.child_by_field_name("arguments").named_children
            for ident in _nodes(value):
                if ident.type != "identifier" or source.key(ident) not in params:
                    continue
                pos = params.index(source.key(ident))
                if pos >= len(actuals):
                    continue
                actual = actuals[pos]
                recipe = (
                    source.raw[value.start_byte : ident.start_byte]
                    + b"$argument"
                    + source.raw[ident.end_byte : value.end_byte]
                )
                values.append(
                    (
                        recipe.decode(),
                        caller.text(actual),
                        {
                            "wrapper_expression": receipt(source, value),
                            "wrapper_formal": source.text(ident),
                            "caller_actual": receipt(caller, actual),
                        },
                    )
                )
        if value.type in {
            "interpreted_string_literal",
            "raw_string_literal",
            "int_literal",
            "float_literal",
            "true",
            "false",
            "nil",
            "composite_literal",
        }:
            values.append(
                ("$literal", source.text(value), {"literal": receipt(source, value)})
            )
    return tuple(x for recipe, actual, _ in values for x in (recipe, actual)), [
        x[-1] for x in values
    ]


def make_observer(index):
    @lru_cache(maxsize=None)
    def observations(sid, start, end):
        source = index.file(sid)
        return observed_uses(
            source, source.root.descendant_for_byte_range(start, end), indexed=True
        )

    @lru_cache(maxsize=None)
    def outgoing(sid, start, end):
        """Members refer to this exact expression and output slot, through one variable."""
        src = index.file(sid)
        decl = src.root.descendant_for_byte_range(start, end)
        result = defaultdict(list)
        for site in _nodes(decl):
            if site.type == "return_statement":
                if not site.named_children:
                    continue
                values = site.named_children[0].named_children
                for pos, actual in enumerate(values):
                    if actual.type == "identifier" and (
                        definition := src.definition(actual)
                    ):
                        result[_span(definition[0])].append(
                            ("returned", definition[1], pos, site, actual)
                        )
            elif site.type == "call_expression":
                for pos, actual in enumerate(
                    site.child_by_field_name("arguments").named_children
                ):
                    if actual.type == "identifier" and (
                        definition := src.definition(actual)
                    ):
                        result[_span(definition[0])].append(
                            ("consumed", definition[1], pos, site, actual)
                        )
        return result

    @lru_cache(maxsize=None)
    def enclosing_function(sid, start, end):
        node = index.file(sid).root.descendant_for_byte_range(start, end)
        while node.type not in {
            "function_declaration",
            "method_declaration",
            "func_literal",
        }:
            node = node.parent
        return sid, *_span(node)

    def function(r):
        return enclosing_function(r["source"], *r["range"])

    def verify(material, row):
        path = [s for s in row["route"] if "call" in s]
        endpoint = path[-1]
        item = {"observations": []}
        caller = endpoint["caller"]
        input_site = endpoint["call"]
        if not index.in_material(caller["source"], caller["range"]):
            return []
        starts = [(input_site, "actual_call_result")] + [
            (u["call"], "same_constructor_result_receiver:" + u["target"]["name"])
            for u in row["receiver_uses"]
            if u["target"] and u["call"]["source"] == caller["source"]
        ]
        for site, basis in starts:
            for ob in observations(caller["source"], *caller["range"]).get(
                tuple(site["range"]), ()
            ):
                scope = function(ob["observer"])
                if scope == function(ob["producer_call"]) == function(
                    input_site
                ) and all(scope == function(f) for f in ob["failure_calls"]):
                    item["observations"].append(
                        {**ob, "link": basis, "input_endpoint": input_site}
                    )
        counts = Counter()
        path = [s for s in row["route"] if "call" in s]
        endpoint = path[-1]
        starts = [(endpoint["call"], endpoint["target"])]
        starts.extend(
            (u["call"], u["target"]) for u in row["receiver_uses"] if u["target"]
        )
        for call, first in starts:
            caller = endpoint["caller"]
            if not index.in_material(caller["source"], caller["range"]):
                continue
            # A continuation either consumes the immediate result, or the
            # result explicitly returned by the exact helper at this call.
            work = [(caller, call, None, [], path[-2] if len(path) >= 2 else None)]
            if len(path) >= 2:
                above = path[-2]
                assert (
                    above["target"]["source"] == caller["source"]
                    and above["target"]["range"] == caller["range"]
                )
                for kind, slot, return_slot, site, actual in outgoing(
                    caller["source"], *caller["range"]
                ).get(tuple(call["range"]), ()):
                    if (
                        kind != "returned"
                        or function(call) != function(caller)
                        or function(receipt(index.file(caller["source"]), actual))
                        != function(caller)
                    ):
                        continue
                    work.append(
                        (
                            above["caller"],
                            above["call"],
                            return_slot,
                            [
                                {
                                    "provider": call,
                                    "provider_slot": slot,
                                    "returned_at": receipt(
                                        index.file(caller["source"]), actual
                                    ),
                                    "helper_return_slot": return_slot,
                                    "bound_caller": above["call"],
                                }
                            ],
                            path[-3] if len(path) >= 3 else None,
                        )
                    )
            for scope, origin, wanted, relay, outer in work:
                src = index.file(scope["source"])
                decl = syntax_node(index, scope)
                for kind, slot, arg, consumer, actual in outgoing(
                    scope["source"], *scope["range"]
                ).get(tuple(origin["range"]), ()):
                    if kind != "consumed" or (wanted is not None and wanted != slot):
                        continue
                    if function(origin) != function(receipt(src, consumer)):
                        continue
                    target = index.call(src, consumer)
                    if target is None:
                        continue
                    callee = target[0]
                    types = callee["file"].results(callee["node"])
                    if not types:
                        continue
                    # The output observation must belong to the same material.
                    for obs in observations(scope["source"], *scope["range"]).get(
                        _span(consumer), ()
                    ):
                        if function(obs["observer"]) != function(
                            receipt(src, consumer)
                        ) or any(
                            function(f) != function(obs["observer"])
                            for f in obs["failure_calls"]
                        ):
                            continue
                        result_slot = obs["result_slot"]
                        if result_slot >= len(types):
                            continue
                        expected, bound_refs = bound_observer_arguments(
                            index, outer, src, decl, obs
                        )
                        owner = index.receipt(callee)
                        role = "error" if types[result_slot] == "error" else "value"
                        sample = {
                            **obs,
                            "link": "bound_result_to_argument:"
                            + first["name"]
                            + "->"
                            + owner["name"]
                            + ":"
                            + role,
                            "result_kind": role,
                            "result_type": types[result_slot],
                            "input_endpoint": endpoint["call"],
                            "input_result_provider": call,
                            "helper_return": relay,
                            "transferred_result_slot": slot,
                            "consumer_argument": arg,
                            "argument_read": receipt(src, actual),
                            "consumer_declaration": owner,
                            "bound_observer_arguments": expected,
                            "observer_argument_bindings": bound_refs,
                        }
                        if sample not in item["observations"]:
                            item["observations"].append(sample)
                            counts[role] += 1
        return item["observations"]

    return verify
