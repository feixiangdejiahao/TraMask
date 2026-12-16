"""Transfer a representation at a value's use, retaining its actual consumer.

An input can refer back to its own definition. A callback can supply a
wrapped value to a callable's factory. In both cases the enclosing program
stays fixed and a second observed use supplies the alternative representation.
"""

import json
import posixpath
from collections import defaultdict
from itertools import pairwise

from .behavior_paths import Contrast, Edit, position
from .callable_result_edits import _args, _record, _unwrap
from .consumption import Consumption
from .directed_index import _grammar
from .event_flow import _origin
from .js_public_identity import SUFFIXES
from .recursive_schema_witness import Nonliteral, literal
from .structural_recurrence import infer, transplant


def _node(index, at):
    return index.roots[at[0]].named_descendant_for_byte_range(*index.calls[at]["range"])


def _point(index, label, node):
    return index.location.get((label, (node.start_byte, node.end_byte)))


def _documents(index):
    """Match a local back edge to a possible branch through actual readers."""
    hosts, donors = [], defaultdict(dict)
    for label, calls in index.by_label.items():
        path = index.uses[label]["path"]
        raw = index.raw[label]
        if b"#/" not in raw or not path.endswith(SUFFIXES):
            continue
        groups = defaultdict(list)
        for at in calls:
            event = index.events[at]
            if event["receiver"] is not None and event["read"]:
                groups[(label, event["receiver"]), index.calls[at]["api"]].append(at)
        for (at, method), readers in groups.items():
            call = _node(index, at)
            if call.type != "call_expression" or b"#/" not in call.text:
                continue
            args = _args(call)
            if len(args) != 1 or args[0].type != "object":
                continue
            try:
                doc = literal(args[0], raw, _grammar(path))
            except Nonliteral:
                continue
            samples, kinds, witnesses = [], [], []
            for reader in readers:
                use = _node(index, reader)
                if use.type != "call_expression" or len(operands := _args(use)) != 1:
                    continue
                try:
                    data = literal(operands[0], raw, _grammar(path))
                except Nonliteral:
                    continue
                samples.append(data)
                kinds.append(operands[0].type)
                witnesses.append(reader)
            role = infer(doc, samples, kinds=kinds)
            if not role:
                continue
            api = index.calls[at]["api"]
            if api.startswith("."):
                api = posixpath.normpath(posixpath.join(posixpath.dirname(path), api))
            key = api, method, role["field"]
            witness = witnesses[role["sample"]["read"]]
            if role["choice"]:
                donors[key].setdefault(label, (at, role, witness))
            elif label.startswith("U"):
                hosts.append((key, at, role, doc, args[0], witness))

    for key, at, host, doc, leaf, consumer in hosts:
        label = at[0]
        for donor, other, source in donors[key].values():
            if donor[0] == label:
                continue
            edit = transplant(doc, host, other)
            obj = doc
            for name in edit["site"]:
                # literal preserves the source order and rejects duplicate keys.
                pairs = [p for p in leaf.named_children if p.type == "pair"]
                leaf = pairs[list(obj).index(name)].child_by_field_name("value")
                obj = obj[name]
            where = ".".join(edit["site"])
            route = "".join("[*]" if k is None else "." + k for k in host["route"])
            example = "".join(
                f"[{k}]" if isinstance(k, int) else "." + k
                for k in edit["input"]["path"]
            )
            old = leaf.text.decode()
            new = json.dumps(edit["after"], ensure_ascii=False)
            location = position(index.raw[label], leaf.start_byte)
            reader = index.call(consumer)
            sample = json.dumps(edit["from_input"]["terminal"], ensure_ascii=False)
            yield Contrast(
                at,
                donor,
                "arg0." + where,
                f"Preserve {label}'s root reference, definition and enclosing fields. Use the same nested input in both rows.",
                f"Keep {old} at {where}.",
                f"At {location} replace only {where} by {new}. Transfer {donor[0]}'s possible alternative around this reference, keeping the enclosing definition intact.",
                f"Record construction or its exception first. If successful use {reader}, replacing one value on input{route} at input{example} with {sample} from {index.call(source)} in both rows. Record the result or error.",
                consumer=consumer,
                window=(consumer,),
                delta=Edit(old, new, reader, (leaf.start_byte, leaf.end_byte)),
            )
            break


def _temporary(index, label, value):
    """Trace a const into an adjacent return without duplicating its initializer."""
    if value.type != "identifier":
        return value

    origin = _origin(value, index.definitions[label])
    binding = origin.parent
    if (
        not binding
        or binding.type != "variable_declarator"
        or binding.child_by_field_name("name").text != value.text
    ):
        return value
    stmt = binding.parent
    if (
        stmt.type != "lexical_declaration"
        or stmt.children[0].text != b"const"
        or stmt.named_child_count != 1
    ):
        return value
    use = value
    while use.parent and use.parent != stmt.parent:
        use = use.parent
    if use.type != "return_statement" or use.prev_named_sibling != stmt:
        return value
    return origin


def _suppliers(index, maker, *, follow_constants):
    """Walk whole operands backwards, crossing only directly supplied callbacks."""
    label = maker[0]
    pending = [(maker, (maker,))]
    seen = set()
    while pending:
        at, route = pending.pop()
        if at in seen:
            continue
        seen.add(at)
        pending.extend(
            ((label, n), ((label, n), *route))
            for n in index.events[at]["direct"].values()
        )
        for item in index.calls[at]["inputs"]:
            if not item["slot"].startswith("arg"):
                continue
            _, arg = index.origin(at, item["slot"])
            if arg.type not in {
                "arrow_function",
                "function_expression",
                "generator_function",
            }:
                continue
            body = arg.child_by_field_name("body")
            if body.type == "statement_block":
                last = next(
                    (s for s in reversed(body.named_children) if s.type != "comment"),
                    None,
                )
                if (
                    not last
                    or last.type != "return_statement"
                    or not last.named_children
                ):
                    continue
                body = last.named_children[0]
            ret = _unwrap(body)
            if follow_constants:
                ret = _temporary(index, label, ret)
            if ret.type != "call_expression":
                continue
            call = _point(index, label, ret)
            if call:
                pending.append((call, (call, *route)))
                yield call, route


def _readers(index, label):
    """Link a factory to a later zero-argument read of its callable's result."""
    makers = {}
    for at in index.by_label[label]:
        use = index.events[at]["read"]
        invoke = use and index.location.get((label, tuple(use)))
        if not invoke or not any(
            i["slot"] == "callable" for i in index.calls[invoke]["inputs"]
        ):
            continue
        sources = index.events[invoke]["direct"]
        if sources.get("callable") != at[1]:
            # A factory may export the callable as a destructured binding.
            declaration = _node(index, at).parent
            if declaration.type != "variable_declarator":
                continue
            names = declaration.child_by_field_name("name")
            if names.type != "object_pattern" or not any(
                n.type == "shorthand_property_identifier_pattern"
                and n.text.decode() == index.operands(invoke)["callable"]
                for n in names.named_children
            ):
                continue
        parts = index.calls[at]["api"].rsplit(".", 2)
        payload = sources.get("arg0")
        if (
            len(parts) != 3
            or payload is None
            or "arg1" in index.operands(invoke)
            or _node(index, at).type != "call_expression"
        ):
            continue
        port = parts[0], parts[2], index.calls[label, payload]["api"]
        makers[invoke] = port, at
    if not makers:
        return
    for read in index.by_label[label]:
        if not index.events[read]["read"] or set(index.operands(read)) != {"receiver"}:
            continue
        receiver, value = index.origin(read, "receiver")
        invoke = _point(index, label, _unwrap(value))
        if invoke in makers:
            port, maker = makers[invoke]
            yield port, maker, invoke, read, receiver.text.decode()


def _returns(index, *, follow_constants=True):
    """Try the unwrapped producer value with a witnessed round-trip reader."""
    hosts = []
    donors = defaultdict(dict)
    for label in index.by_label:
        if not index.uses[label]["path"].endswith(SUFFIXES):
            continue
        for port, maker, invoke, read, receiver in _readers(index, label):
            method = index.calls[read]["api"].rsplit(".", 1)[-1]
            if label.startswith("U"):
                for at, route in _suppliers(
                    index, maker, follow_constants=follow_constants
                ):
                    args = _args(_node(index, at))
                    if len(args) != 1:
                        continue
                    value = (
                        _temporary(index, label, args[0])
                        if follow_constants
                        else args[0]
                    )
                    if value.type in {"new_expression", "object"}:
                        hosts.append(
                            (port, at, route, invoke, read, receiver, method, args[0])
                        )
            # The other example supplies a record and independently checks
            # the same record through a reader of the callable's result.
            check = _node(index, read)
            while check.parent.type in {"await_expression", "parenthesized_expression"}:
                check = check.parent
            if check.parent.type != "arguments":
                continue
            checked = {v for n in check.parent.named_children if (v := _record(n))}
            if not checked:
                continue
            for arg in _args(_node(index, maker)):
                producer = _point(index, label, arg)
                if not producer or arg.type != "call_expression":
                    continue
                api = index.calls[producer]["api"].rsplit(".", 2)
                if (
                    len(api) == 3
                    and (api[0], api[2]) == (port[0], method)
                    and any(_record(n) in checked for n in _args(arg))
                ):
                    donors[port].setdefault((method, label), read)

    for port, at, route, invoke, read, receiver, old, payload in hosts:
        label = at[0]
        seen = set()
        for (method, _), donor in donors[port].items():
            if method == old or donor[0] == label:
                continue
            if method in seen:
                continue
            # Keep the callback-to-invocation history. The public read is
            # witnessed in the peer, not at the return inside the callback.
            calls = (at, *route, invoke)
            slots, kinds = [], []
            for origin, use in pairwise(calls):
                direct = [
                    slot
                    for slot, j in index.events[use]["direct"].items()
                    if j == origin[1]
                ]
                if len(direct) == 1:
                    slots.append(direct[0])
                    kinds.append("direct")
                else:
                    slots.append("callable" if use == invoke else "callback")
                    kinds.append("derived")
            observation = Consumption(
                calls,
                tuple(slots),
                tuple(kinds),
                tuple(index.calls[donor]["range"]),
                donor[0],
            )
            if not index.reverse.extend(observation):
                continue
            seen.add(method)
            before, after = index.call(at), payload.text.decode()
            span = tuple(index.calls[at]["range"])
            observe = f"{receiver}.{method}()"
            first = index.events[invoke]["read"]
            before_read = index.text(label, first) if first else ""
            keep_read = (
                f"Record {before_read} first. "
                if before_read.startswith(receiver + ".") and "(" not in before_read
                else ""
            )
            yield Contrast(
                at,
                donor,
                "callback return",
                f"Use {label}'s original factory, registration, callback inputs, intermediate effects and {index.call(invoke)} in each row.",
                f"Keep the callback return {before}.",
                f"At {position(index.raw[label], span[0])} remove only the outer call from that return. Return {after} directly.",
                f"{keep_read}In each row replace {index.call(read)} with {observe} from {donor[0]}. Read the result once before cleanup. Preserve preceding field values even on read error, recording the result or exception.",
                window=(*route, invoke, read),
                consumer=invoke,
                observation=observation,
                delta=Edit(before, after, observe, span),
            )


def value_routes(index, callback_check=None):
    yield from _documents(index)
    candidates = list(_returns(index))
    if candidates:
        from .callback_types import CallbackCheck

        check = callback_check if callback_check is not None else CallbackCheck()
        yield from check(index, candidates)


def return_clients(hosts, programs, sites):
    """Cheap necessary signatures for _returns, before parsing repository clients.

    Use the producer of the invoked callable and the producer of its input.
    Match the factory's package and operation plus the input constructor.
    Only _returns establishes the actual reader and returned record.
    """

    def ports(i):
        calls = sites[i]["sites"]
        if not any(any(x["slot"] == "callable" for x in c["inputs"]) for c in calls):
            return
        apis = {tuple(c["range"]): c["api"] for c in calls}
        for call in calls:
            providers = {p["slot"]: p["operation_ranges"] for p in call["providers"]}
            if "callable" not in providers or "arg0" not in providers:
                continue
            for _, start, end in providers["callable"]:
                name = apis.get((start, end))
                # Some recorded operations are outside this fragment.
                if not name:
                    continue
                parts = name.rsplit(".", 2)
                if len(parts) == 3:
                    for _, lo, hi in providers["arg0"]:
                        if (lo, hi) in apis:
                            yield parts[0], parts[2], apis[lo, hi]

    needed = {
        key for i in hosts if programs[i]["path"].endswith(SUFFIXES) for key in ports(i)
    }
    if not needed:
        return
    for i, p in enumerate(programs):
        if i in hosts or p["kind"] not in {"repository_test", "registration_unknown"}:
            continue
        if not p["path"].endswith(SUFFIXES):
            continue
        if not needed.isdisjoint(ports(i)):
            yield i
