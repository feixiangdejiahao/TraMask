"""Bind public call occurrences to a source-derived order without editing it."""

import json
from dataclasses import asdict

from .activation import preserve_activation
from .anchors import _parser
from .behavior_paths import Edit, position
from .event_flow import _bindings, _block, _origin, _unwrap
from .observation_frontier import _nodes
from .observation_gaps import HOSTS
from .pair_guidance import resolve_pair


def _callbacks(root, definitions, construction):
    """Callbacks passed to the constructor or a later call on its result."""
    holders = [construction]
    for node in _nodes(root):
        if node.type != "call_expression" or node.start_byte < construction.end_byte:
            continue
        fn = _unwrap(node.child_by_field_name("function"))
        if (
            fn.type == "member_expression"
            and _origin(fn.child_by_field_name("object"), definitions) == construction
        ):
            holders.append(node)
    for call in holders:
        args = call.child_by_field_name("arguments")
        if args is None:
            continue
        for item in _nodes(args):
            if item.type == "identifier":
                item = _origin(item, definitions)
            if item.type in {"arrow_function", "function_expression"}:
                yield item
            if item.type == "call_expression":
                yield from (
                    n
                    for n in _nodes(item)
                    if n.type in {"arrow_function", "function_expression"}
                )


def _property_read(node):
    """A method target or a store is not a snapshot of the property."""
    while node.parent.type in {
        "parenthesized_expression",
        "non_null_expression",
        "as_expression",
        "type_assertion",
        "object_pattern",
        "array_pattern",
        "pair_pattern",
        "rest_pattern",
    }:
        node = node.parent
    use = node.parent
    if use.type in {
        "assignment_expression",
        "augmented_assignment_expression",
        "for_in_statement",
    }:
        return use.child_by_field_name("left") != node
    return not (
        use.child_by_field_name("function") == node
        or use.type == "update_expression"
        or use.type == "unary_expression"
        and use.children[0].type == "delete"
    )


def _saved(root, callbacks, member, definitions):
    """Locate a callback value saved in a local or collection and read it there."""
    saved = {}
    for cb in sorted(callbacks, key=lambda fn: fn.start_byte):
        params = cb.child_by_field_name("parameters") or cb.child_by_field_name(
            "parameter"
        )
        names = {
            n.text
            for n in _nodes(params)
            if n.type in {"identifier", "shorthand_property_identifier_pattern"}
        }
        for n in _nodes(cb.child_by_field_name("body")):
            if n.type == "member_expression":
                if (
                    n.child_by_field_name("property").text != member
                    or n.child_by_field_name("object").text not in names
                ):
                    continue
            elif n.type != "identifier" or n.text != member or member not in names:
                continue
            parent = n.parent
            if (
                parent.type == "assignment_expression"
                and parent.child_by_field_name("right") == n
            ):
                saved[parent.child_by_field_name("left").text, False] = parent
            if parent.type == "arguments" and parent.parent.type == "call_expression":
                fn = parent.parent.child_by_field_name("function")
                if fn.type != "member_expression":
                    continue
                # Only known insertions into an array preserve the argument
                # for an indexed read. A lookup can take the same argument.
                if fn.child_by_field_name("property").text not in {b"push", b"unshift"}:
                    continue
                owner = fn.child_by_field_name("object")
                origin = _origin(owner, definitions)
                if origin.type == "array" or (
                    origin.type == "new_expression"
                    and origin.child_by_field_name("constructor").text == b"Array"
                ):
                    saved.setdefault((owner.text, True), parent.parent)
    for node in _nodes(root):
        if node.type != "member_expression" or not _property_read(node):
            continue
        receiver = _unwrap(node.child_by_field_name("object"))
        indexed = receiver.type == "subscript_expression"
        name = receiver.child_by_field_name("object") if indexed else receiver
        write = saved.get((name.text, indexed))
        if not write or name.type != "identifier" or write.end_byte >= node.start_byte:
            continue

        # Both sites must see the same local declarations and stores, apart
        # from the callback assignment used to capture the object itself.
        if any(
            (pos < write.start_byte < end) != (pos < node.start_byte < end)
            for pos, end, _ in definitions[name.text]
            if pos != write.end_byte
        ):
            continue
        yield {
            "indexed": indexed,
            "observer": node.child_by_field_name("property").text.decode(),
            "capture": [write.start_byte, write.end_byte],
            "read": [node.start_byte, node.end_byte],
        }


def _completion(fn, callbacks, definitions):
    """Look for a callable read back from a store or a member of a shared deferred object."""
    indirect = fn.type == "call_expression"
    if indirect:
        fn = _unwrap(fn.child_by_field_name("function"))
    if fn.type != "member_expression":
        return False
    owner = _origin(fn.child_by_field_name("object"), definitions)
    for callback in callbacks:
        for node in _nodes(callback.child_by_field_name("body")):
            if node.type != "member_expression":
                continue
            obj = _origin(node.child_by_field_name("object"), definitions)
            if (
                obj != owner
                or node.child_by_field_name("property").text
                == fn.child_by_field_name("property").text
            ):
                continue
            invoked = node.parent.child_by_field_name("function") == node
            if invoked == indirect:
                return True
    return False


def _trigger(ctor, action, definitions, entry):
    """A later call on this owner, or on an input to its event registration."""
    if (
        action.type != "call_expression"
        or action.start_byte < ctor.end_byte
        or _block(ctor) is None
        or _block(action) != _block(ctor)
    ):
        return False
    fn = _unwrap(action.child_by_field_name("function"))
    if entry != "constructor":
        return (
            fn.type == "member_expression"
            and fn.child_by_field_name("property").text.decode() == entry
            and _origin(fn.child_by_field_name("object"), definitions) == ctor
        )

    # A constructor can register an event handler but cannot run again.
    # The client can drive an injected object directly or pass it to a
    # helper. The model must still establish what event the call produces.
    if fn.type == "member_expression":
        inputs = [fn.child_by_field_name("object")]
    elif fn.type == "identifier":
        inputs = action.child_by_field_name("arguments").named_children
    else:
        return False
    args = ctor.child_by_field_name("arguments")
    if not args:
        return False
    names = {n.text for n in inputs if n.type == "identifier"}
    for arg in args.named_children:
        for value in arg.named_children if arg.type == "object" else [arg]:
            if value.type == "pair":
                value = value.child_by_field_name("value")
            if value.type not in {"identifier", "shorthand_property_identifier"}:
                continue
            if value.text in names and not any(
                ctor.end_byte < pos < action.start_byte < end
                for pos, end, _ in definitions[value.text]
            ):
                return True
    return False


def _clients(index, owner, member, entry):
    """Bind the actual owner origin before searching for a read or completion."""
    for label, i in index.ids.items():
        part = index.uses[label]
        if part["kind"] not in HOSTS and part["kind"] != "usage_example":
            continue
        for at in index.by_label[label]:
            root = index.roots[label]
            site = index.calls[at]
            node = root.named_descendant_for_byte_range(*site["range"])
            constructor = node.child_by_field_name(
                "constructor"
            ) or node.child_by_field_name("function")
            if not constructor or constructor.text.decode() != owner:
                continue
            definitions = index.definitions[label]
            callbacks = set(_callbacks(root, definitions, node))
            reads = list(_saved(root, callbacks, member.encode(), definitions))
            completion = []
            triggers = []
            # A shorter observed prefix needs fewer actions to reproduce.
            first_read = min((r["read"][0] for r in reads), default=0)
            intervening = 0
            for loc in index.by_label[label]:
                start, end = index.calls[loc]["range"]
                if start < node.end_byte:
                    continue
                if end <= first_read:
                    intervening += 1
                action = root.named_descendant_for_byte_range(start, end)
                if index.calls[loc]["scope"] == site["scope"] and _trigger(
                    node, action, definitions, entry
                ):
                    triggers.append(loc[1] + 1)
                fn = action.child_by_field_name("function")
                if fn and _completion(_unwrap(fn), callbacks, definitions):
                    completion.append("B" + str(loc[1] + 1))
            yield {
                "label": label,
                "i": i,
                "at": at,
                "api": site["api"],
                "host": label.startswith("U") and part["kind"] in HOSTS and bool(reads),
                "indexed": any(r["indexed"] for r in reads),
                "intervening": intervening,
                "reads": reads,
                "completion": completion,
                "triggers": triggers,
                "observed": label in index.observed,
                "length": len(part["text"]),
            }


def reentry_case(index, issue, paths):
    """Choose one validation host and a different client of the same constructor."""
    for path in paths:
        if not path["capture"] or path["event"] not in {"fulfilled", "rejected"}:
            continue
        member = path["capture"]["property"]
        entry = path["source_steps"][0]["method"]
        candidates = list(_clients(index, path["owner"], member, entry))
        pairs = [
            (a, b)
            for a in candidates
            if a["host"]
            for b in candidates
            if a["label"] != b["label"]
            and a["api"] == b["api"]
            and b["completion"]
            and (a["triggers"] or b["triggers"])
            and index.raw[a["label"]] != index.raw[b["label"]]
        ]
        if not pairs:
            continue
        a, b = max(
            pairs,
            key=lambda ab: (
                ab[0]["indexed"],
                -ab[0]["intervening"],
                ab[0]["observed"],
                -ab[0]["length"],
                ab[1]["observed"],
                -ab[1]["length"],
            ),
        )
        identity = {
            "a": a["i"],
            "b": b["i"],
            "host": a["label"],
            "donor": b["label"],
            "keep": "",
        }
        (context,) = preserve_activation([identity], index.programs, index)
        calls, snippets = {}, {}
        blocks = ["PUBLIC REQUEST\n" + issue]
        lines = []
        for side, client in (("A", a), ("B", b)):
            label = client["label"]
            p = index.uses[label]
            blocks.append(f"{side} [{label}] {p['path']} {p['name']}\n{p['text']}")
            for at in index.by_label[label]:
                key = side + str(at[1] + 1)
                calls[key] = site = index.anchor(at)
                snippets[key] = index.call(at)
                lines.append(
                    f"{key} {position(index.raw[label], site['span'][0])} {site['api']}"
                )
        blocks.append("SOURCE CALLS\n" + "\n".join(lines))
        return {
            "a": a["i"],
            "b": b["i"],
            "text": "\n\n".join(blocks),
            "calls": calls,
            "snippets": snippets,
            "context": context["keep"],
            "offer": None,
            "owner": path["owner"],
            "member": member,
            "entry": entry,
            "again": [
                side + str(i)
                for side, client in (("A", a), ("B", b))
                for i in client["triggers"]
            ],
            "reads": a["reads"],
            "completion": b["completion"],
            "target": "A" + str(a["at"][1] + 1),
        }


_BIND = """A source path leaves a public contract question open. Decide only whether the attached clients can bind its public entry, completion and observation. Keep the object, event, guard conditions, checkpoint and two schedules fixed. Require an ordinary public action that reaches a second callback on the same owner and a visible property of the first captured object. Bind B's action that actually settles the first result, or B's triggering action if it is the missing public operation. A timer or an unrelated promise is insufficient. The same action must trigger both second entries. Instantiate the public flow with a controlled promise so that the first result is pending in the control and its owner has applied it before re-entry in the variant. Reject unsupported mappings.
Return only {"path":"F1","target":"A call ID constructing the owner","source":"B call ID supplying the completion or triggering action","again":"A or B call ID for the public action causing re-entry","observer":"a single property name of the saved object shown in the clients"} or {"abstain":"reason"}. No edits, expectations or code."""


_ROLES = """Decide whether a public client can exercise the supplied source path.
The constructor (target), candidate actions settling a controlled first callback result (source), and properties actually read on its saved object (observer) are listed in CLIENT ROLES. Use only those IDs or names for these roles. Check that the selected source actually produces the path's event. A recorded action is evidence of how to invoke it, not proof of reachability.
Choose again from CLIENT ROLES. Verify that this public action actually triggers the second callback on the same owner. A shared input alone cannot establish that connection. Use exactly that action in both orders. In one order the first result is pending. In the other the owner has applied its completion before re-entry. At the second callback inspect the saved first object. A timer alone cannot establish entry or completion. The source order can describe a later invocation. The first invocation must capture and install the same object before completion, in either order.
Return only {"path":"a listed path ID","target":"constructor ID","source":"completion ID","again":"public action ID","observer":"saved property"} or {"abstain":"reason"} if the clients do not support this comparison. Do not supply code, other edits or expected outcomes."""


def reentry_request(case, paths):
    """Only unresolved callback contracts with public capture evidence need a binding."""
    if not case or case["offer"]:
        return None
    offered = {}
    for path in paths:
        if path["event"] not in {"fulfilled", "rejected"} or not path["capture"]:
            continue
        owner, member = path["owner"], path["capture"]["property"]
        if "owner" in case and (owner, member, path["source_steps"][0]["method"]) != (
            case["owner"],
            case["member"],
            case["entry"],
        ):
            continue
        if owner not in case["text"] or member not in case["text"]:
            continue
        offered[f"F{len(offered) + 1}"] = path
    if offered:
        text = case["text"]
        if "completion" in case:
            roles = {
                "target": case["target"],
                "source": case["completion"],
                "again": case["again"],
                "observer": sorted({r["observer"] for r in case["reads"]}),
            }
            text += "\n\nCLIENT ROLES\n" + json.dumps(roles, ensure_ascii=False)
        return {
            "system": _ROLES if "completion" in case else _BIND,
            "text": text
            + "\n\nLOCKED SOURCE PATHS\n"
            + json.dumps(offered, ensure_ascii=False),
            "paths": offered,
        }


def resolve_reentry(case, request, answer):
    """Resolve IDs against server-side facts. No generated schedule or read text is accepted."""
    if isinstance(answer, dict) and set(answer) == {"abstain"}:
        return resolve_pair(case, answer)
    keys = {"path", "target", "source", "again", "observer"}
    if (
        not isinstance(answer, dict)
        or set(answer) != keys
        or not all(isinstance(v, str) for v in answer.values())
    ):
        return {"invalid": "missing binding or modified locked field"}
    path = request["paths"].get(answer["path"])
    if path is None:
        return {"invalid": "unavailable path"}
    target, source, again = (answer[k] for k in ("target", "source", "again"))
    for key, side in ((target, "A"), (source, "B"), (again, ("A", "B"))):
        if not key.startswith(side) or key not in case["calls"]:
            return {"invalid": "unbound public call"}
    if again == target or ("target" in case and target != case["target"]):
        return {"invalid": "wrong owner or repeated occurrence"}
    # The automatic pair was selected because B contains candidate completion
    # sites. A frozen pair may supply only a trigger, which is a weaker claim.
    if "completion" in case:
        if source not in case["completion"]:
            return {"invalid": "unbound completion occurrence"}
        if again == source:
            return {"invalid": "completion cannot also trigger re-entry"}
        if again not in case["again"]:
            return {"invalid": "unbound re-entry action"}
    observer = answer["observer"]
    if "reads" in case:
        reads = case["reads"]
    else:
        # Frozen pair_material contains the complete host after its source header.
        host, donor = case["text"].split("\n\nA [", 1)[1].split("\n\nB [", 1)
        host = host.split("\n", 1)[1]
        root = _parser(".ts").parse(host.encode()).root_node
        ctor = root.named_descendant_for_byte_range(*case["calls"][target]["span"])
        constructor = ctor.child_by_field_name(
            "constructor"
        ) or ctor.child_by_field_name("function")
        if not constructor or constructor.text.decode() != path["owner"]:
            return {"invalid": "wrong owner"}
        definitions, _ = _bindings(root)
        callbacks = set(_callbacks(root, definitions, ctor))
        reads = list(
            _saved(root, callbacks, path["capture"]["property"].encode(), definitions)
        )
        owners = [ctor]
        if again.startswith("B"):
            donor = donor.split("\n", 1)[1].split("\n\nSOURCE CALLS", 1)[0]
            root = _parser(".ts").parse(donor.encode()).root_node
            definitions, _ = _bindings(root)
            owners = []
            for key, call in case["calls"].items():
                if key.startswith("B") and call["api"] == case["calls"][target]["api"]:
                    owners.append(root.named_descendant_for_byte_range(*call["span"]))
        action = root.named_descendant_for_byte_range(*case["calls"][again]["span"])
        entry = path["source_steps"][0]["method"]
        if not any(_trigger(owner, action, definitions, entry) for owner in owners):
            return {"invalid": "unbound re-entry action"}
    if not any(r["observer"] == observer for r in reads):
        return {"invalid": "unbound public property"}

    def cite(key):
        site = case["calls"][key]
        if "snippets" in case:
            return case["snippets"][key]
        return f"{site['api']} in {site['use']} at bytes {site['span']}"

    member = path["capture"]["property"]
    operation = "fulfill" if path["event"] == "fulfilled" else "reject"
    setup = f"Use a fresh {path['owner']} per row as in A. Activate it and retain the first callback's {member} separately. Use a controlled first promise and the same concrete inputs in both rows."
    repeat = f"On that same owner trigger {cite(again)}. Confirm actual re-entry by recording the second callback, its arguments and call count."
    control = "Keep the first result pending. " + repeat
    action = "" if again == source else f" using B's {cite(source)}"
    fields = ", ".join(row["property"] for row in path["checkpoints"])
    markers = f" (possible public fields: {fields})" if fields else ""
    variant = (
        f"Snapshot the owner's public state before settling the first result. Then {operation} it{action}. "
        f"Gate the next input on a visible transition caused by this result{markers}. "
        "Wait in a bounded loop that yields to the event loop so delayed work can run. "
        "Recheck the state each time. A promise resolving, one microtask or a fixed delay is insufficient. "
        "Record the before and after states. On timeout stop this row as unconfirmed without sending the next input. "
        "Only after the owner has applied the result proceed. " + repeat
    )
    read = f"Inside the second callback read the saved first {member}.{observer} before returning or cleanup. Report the callback count and first completion evidence. Without a second callback report an unconfirmed path. No timer-only evidence."
    result = resolve_pair(
        case,
        {
            "target": target,
            "source": source,
            "keep": setup,
            "control": control,
            "variant": variant,
            "read": read,
        },
    )
    at, trigger = (case["calls"][k] for k in (target, again))
    delta = Edit(control, variant, read, at["span"])
    decision = {
        "subject": (at["use"], at["call"]),
        "setup": at["api"],
        "operation": trigger["api"],
        "consumer": trigger["api"],
        "consumed_at": (trigger["use"], trigger["call"]),
        "input": path["event"],
        "through": [at["api"], trigger["api"]],
        "exit": "observation",
        "observer": observer,
    }
    result.update(a=case["a"], b=case["b"])
    result["path"].update(
        origin="bound_reentry",
        kind="order",
        conditions=(("settlement", path["event"]),),
        dependencies=[],
        requirements={},
        context_flows=[],
        field=path,
        slot="field_lifetime",
        window=[at, trigger],
        decision=decision,
        edit=asdict(delta),
        support=[],
        links=[],
        source_proof=None,
    )
    return result


def bind_reentry(case, paths, answer):
    if not isinstance(answer, dict) or "abstain" in answer:
        return resolve_pair(case, answer)
    key = answer.get("path")
    if not isinstance(key, str) or key not in paths:
        return {"invalid": "unavailable path"}
    for field in ("setup", "hold", "complete", "again", "measure"):
        if not isinstance(answer.get(field), str) or not answer[field].strip():
            return {"invalid": "missing " + field}
    if answer["hold"].strip() == answer["complete"].strip():
        return {"invalid": "identical event bindings"}
    repeat = "Re-enter on the original owner. " + answer["again"]
    result = resolve_pair(
        case,
        {
            "target": answer.get("target"),
            "source": answer.get("source"),
            "keep": "Fresh owner per row. " + answer["setup"],
            "control": "Before the event takes effect, "
            + answer["hold"]
            + "\n"
            + repeat,
            "variant": "Let the event take effect first. "
            + answer["complete"]
            + "\n"
            + repeat,
            "read": "In both rows observe the first handle at re-entry, before cleanup. "
            + answer["measure"],
        },
    )
    if "invalid" not in result:
        result["path"]["field"] = paths[key]
    return result
