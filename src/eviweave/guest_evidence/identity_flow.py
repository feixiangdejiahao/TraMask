"""Static Go whole-value input routes, using EviWeave's existing source binder.

No repository code is compiled or executed. A route is a potential source path;
guards and mutation boundaries remain attached, independently of execution IO.
"""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import PurePosixPath

from ..source_parameter_relations import _nodes, _span
from ..source_task_entries import _go_arguments, _go_direct_calls, _GoTaskIndex


def receipt(source, node):
    return {**source.receipt(node), "text": source.text(node)}


def unique(rows):
    return list({json.dumps(row, sort_keys=True): row for row in rows}.values())


def value(origins=(), *, identity=True, whole_value=True, steps=(), unknown=()):
    return {
        "origins": sorted(set(origins)),
        "identity": identity,
        "whole_value": whole_value,
        "steps": list(steps),
        "unknown": unique(unknown),
    }


def merge(values, *, reason=None):
    present = [v for v in values if v is not None and v["origins"]]
    if not present:
        return None
    return value(
        [o for v in present for o in v["origins"]],
        identity=reason is None and len(present) == 1 and present[0]["identity"],
        whole_value=reason is None and len(present) == 1 and present[0]["whole_value"],
        steps=[s for v in present for s in v["steps"]],
        unknown=[u for v in present for u in v["unknown"]]
        + ([] if reason is None else [reason]),
    )


def guards(source, node, declaration):
    answer, parent = [], node.parent
    while parent is not None and parent != declaration["node"]:
        if parent.type in {
            "if_statement",
            "for_statement",
            "expression_switch_statement",
            "type_switch_statement",
            "select_statement",
        }:
            condition = parent.child_by_field_name("condition") or parent
            answer.append(
                {
                    "reason": "control_path_not_executed_or_solved",
                    "statement": receipt(source, parent),
                    "condition": receipt(source, condition),
                    "contained_in": receipt(source, node),
                }
            )
        parent = parent.parent
    return answer


def snapshot_index(sources, source_ids, metadata):
    """One version per path, derived exclusively from a named source view."""
    versions, missing, conflicts = defaultdict(lambda: defaultdict(list)), [], []
    for sid in sorted(set(source_ids)):
        if sid not in sources:
            missing.append(
                {
                    "reason": "source_text_not_recovered",
                    "source": sid,
                    **metadata.get(sid, {}),
                }
            )
            continue
        entry = sources[sid]
        versions[entry["path"]][entry["sha256"]].append(sid)
    for path, by_sha in versions.items():
        if len(by_sha) > 1:
            conflicts.append(
                {
                    "reason": "source_view_version_conflict",
                    "path": path,
                    "sources_by_sha256": dict(by_sha),
                }
            )
    rejected = {row["path"] for row in conflicts}
    snapshot = {
        sid: sources[sid]
        for sid in source_ids
        if sid in sources and sources[sid]["path"] not in rejected
    }
    sha = {
        path: next(iter(rows))
        for path, rows in versions.items()
        if path not in rejected
    }
    index = _GoTaskIndex(snapshot, sha)
    index.material({"id": "cli-source-view", "source": "", "ranges": [], "parts": []})
    return index, {
        "sources": [
            {"source": sid, "path": e["path"], "sha256": e["sha256"]}
            for sid, e in snapshot.items()
        ],
        "missing": missing,
        "conflicts": conflicts,
    }


class IdentityFlow:
    def __init__(
        self, index, *, execution=None, input_binding=None, formal_literals=False
    ):
        self.index = index
        self.execution, self.input_binding = execution, input_binding
        self.formal_literals = formal_literals
        self.origins, self.rows, self.unresolved = {}, [], []

    def stdlib(self, source, function):
        if function.type != "selector_expression":
            return None
        operand = function.child_by_field_name("operand")
        if operand.type != "identifier" or not source.unbound_function_name(operand):
            return None
        alias, name = (
            source.text(operand),
            source.text(function.child_by_field_name("field")),
        )
        paths = list(source.imports.get(alias, ()))
        paths += [p for p in source.unnamed_imports if p.rsplit("/", 1)[-1] == alias]
        return (paths[0], name) if len(set(paths)) == 1 else None

    def argv_position(self, source, node, seen=frozenset()):
        if node.type == "identifier":
            key = source.key(node)
            if key in seen:
                return None
            definition = source.definition(node)
            return (
                None
                if definition is None
                else self.argv_position(source, definition[0], seen | {key})
            )
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            actuals = node.child_by_field_name("arguments").named_children
            if self.stdlib(source, function) == ("flag", "Arg") and len(actuals) == 1:
                if actuals[0].type == "int_literal" and not any(
                    a.startswith("-") for a in self.execution["argv"][1:]
                ):
                    return int(source.text(actuals[0])) + 1
                self.unresolved.append(
                    {
                        "reason": "flag_argument_selection_not_modeled",
                        **receipt(source, node),
                    }
                )
        if node.type == "index_expression":
            operand, subscript = (
                node.child_by_field_name("operand"),
                node.child_by_field_name("index"),
            )
            if operand.type == "selector_expression" and self.stdlib(
                source, operand
            ) == ("os", "Args"):
                return (
                    int(source.text(subscript))
                    if subscript.type == "int_literal"
                    else None
                )
        return None

    def origin(self, source, node, kind, **details):
        row = {"kind": kind, **receipt(source, node), **details}
        oid = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
        self.origins[oid] = row
        return value([oid], steps=[{"relation": kind, **receipt(source, node)}])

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
        if node.type == "identifier":
            key = source.key(node)
            if key in seen:
                return None
            writes = [r for r in source.definitions[key] if r[0] <= node.start_byte]
            if not writes and key in environment:
                result = environment[key]
            elif writes:
                vals = [
                    self.evaluate(
                        source,
                        rhs,
                        environment,
                        declaration,
                        slot=output,
                        seen=seen | {key},
                        mutations=mutations,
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
                result = None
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
        if node.type == "parenthesized_expression":
            return self.evaluate(
                source,
                node.named_children[0],
                environment,
                declaration,
                slot=slot,
                seen=seen,
                mutations=mutations,
            )
        if (
            node.type in {"raw_string_literal", "interpreted_string_literal"}
            and literal_seed
        ):
            return self.origin(
                source,
                node,
                "formal_test_literal",
                decoding="deferred; exact Go literal retained; no byte source map claimed",
            )
        if node.type in {"call_expression", "type_conversion_expression"}:
            if node.type == "type_conversion_expression":
                function = node.child_by_field_name("type")
                actuals = [node.child_by_field_name("operand")]
            else:
                function = node.child_by_field_name("function")
                actuals = list(node.child_by_field_name("arguments").named_children)
            spelling = source.text(function)
            explicit_conversion = (
                spelling in {"string", "[]byte"}
                and len(actuals) == 1
                and (spelling == "[]byte" or source.unbound_function_name(function))
                and self.index.declaration(source.package, "", spelling) is None
            )
            if explicit_conversion:
                result = self.evaluate(
                    source,
                    actuals[0],
                    environment,
                    declaration,
                    seen=seen,
                    mutations=mutations,
                    literal_seed=literal_seed,
                )
                return (
                    None
                    if result is None
                    else {
                        **result,
                        "steps": result["steps"]
                        + [
                            {
                                "relation": "explicit_string_byte_conversion",
                                **receipt(source, node),
                            }
                        ],
                    }
                )
            standard = self.stdlib(source, function)
            if (
                standard in {("io/ioutil", "ReadFile"), ("os", "ReadFile")}
                and self.execution is not None
            ):
                position = self.argv_position(source, actuals[0])
                matching = [
                    a
                    for a in self.input_binding["argument_bindings"]
                    if a["argv_index"] == position
                ]
                if matching and slot == 0:
                    return self.origin(
                        source,
                        node,
                        "observed_file_read_result_slot_0",
                        binding=self.input_binding,
                        argv_binding=matching[0],
                        executable=self.execution["executable_version"],
                    )
                if matching:
                    self.unresolved.append(
                        {
                            "reason": "readfile_non_data_result_slot",
                            "slot": slot,
                            **receipt(source, node),
                        }
                    )
                return None
            vals = [
                self.evaluate(
                    source, a, environment, declaration, seen=seen, mutations=mutations
                )
                for a in actuals
            ]
            if function.type == "selector_expression":
                vals.append(
                    self.evaluate(
                        source,
                        function.child_by_field_name("operand"),
                        environment,
                        declaration,
                        seen=seen,
                        mutations=mutations,
                    )
                )
            return merge(
                vals,
                reason={
                    "reason": "derived_or_unmodeled_call_result",
                    "result_slot": slot,
                    **receipt(source, node),
                },
            )
        return merge(
            [
                self.evaluate(
                    source,
                    child,
                    environment,
                    declaration,
                    seen=seen,
                    mutations=mutations,
                )
                for child in node.named_children
            ],
            reason={
                "reason": "derived_or_unmodeled_expression",
                **receipt(source, node),
            },
        )

    def mutations_before(self, source, use, environment, declaration, origins):
        hazards = []
        for node in _nodes(declaration["node"].child_by_field_name("body")):
            if node.end_byte > use.start_byte:
                continue
            targets = []
            if node.type == "assignment_statement":
                targets = [
                    n
                    for n in node.child_by_field_name("left").named_children
                    if n.type
                    in {"index_expression", "slice_expression", "selector_expression"}
                ]
            elif node.type == "call_expression":
                function = node.child_by_field_name("function")
                if (
                    function.type == "identifier"
                    and source.text(function) in {"copy", "clear"}
                    and source.unbound_function_name(function)
                ):
                    targets = list(
                        node.child_by_field_name("arguments").named_children
                    )[:1]
            for target in targets:
                bound = self.evaluate(
                    source, target, environment, declaration, mutations=False
                )
                if bound is not None and set(bound["origins"]) & set(origins):
                    hazards.append(
                        {
                            "reason": "carrier_mutation_before_use",
                            "mutation": receipt(source, node),
                            "guards": guards(source, node, declaration),
                        }
                    )
        return hazards

    def contract(self, declaration, position, binding):
        source, node = declaration["file"], declaration["node"]
        directory = PurePosixPath(source.package[0])
        modules = [
            (root, m)
            for root, m in self.index.module_roots.items()
            if m is not None and directory.is_relative_to(root)
        ]
        if not modules:
            return None
        root, module = max(modules, key=lambda row: len(PurePosixPath(row[0]).parts))
        relative = str(directory.relative_to(root))
        package = module["module_path"] + ("" if relative == "." else "/" + relative)
        types = []
        for parameter in node.child_by_field_name("parameters").named_children:
            if parameter.type != "comment":
                types.extend(
                    [
                        re.sub(
                            r"\s+",
                            "",
                            source.text(parameter.child_by_field_name("type")),
                        )
                    ]
                    * max(1, len(parameter.children_by_field_name("name")))
                )
        signature = {
            "parameters": types,
            "results": [re.sub(r"\s+", "", t) for t in source.results(node)],
        }
        logical = {
            "module_package": package,
            "receiver": declaration["owner"],
            "declaration": declaration["name"],
            "signature": signature,
            "formal_position": position,
            "formal_type": types[position],
        }
        return {
            "logical": logical,
            "key": json.dumps(logical, sort_keys=True),
            "declaration": self.index.receipt(declaration),
            "declaration_body_sha256": hashlib.sha256(
                source.raw[node.start_byte : node.end_byte]
            ).hexdigest(),
            "formal": binding["formal"],
            "parameter": binding["parameter"],
            "module": module,
        }

    def receiver_uses(self, source, declaration, constructor):
        uses = []
        for call in _go_direct_calls(declaration):
            function = call.child_by_field_name("function")
            if function.type != "selector_expression":
                continue
            operand = function.child_by_field_name("operand")
            if operand.type != "identifier":
                continue
            definition = source.definition(operand)
            if definition is None or definition[0] != constructor or definition[1] != 0:
                continue
            bound = self.index.call(source, call)
            uses.append(
                {
                    "call": receipt(source, call),
                    "target": None if bound is None else self.index.receipt(bound[0]),
                    "guards": guards(source, call, declaration),
                    "relation": "same_constructor_result_receiver",
                    "execution_claim": False,
                }
            )
        return uses

    def walk(self, declaration, environment=None, path=(), active=frozenset()):
        environment = {} if environment is None else environment
        if declaration["id"] in active:
            self.unresolved.append(
                {
                    "reason": "recursive_source_route_deferred",
                    "declaration": self.index.receipt(declaration),
                }
            )
            return
        source = declaration["file"]
        body = declaration["node"].child_by_field_name("body")
        for node in _nodes(body):
            # Preserve the next concrete boundary; this pilot has no field or
            # repository-call result identity summary.
            if node.type not in {"keyed_element", "return_statement"}:
                continue
            bound = self.evaluate(source, node, environment, declaration)
            if bound is not None:
                self.unresolved.append(
                    {
                        "reason": (
                            "input_value_enters_struct_or_container_field"
                            if node.type == "keyed_element"
                            else "origin_reaches_return_no_call_result_summary"
                        ),
                        "declaration": self.index.receipt(declaration),
                        "location": receipt(source, node),
                        "origins": bound["origins"],
                        "guards": guards(source, node, declaration),
                    }
                )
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
            if not any(v is not None and v["origins"] for v in values):
                continue
            if target is None:
                standard = self.stdlib(source, call.child_by_field_name("function"))
                self.unresolved.append(
                    {
                        "reason": "value_reaches_unbound_call",
                        "call": receipt(source, call),
                        "stdlib": standard,
                        "origins": sorted(
                            {o for v in values if v for o in v["origins"]}
                        ),
                    }
                )
                continue
            child, trace = target
            bindings = _go_arguments(source, call, child, trace)
            child_env = {}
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
                contract = self.contract(child, position, binding)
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
                route = [*path, *supplied["steps"], step]
                row = {
                    "contract": contract,
                    "origins": supplied["origins"],
                    "identity": supplied["identity"],
                    "whole_value": supplied["whole_value"],
                    "unknown": supplied["unknown"],
                    "route": route,
                    "receiver_uses": self.receiver_uses(source, declaration, call),
                    "execution_claim": False,
                }
                self.rows.append(row)
                if not supplied["whole_value"]:
                    self.unresolved.append(
                        {
                            "reason": "derived_value_not_forwarded_as_input_identity",
                            "call": receipt(source, call),
                            "formal": binding["formal"],
                            "origins": supplied["origins"],
                            "unknown": supplied["unknown"],
                        }
                    )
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
            if child_env:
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

    def result(self):
        return {
            "origins": self.origins,
            "rows": self.rows,
            "unresolved": unique(self.unresolved + self.index.unresolved),
        }
