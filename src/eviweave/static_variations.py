"""Distinguish grounded path transfers from static context differences."""

from itertools import zip_longest

from .validation_use import context_differences


def _literal(encoded):
    """Render constant arguments recovered by sibling_default_calls."""
    kind, value = encoded
    if kind == "object":
        return "{" + ", ".join(f"{k}: {_literal(v)}" for k, v in value) + "}"
    if kind == "array":
        return "[" + ", ".join(_literal(v) for _, v in value) + "]"
    return value


def _exit(operation, activation, settings, guard, reads):
    fixed = ", ".join(f"{'.'.join(path)}={value}" for path, value in settings)
    return (
        f"Keep normal setup ({fixed}). Apply {activation} to {operation}. "
        f"Transfer {', '.join(reads)} to the same receiver after {guard}, before cleanup."
    )


def _observations(matches):
    for match in matches:
        origin, rel = match["origin"], match["relation"]
        if origin == "default_contrast":
            method = rel["method"]
            policy = ", ".join(map(_literal, rel["policy"]))
            observe = f".{rel['observer']}({', '.join(map(_literal, rel['input']))})"
            yield (
                f"Compare {method}({policy}){observe} with {method}(){observe}. "
                f"Omit the entire argument as in {rel['sibling']}(). Keep the same receiver."
            )
        elif origin == "receiver_return":
            plan = rel["plan"]
            normal = plan["normal_use"]
            yield _exit(
                normal["target"][-1],
                normal["activation"],
                plan["preserved_settings"],
                plan["exceptional_use"]["guard"],
                plan["missing_post_reads"],
            )
        elif origin == "operand" and rel["kind"] == "callback_contrast":
            edit = rel["evidence"]
            yield f"{edit['operation']} with and without callback step {edit['added_call']}."
        elif origin == "state" and rel["kind"] == "retained_completed":
            a, b = rel["left"], rel["right"]
            yield f"Retained {a['store']} read as {a['read']}. After await: {b['read']}, then {b['next']}."
        elif origin == "callable_reader":
            yield f"{rel['port'][1]} response reads: {rel['source_read']}() vs {rel['donor_read']}()."
        elif origin == "document_recursion":
            for witness in rel["witnesses"]:
                pair = witness["binding"]
                a, b = pair["host"], pair["donor"]
                yield (
                    f"{a['method']} {a['ref']} at {_path(a['site'])} vs {b['ref']} at {_path(b['site'])}. "
                    f"{b['scalar']['type']} at {_path(b['scalar_path'])}."
                )
        elif origin == "test_double":
            yield (
                f"{rel['consumer']} uses {rel['slot']}.{rel['operation']}. "
                f"Check mock field {rel['field']} against {rel['class']}."
            )
        elif origin == "observation_scope" and rel["host"]["scope"] == "sibling_fields":
            donor = rel["donor"]
            yield f"Reads: {rel['host']['field']} vs {donor['hop']}.{donor['field']}."
        for link in rel.get("source_relations", ()):
            atom = link["atom"]
            if atom[0] == "state_guard_observation":
                _, state, _, event, callbacks = atom
                yield f"{', '.join(callbacks)}: {_path(state)} guards {event}."


def _path(parts):
    return ".".join(map(str, parts))


def _slots(roles):
    """Compress only contiguous positional arguments, retaining gaps and result use."""
    args = sorted(int(r[3:]) for r in roles if r.startswith("arg"))
    if len(args) > 2 and args[-1] - args[0] + 1 == len(args):
        inputs = [f"arg{args[0]}..arg{args[-1]}"]
    else:
        inputs = [f"arg{i}" for i in args]
    inputs.extend(r for r in roles if not r.startswith("arg") and r != "result")
    if "result" in roles:
        inputs.append("result use")
    return ", ".join(inputs)


def variations(connections, supports, matches):
    """Context pairs are symmetric. A local recipe may involve several intermediates."""
    facts = list(_observations(matches))
    bindings, names, embedded = [], [], {}
    for edge in connections:
        kind = edge["relation"]
        if kind == "same_receiver_operation_different_exits":
            uses = edge["existing_uses"]
            facts.append(
                _exit(
                    edge["target"][-1],
                    uses["normal"]["activation"],
                    edge["same_constructor_settings"],
                    uses["exceptional"]["historic_guard"],
                    edge["reads_missing_after_exceptional_exit"],
                )
            )
        elif kind == "local_input_or_receiver_binding":
            for use in edge["uses"]:
                if use["slot"] == "input_program":
                    embedded[use["target"]] = None
                else:
                    bindings.append(
                        f"{use['target']}.{use['slot']} may depend on {use['provider']}."
                    )
        elif kind == "imported_call_to_source_declaration":
            bindings.append(
                f"{edge['target']}.{edge['slot']} in A: see {edge['api']} in B."
            )
        elif kind == "receiver_calls_to_source_declarations":
            calls = ", ".join(c["name"] for c in edge["calls"])
            bindings.append(f"{edge['instance']} ({edge['class']}) calls {calls}.")
        elif kind == "same_operation_name_in_static_profiles":
            names.extend(c["name"] for c in edge["calls"])

    contrasts = context_differences(supports)
    for match in matches:
        contrasts.extend(match["relation"].get("context_differences", ()))
    changes, anchors = [], {}
    for diff in contrasts:
        op, target, ports = diff["operation"], diff["target"], diff["ports"]
        roles = _slots(diff["varies"])
        if ports == ["input_program"]:
            embedded[target] = None
        elif not ports and target != op:
            anchors.setdefault((op, roles), {})[target] = None
        else:
            near = f" near {target}({','.join(ports)})" if ports else ""
            changes.append(f"{op}{near} differs in {roles}.")
    for (op, roles), targets in anchors.items():
        facts.append(f"{op} differs in {roles}. Linked to {', '.join(targets)}.")
    if embedded:
        labels = ", ".join(t.removeprefix("embedded:") for t in embedded)
        facts.append(f"Compare embedded inputs ({labels}) with the same driver.")
    for change, binding in zip_longest(dict.fromkeys(changes), dict.fromkeys(bindings)):
        facts.extend(item for item in (change, binding) if item)
    if not facts and names:
        facts.append(f"Shared name {names[0]}. Verify the operation.")
    return list(dict.fromkeys(facts))[:6]


def concrete_edits(host, matches):
    """Project precomputed input or wrapper edits separately from generic location hints."""
    import json

    from .callable_result_edits import callable_reader_probe

    for match in matches:
        rel = match["relation"]
        if match["origin"] == "document_recursion":
            for witness in rel["witnesses"]:
                schema = json.dumps(witness["composed_schema"], separators=(",", ":"))
                reader = witness["binding"]["host"]["method"]
                yield f"Use this proposed input in A: {schema}. Keep A's {reader} read."
        elif match["origin"] == "callable_reader":
            if callable_reader_probe(host, rel) is None:
                continue
            site = rel["host_site"]
            raw = host["text"].encode()
            before, after = [
                raw[slice(*site[k])].decode() for k in ("wrapper", "value")
            ]
            yield (
                f"In A compare returning {before} with returning just {after}. "
                f"Keep the request. Read {site['receiver']}.{rel['donor_read']}() "
                "or its decode error on each response."
            )
