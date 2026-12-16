"""Use natural setup contrasts to select a missing result observation.

For a Go call with two named results, require the same constructor, producer,
and check on result two in both validation programs. One program adds a bound
constructor option and explicitly discards result one. The other program
actually queries result one. Find that query in the discarded slot's bound
production declarations.
"""

from collections import defaultdict

from .anchors import _parser
from .program_bindings import GoBindings
from .source_parameter_relations import _nodes


def _f(n, field):
    return n.child_by_field_name(field)


def _text(n):
    return n.text.decode()


def _args(n):
    if args := _f(n, "arguments"):
        return [a for a in args.named_children if a.type != "comment"]
    return [_f(n, "operand")] if n.type == "type_conversion_expression" else []


def _base(n):
    call = _f(n, "function") or _f(n, "type")
    if call is not None and call.type in {"generic_type", "index_expression"}:
        return _f(call, "type") or _f(call, "operand")
    return call


def _assignment(call):
    if call.parent.type != "expression_list" or len(call.parent.named_children) != 1:
        return None
    stmt = call.parent.parent
    if (
        stmt.type in {"short_var_declaration", "assignment_statement"}
        and _f(stmt, "right") == call.parent
    ):
        return stmt


def _span(n):
    return n.start_byte, n.end_byte


class GoTestSource:
    """Exact source positions and lexical keys from one historical file."""

    def __init__(self, record):
        self.root = _parser(".go").parse(record["text"].encode()).root_node
        self.bindings = GoBindings(record["text"].encode(), self.root)
        self.file_identity = (record["path"], record["sha256"])

    def exact(self, pair):
        a, b = pair
        n = self.root.descendant_for_byte_range(a, b - 1)
        return n if _span(n) == (a, b) and not n.has_error else None

    def key(self, n, *, declare=False):
        return self.bindings.key(_text(n), n, declaration=declare)

    def checker(self, call, tracked):
        name = _base(call)
        if name is None or name.type != "selector_expression":
            return
        owner = _f(name, "operand")
        if owner.type != "identifier":
            return
        if self.key(owner)[:-1] != self.bindings.file:
            return
        args = _args(call)
        positions = [
            i
            for i, a in enumerate(args)
            if a.type == "identifier" and self.key(a) == tracked
        ]
        if len(positions) == 1:
            return (
                self.file_identity,
                _text(owner),
                _text(_f(name, "field")),
                len(args),
                positions[0],
            )


def _decl(seed):
    d = seed["callee"]
    return (d["source"], *d["range"])


def _owner_trace(src, body, p, seeds):
    by_range = {tuple(s["A_call"]["range"]): s for s in seeds if s["output"] == 0}
    for loc, seed in by_range.items():
        call = src.exact(loc)
        if call is None or call.type != "call_expression":
            continue
        f = _base(call)
        if (
            f is None
            or f.type != "selector_expression"
            or _f(f, "operand").type != "identifier"
        ):
            continue
        stmt = _assignment(call)
        if stmt is None or stmt.type != "short_var_declaration":
            continue
        values = _f(stmt, "left").named_children
        if len(values) != 2 or any(
            n.type != "identifier" or _text(n) == "_" for n in values
        ):
            continue
        scope = stmt
        while scope is not None and scope.type not in {
            "function_declaration",
            "method_declaration",
            "func_literal",
        }:
            scope = scope.parent
        if scope is None or scope.type == "func_literal":
            continue
        nodes = list(_nodes(_f(scope, "body")))
        owner = src.key(_f(f, "operand"))
        factories = []
        for n in nodes:
            if n.start_byte >= stmt.start_byte or n.type not in {
                "short_var_declaration",
                "assignment_statement",
            }:
                continue
            left = _f(n, "left").named_children
            if any(
                v.type == "identifier"
                and src.key(v, declare=n.type == "short_var_declaration") == owner
                for v in left
            ):
                factories.append(n)
        if len(factories) != 1:
            continue
        init = factories[0]
        lhs = _f(init, "left").named_children
        if src.key(lhs[0], declare=init.type == "short_var_declaration") != owner:
            continue
        right = _f(init, "right").named_children
        if len(right) != 1 or _span(right[0]) not in by_range:
            continue
        factory = right[0]
        result = src.key(values[0], declare=True)
        secondary = src.key(values[1], declare=True)
        checks = set()
        ignored = []
        directly_returned = False
        reads = defaultdict(list)
        limit = min(
            (
                n.start_byte
                for n in nodes
                if n.start_byte > stmt.end_byte
                and n.type in {"short_var_declaration", "assignment_statement"}
                and any(
                    v.type == "identifier"
                    and src.key(v, declare=n.type == "short_var_declaration")
                    == secondary
                    for v in _f(n, "left").named_children
                )
            ),
            default=scope.end_byte,
        )
        for n in nodes:
            if n.start_byte < stmt.end_byte:
                continue
            if (
                n.type == "call_expression"
                and n.start_byte < limit
                and (check := src.checker(n, secondary))
            ):
                checks.add(check)
            if n.type == "identifier" and src.key(n) == result:
                if (
                    n.parent.type == "expression_list"
                    and n.parent.parent.type == "assignment_statement"
                    and _f(n.parent.parent, "left").text == b"_"
                    and _f(n.parent.parent, "right") == n.parent
                ):
                    ignored.append(_span(n.parent.parent))
                elif (
                    n.parent.type == "expression_list"
                    and n.parent.parent.type == "return_statement"
                ):
                    directly_returned = len(n.parent.named_children) == 1
                else:
                    reads[result].append(n)
        if not checks:
            continue
        source_args = _args(factory)
        use_nodes = nodes
        role = "direct"
        if scope != body:
            if not directly_returned or not (
                scope.start_byte < body.start_byte or scope.start_byte >= body.end_byte
            ):
                continue
            helpers = []
            for n in _nodes(_f(body, "body")):
                if n.type not in {"type_conversion_expression", "call_expression"}:
                    continue
                head = _base(n)
                if (
                    head is not None
                    and _text(head) == _text(_f(scope, "name"))
                    and src.key(head)[:-1] == src.bindings.file
                    and (helper_assignment := _assignment(n)) is not None
                ):
                    lhs = _f(helper_assignment, "left").named_children
                    if len(lhs) == 1 and lhs[0].type == "identifier":
                        helpers.append(
                            (
                                n,
                                src.key(
                                    lhs[0],
                                    declare=helper_assignment.type
                                    == "short_var_declaration",
                                ),
                            )
                        )
            if len(helpers) != 1:
                continue
            invocation, result = helpers[0]
            params = _f(scope, "parameters").named_children
            if source_args and source_args[-1].type == "variadic_argument":
                # Substitute only a direct spread of this helper's variadic formal.
                var = params[-1]
                if var.type != "variadic_parameter_declaration" or _text(
                    _f(var, "name")
                ) != _text(source_args[-1].named_children[0]):
                    continue
                source_args = source_args[:-1] + _args(invocation)[len(params) - 1 :]
            use_nodes = list(_nodes(_f(body, "body")))
            role = "returned_from_local_helper"
            ignored = []
        observed = set()
        for n in use_nodes:
            if n.type != "call_expression" or not _args(n):
                continue
            head = _base(n)
            if head is None or head.type != "selector_expression":
                continue
            obj = _f(head, "operand")
            if (
                obj.type == "identifier"
                and src.key(obj) == result
                and n.parent.type == "argument_list"
                and n.parent.parent.type == "call_expression"
            ):
                observed.add((_text(_f(head, "field")), *_span(n)))
        if not observed and (not ignored or reads[result]):
            continue
        yield {
            "A": p["id"],
            "file": p["source"],
            "body": list(p["body_range"]),
            "constructor": _decl(by_range[_span(factory)]),
            "operation": _decl(seed),
            "constructor_span": _span(factory),
            "operation_span": loc,
            "checks": checks,
            "args": tuple(_text(n) for n in source_args),
            "arg_calls": tuple(_span(n) in by_range for n in source_args),
            "operation_args": tuple(_text(n) for n in _args(call)),
            "discard": ignored,
            "observed": sorted(observed),
            "role": role,
        }


def source_examples(programs, tables, sources):
    seeds = defaultdict(list)
    for s in tables["recovery"]["seeds"]:
        if s["output"] == 0:
            seeds[s["A"], s["A_call"]["source"]].append(s)
    files = {}
    result = []
    for p in programs:
        key = p["id"], p["source"]
        if key not in seeds:
            continue
        if p["source"] not in files:
            files[p["source"]] = GoTestSource(sources[p["source"]])
        src = files[p["source"]]
        body = src.exact(p["body_range"])
        if body is not None and body.type == "function_declaration":
            result.extend(_owner_trace(src, body, p, seeds[key]))
    return result


def transfers(examples, tables):
    """Keep only a one-argument addition and peer use on the same source result."""
    peers = defaultdict(list)
    for r in examples:
        if r["observed"]:
            peers[r["constructor"], r["operation"], r["operation_args"]].append(r)
    declarations = defaultdict(set)
    for c in tables["recovery"]["connections"]:
        if (
            c["kind"] == "returned_object_consumer_declaration"
            and c["seed"]["output"] == 0
            and c["consumer"]["method_layer"] == 1
        ):
            declarations[c["A"], _decl(c["seed"]), c["observer"]["name"]].add(c["B"])
    for a in examples:
        if not a["discard"] or not a["args"]:
            continue
        for b in peers[a["constructor"], a["operation"], a["operation_args"]]:
            if a["A"] == b["A"] or not a["checks"] & b["checks"]:
                continue
            changes = [
                i
                for i, bound in enumerate(a["arg_calls"])
                if bound and a["args"][:i] + a["args"][i + 1 :] == b["args"]
            ]
            if len(changes) != 1:
                continue
            for method, start, stop in b["observed"]:
                for decl in sorted(declarations[a["A"], a["operation"], method]):
                    yield {
                        "A": a["A"],
                        "B": decl,
                        "control_test": b["A"],
                        "method": method,
                        "constructor": a["constructor"],
                        "operation": a["operation"],
                        "host": a["operation_span"],
                        "peer": b["operation_span"],
                        "removed_option": a["args"][changes[0]],
                        "remaining": b["args"],
                        "same_secondary_check": sorted(a["checks"] & b["checks"]),
                        "first_result_discard": a["discard"],
                        "peer_primary_read": [start, stop],
                        "peer_source": b["file"],
                        "peer_body": b["body"],
                        "peer_binding": b["role"],
                    }


def rank_observers(tests, tables, sources, programs, size):
    """Select one observer per constructor and operation using independent peer tests."""
    import hashlib
    import json

    refs = {r['id']: r for r in tables['material_refs']}
    offers = transfers(source_examples(tests.values(), tables, sources), tables)
    groups = defaultdict(lambda: defaultdict(set))
    relations = defaultdict(list)
    bundles = {}
    for offer in offers:
        a, b = offer['A'], offer['B']
        if b not in bundles:
            ref = refs[b]
            raw = sources[ref['source']]['text'].encode()
            text = b'\n'.join(raw[i:j] for i,j in ref['ranges']).decode()
            packet = dict(ref, text=text, agent_eligible=False, agent_carrier_ids=[],
                          basis='frozen_bound_observer_ranges', recovered_program=b)
            packet['id'] = hashlib.sha256(json.dumps(packet, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            bundles[b] = packet
        peer = tests[offer['control_test']]
        groups[offer['constructor'], offer['operation']][a, b].add((peer['path'], peer['name']))
        donor = bundles[b]['id']
        relations[a, donor].append({**offer, 'declaration_material': b, 'B': donor})
    winners = []
    for alternatives in groups.values():
        winners.append(min((-len(peers), size(programs[a]) + size(bundles[b]), a, bundles[b]['id'])
                           for (a,b), peers in alternatives.items()))
    used = set()
    ranking = []
    for _, _, a, b in sorted(winners):
        if b not in used:
            ranking.append({'A': a, 'B': b, 'reads': relations[a, b]})
            used.add(b)
    return ranking[:10], {p['id']:p for p in bundles.values()}
