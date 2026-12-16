"""Bound whole-value routes to first production input ports and patch roots.

This external experiment reuses the frozen Go binder and IdentityFlow. A
constructor's returned receiver may establish a task-rooted context; this is
not a summary of its struct fields, returned AST, runtime, or mutation effects.
"""

from collections import defaultdict, deque

from ..source_parameter_relations import _nodes, _span
from ..source_task_entries import _go_arguments, _go_direct_calls
from .identity_flow import IdentityFlow, guards, merge, receipt, unique


class PortFlow(IdentityFlow):
    def evaluate(
        self,
        source,
        node,
        environment,
        declaration,
        *,
        slot=0,
        seen=frozenset(),
        mutations=True,
        literal_seed=False,
    ):
        if (
            node.type in ("raw_string_literal", "interpreted_string_literal")
            and not literal_seed
        ):
            # Mutation/alias inspection reuses an already seeded literal. It
            # must not silently lose that origin when looking through writes.
            literal_seed = any(
                o["kind"] == "formal_test_literal"
                and o["source"] == source.sid
                and o["range"] == list(_span(node))
                for o in self.origins.values()
            )
        # Keep the original whole string literal when a root supplies it via
        # a local alias. Original IdentityFlow seeded only directly written args.
        if node.type == "identifier" and literal_seed:
            key = source.key(node)
            if key in seen:
                return None
            writes = [r for r in source.definitions[key] if r[0] <= node.start_byte]
            if writes:
                vals = [
                    self.evaluate(
                        source,
                        rhs,
                        environment,
                        declaration,
                        slot=output,
                        seen=seen | {key},
                        mutations=mutations,
                        literal_seed=True,
                    )
                    for _, rhs, output in writes
                    if rhs is not None
                ]
                result = merge(
                    vals,
                    reason=None
                    if len(writes) == 1
                    else {
                        "reason": "competing_local_definitions",
                        **receipt(source, node),
                    },
                )
            else:
                result = environment.get(key)
            if result is not None and mutations:
                hazards = self.mutations_before(
                    source, node, environment, declaration, result["origins"]
                )
                if hazards:
                    result = {
                        **result,
                        "identity": False,
                        "unknown": unique(result["unknown"] + hazards),
                    }
            return result
        if literal_seed and node.type == "parenthesized_expression":
            return self.evaluate(
                source,
                node.named_children[0],
                environment,
                declaration,
                slot=slot,
                seen=seen,
                mutations=mutations,
                literal_seed=True,
            )
        if literal_seed and node.type in (
            "call_expression",
            "type_conversion_expression",
        ):
            if node.type == "type_conversion_expression":
                function = node.child_by_field_name("type")
                actuals = [node.child_by_field_name("operand")]
            else:
                function = node.child_by_field_name("function")
                actuals = list(node.child_by_field_name("arguments").named_children)
            spelling = source.text(function)
            conversion = (
                spelling in ("string", "[]byte")
                and len(actuals) == 1
                and (spelling == "[]byte" or source.unbound_function_name(function))
                and self.index.declaration(source.package, "", spelling) is None
            )
            if not conversion:
                values = [
                    self.evaluate(
                        source,
                        a,
                        environment,
                        declaration,
                        seen=seen,
                        mutations=mutations,
                        literal_seed=True,
                    )
                    for a in actuals
                ]
                return merge(
                    values,
                    reason={
                        "reason": "derived_or_unmodeled_call_result",
                        "result_slot": slot,
                        **receipt(source, node),
                    },
                )
        return super().evaluate(
            source,
            node,
            environment,
            declaration,
            slot=slot,
            seen=seen,
            mutations=mutations,
            literal_seed=literal_seed,
        )

    def field_boundary(self, declaration, environment):
        source = declaration["file"]
        body = declaration["node"].child_by_field_name("body")
        if body is None:
            return []
        out = []
        for node in _nodes(body):
            if node.type != "keyed_element":
                continue
            value = self.evaluate(source, node, environment, declaration)
            if value:
                out.append(
                    {
                        "reason": "input_value_enters_struct_or_container_field",
                        "declaration": self.index.receipt(declaration),
                        "location": receipt(source, node),
                        "origins": value["origins"],
                        "guards": guards(source, node, declaration),
                    }
                )
        return out

    def walk(self, declaration, environment=None, path=(), active=frozenset()):
        environment = {} if environment is None else environment
        if declaration["id"] in active:
            self.unresolved.append(
                {
                    "reason": "recursive_helper_route_deferred",
                    "declaration": self.index.receipt(declaration),
                }
            )
            return
        source = declaration["file"]
        for call in _go_direct_calls(declaration):
            target = self.index.call(source, call)
            actuals = list(call.child_by_field_name("arguments").named_children)
            values = [
                self.evaluate(
                    source,
                    a,
                    environment,
                    declaration,
                    literal_seed=self.formal_literals and not path,
                )
                for a in actuals
            ]
            if not any(v and v["origins"] for v in values):
                continue
            if target is None:
                self.unresolved.append(
                    {
                        "reason": "value_reaches_unbound_call",
                        "call": receipt(source, call),
                        "origins": sorted(
                            {o for v in values if v for o in v["origins"]}
                        ),
                    }
                )
                continue
            child, trace = target
            child_env = {}
            bindings = _go_arguments(source, call, child, trace)
            production = child["file"] in self.index.production
            for position, binding in enumerate(bindings):
                if binding["kind"] != "positional" or len(binding["actuals"]) != 1:
                    continue
                actual = binding["actuals"][0]
                matching = [
                    v
                    for a, v in zip(actuals, values)
                    if list(_span(a)) == actual["range"]
                ]
                if not matching or matching[0] is None:
                    continue
                supplied = matching[0]
                step = {
                    "relation": "source_bound_actual_to_formal",
                    "call": receipt(source, call),
                    "caller": self.index.receipt(declaration),
                    "target": self.index.receipt(child),
                    "actual": actual,
                    "formal": binding["formal"],
                    "resolver_trace": trace,
                    "guards": guards(source, call, declaration),
                }
                row = {
                    "contract": self.contract(child, position, binding),
                    "origins": supplied["origins"],
                    "identity": supplied["identity"],
                    "whole_value": supplied["whole_value"],
                    "unknown": supplied["unknown"],
                    "route": [*path, *supplied["steps"], step],
                    "receiver_uses": self.receiver_uses(source, declaration, call),
                    "first_production_port": production,
                    "execution_claim": False,
                }
                self.rows.append(row)
                if not supplied["whole_value"]:
                    continue
                formal_node = next(
                    n
                    for n in _nodes(child["node"])
                    if list(_span(n)) == binding["formal"]["range"]
                )
                child_env[child["file"].key(formal_node, declaration=True)] = {
                    **supplied,
                    "steps": [],
                }
            if not child_env:
                continue
            if production:
                self.unresolved.extend(self.field_boundary(child, child_env))
            else:
                self.walk(
                    child,
                    child_env,
                    (
                        *path,
                        {
                            "caller": self.index.receipt(declaration),
                            "call": receipt(source, call),
                            "target": self.index.receipt(child),
                            "guards": guards(source, call, declaration),
                        },
                    ),
                    active | {declaration["id"]},
                )


class PatchRoots:
    """A shortest source-bound direct-call witness to an actual changed body."""

    def __init__(self, index, changed_callables):
        self.index = index
        self.by_receipt = {}
        self.routes = {}
        callers = defaultdict(list)
        wanted = {(path, name, tuple(span)) for path, name, span in changed_callables}
        self.unresolved = []
        found = set()
        for source in index.production:
            for declaration in source.declarations:
                if declaration["kind"] != "callable":
                    continue
                name = (
                    declaration["owner"] + "." if declaration["owner"] else ""
                ) + declaration["name"]
                key = (source.path, name, tuple(_span(declaration["node"])))
                rec = index.receipt(declaration)
                self.by_receipt[(rec["source"], tuple(rec["range"]))] = declaration
                if key in wanted:
                    found.add(key)
                    self.routes[declaration["id"]] = (
                        None,
                        {**rec, "basis": "changed_callable_body"},
                    )
                for call in _go_direct_calls(declaration):
                    target = index.call(source, call)
                    if target is not None:
                        child, trace = target
                        callers[child["id"]].append(
                            (
                                declaration["id"],
                                {
                                    **rec,
                                    "basis": "bound_direct_call",
                                    "call": receipt(source, call),
                                    "callee": index.receipt(child),
                                    "resolver_trace": trace,
                                },
                            )
                        )
        self.unresolved = [
            {
                "reason": "changed_callable_not_in_submitted_query_index",
                "path": p,
                "name": n,
                "range": list(s),
            }
            for p, n, s in sorted(wanted - found)
        ]
        pending = deque(self.routes)
        while pending:
            child = pending.popleft()
            for parent, edge in callers[child]:
                if parent not in self.routes:
                    self.routes[parent] = (child, edge)
                    pending.append(parent)

    def path(self, declaration):
        identity = declaration["id"]
        result = []
        if identity not in self.routes:
            return None
        while True:
            child, edge = self.routes[identity]
            result.append(edge)
            if child is None:
                return result
            identity = child

    def declaration(self, receipt):
        return self.by_receipt.get((receipt["source"], tuple(receipt["range"])))

    def admit(self, row):
        if row["contract"] is None or not row["whole_value"] or not row["identity"]:
            return {
                "status": "unknown",
                "reason": "whole_value_identity_or_formal_not_proven",
            }
        declaration = self.declaration(row["contract"]["declaration"])
        if declaration is None:
            return {
                "status": "unknown",
                "reason": "port_is_not_submitted_production_declaration",
            }
        direct = self.path(declaration)
        if direct is not None:
            return {
                "status": "admitted",
                "basis": "bound_port_callable_to_changed_body",
                "source_path": direct,
                "execution_claim": False,
                "input_to_changed_value_semantics_claim": False,
            }
        uses = []
        constructor = row["route"][-1]["call"]
        for use in row["receiver_uses"]:
            if (
                use["target"] is None
                or use["call"]["range"][0] < constructor["range"][1]
            ):
                continue
            target = self.declaration(use["target"])
            path = None if target is None else self.path(target)
            if path is not None:
                uses.append(
                    {
                        "constructor_call": constructor,
                        "receiver_use": use,
                        "source_path": path,
                    }
                )
        if uses:
            return {
                "status": "admitted",
                "basis": "same_constructor_result_receiver_to_changed_body",
                "receiver_connections": uses,
                "execution_claim": False,
                "remaining_unknown": [
                    "struct_field_and_alias_mutation_not_sliced",
                    "returned_value_semantics_not_summarized",
                ],
            }
        return {
            "status": "unknown",
            "reason": "input_port_or_constructor_receiver_has_no_bound_patch_body_route",
            "receiver_uses": row["receiver_uses"],
            "AST_to_compiler_or_runtime_value_connection": "unknown; common frontend is not a semantic equivalence proof",
        }
