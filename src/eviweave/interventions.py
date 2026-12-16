"""Intervene on inputs at the point where an earlier value is consumed.

Two closed inputs may always agree on their field sets, or may be disjoint.
Move one witnessed binding across that boundary. Retain the experiment only
when there is an observation of the affected subject.
"""

from collections import defaultdict
from decimal import Decimal

from .behavior_paths import Contrast, Edit, direct_paths, position
from .directed_index import _grammar
from .event_flow import _origin
from .observation_gaps import HOSTS
from .port_edits import _LITERAL, _objects
from .program_ranking import _terms
from .program_source_facts import SourceFacts


def _members(index, at, facts):
    label = at[0]
    raw = index.raw[label]
    for (api, slot), fields, span in _objects(raw, index.calls[at]):
        members = {}
        for field, bounds in fields.items():
            pair = index.roots[label].named_descendant_for_byte_range(*bounds)
            value = pair.child_by_field_name("value")
            if not value or not _LITERAL.fullmatch(value.text) or b"${" in value.text:
                break
            scalar = facts._scalar(value)
            if scalar is None or scalar[0] == "opaque_string":
                break
            kind, decoded = scalar
            if kind == "number":
                decoded = Decimal(decoded)
            members[field] = kind, decoded, pair.text
        else:
            yield slot, span, members


def _scalar_read(index, at):
    """A direct equality on a scalar does not witness a record projection."""
    label = at[0]
    locate = index.roots[label].named_descendant_for_byte_range
    check = locate(*index.events[at]["read"])
    if (
        check.type != "call_expression"
        or check.child_by_field_name("function").text != b"expect"
    ):
        return False
    args = check.child_by_field_name("arguments").named_children
    if len(args) != 1 or _origin(args[0], index.definitions[label]) != locate(
        *index.calls[at]["range"]
    ):
        return False
    matcher = check.parent
    if (
        matcher.type != "member_expression"
        or matcher.child_by_field_name("property").text
        not in {b"toBe", b"toEqual", b"toStrictEqual"}
        or matcher.parent.type != "call_expression"
        or matcher.parent.child_by_field_name("function") != matcher
    ):
        return False
    expected = matcher.parent.child_by_field_name("arguments").named_children
    return len(expected) == 1 and expected[0].type in {
        "true",
        "false",
        "number",
        "string",
        "null",
    }


def _downstream(index, prior, at):
    """Keep an enclosing action and the first observations of its subjects.

    If the result is passed to an effectful call, inspecting just the
    intermediate object cannot establish what the caller actually stored.
    """
    label = at[0]
    read = index.events[at]["read"]
    action = index.location.get((label, tuple(read)))
    if action is None or action == at:
        # There is no downstream store. Require a direct result observation.
        if not direct_paths(index, at):
            return (), None
        return (), f"the complete return of {index.call(at)}"
    step = index.events[action]
    if at[1] not in step["direct"].values():
        return (), None
    # A read of the result of an arbitrary enclosing operation need not
    # expose this input. Look for the original binding on the same subject.
    subjects = set(step["direct"].values()) - {at[1], prior[1]}
    if step["read"]:
        subjects.add(action[1])
    if not subjects:
        return (), None
    # Stop before an unobserved action could settle the state.
    stop = index.calls[action]["range"][1]
    observations = []
    for other in sorted(
        index.by_label[label], key=lambda p: index.calls[p]["range"][1]
    ):
        call = index.calls[other]
        if call["range"][0] < stop or call["scope"] != index.calls[action]["scope"]:
            continue
        event = index.events[other]
        if not event["read"]:
            break
        sources = set(event["direct"].values())
        if prior[1] in sources and subjects.intersection(sources):
            # A handle subsequently used as a receiver does not expose
            # its elements. Reading the handle itself would end the
            # experiment before the consumer ever sees the changed field.
            consumer = index.location.get((label, tuple(event["read"])))
            if consumer and index.events[consumer]["receiver"] == other[1]:
                continue
            if not _scalar_read(index, other):
                observations.append(other)
    if not observations:
        return (), None
    return (action, *observations), "the complete results of " + ", then ".join(
        index.call(p) for p in observations
    )


def _separate(index, prior, at, first, last, peer, field, member):
    """An earlier input and its consumer always supply the same set of keys.
    Keep a witnessed extra field upstream while varying only its later presence.
    """
    label = at[0]
    following, read = _downstream(index, prior, at)
    if not read:
        return
    name = member.decode()
    old = index.text(label, first)
    baseline = index.text(label, last)
    earlier = "{" + name + ", " + old[1:]
    explicit = "{" + name + ", " + baseline[1:]
    here = position(index.raw[label], last[0])
    there = position(index.raw[label], first[0])
    yield Contrast(
        at,
        peer,
        "field " + field,
        f"Use {label}'s setup. In both rows extend {old} at {there} to {earlier}, borrowing {name} from {peer[0]}'s {index.call(peer)}. Keep the same producer result within each row and preserve its original consumers and action order.",
        f"At {here} supply {explicit} in {index.call(at)}.",
        f"At that same site supply {baseline}. Omit only {field} from the later input. Keep it in the earlier input.",
        f"Run the original sequence once per row. Immediately snapshot {read} in source order, including whether {field} is present, its value and any errors, before any subsequent action.",
        window=(prior, *following),
        kind="joint",
        delta=Edit(explicit, baseline, f"{read} including {field}", last),
    )


def overlaps(index):
    records = {}
    local = {}
    evidence = defaultdict(list)
    forms = defaultdict(list)
    for at, site in index.calls.items():
        raw = index.raw[at[0]]
        if not any(
            v["slot"].startswith("arg")
            and raw[v["range"][0] : v["range"][0] + 1] == b"{"
            for v in site["inputs"]
        ):
            continue
        if at[0] not in local:
            local[at[0]] = SourceFacts(raw, index.uses[at[0]]["path"])
        records[at] = list(_members(index, at, local[at[0]]))
        language = _grammar(index.uses[at[0]]["path"])
        for slot, _, fields in records[at]:
            if len(fields) > 1:
                forms[language, site["api"], slot].append((at, fields))
            for field, (kind, value, member) in fields.items():
                evidence[language, site["api"], slot, field, kind].append(
                    (at, value, member)
                )

    seen = set()
    partial = set()
    identical = []
    pending = []
    for at in index.reverse.paths:
        if at not in records:
            continue
        inputs = records[at]
        label = at[0]
        event = index.events[at]
        for role, source in event["direct"].items():
            prior = label, source
            if prior not in records or (
                role != "callable"
                and index.calls[at]["scope"] != index.calls[prior]["scope"]
            ):
                continue
            api, consumer = index.calls[prior]["api"], index.calls[at]["api"]
            if not index.request.intersection(_terms(api + " " + consumer)):
                continue
            language = _grammar(index.uses[label]["path"])
            for port, first, before in records[prior]:
                for slot, span, after in inputs:
                    if not before or not after or not event["read"]:
                        continue
                    # An existing overlap on this same route already tests coexistence.
                    route = (
                        language,
                        api,
                        port,
                        consumer if role != "callable" else role,
                        role,
                        tuple(
                            (s, v)
                            for s, v in index.operands(prior).items()
                            if s.startswith("arg") and s != port
                        ),
                        tuple(
                            (s, v)
                            for s, v in index.operands(at).items()
                            if s.startswith("arg") and s not in {slot, role}
                        ),
                        slot,
                    )
                    if (
                        after.keys() < before.keys()
                        and _downstream(index, prior, at)[1]
                    ):
                        partial.update(
                            (route, frozenset(after), k)
                            for k in before.keys() - after.keys()
                        )
                    if (
                        before.keys() == after.keys()
                        and label.startswith("U")
                        and index.uses[label]["kind"] in HOSTS
                    ):
                        identical.append((route, prior, at, first, span, before))
                    if role == "callable":
                        continue
                    for field in before.keys() & after.keys():
                        if (
                            before[field][0] == after[field][0]
                            and before[field][1] != after[field][1]
                        ):
                            seen.add(
                                (
                                    route,
                                    field,
                                    frozenset(before),
                                    frozenset(after) - {field},
                                )
                            )
                    if (
                        not label.startswith("U")
                        or index.uses[label]["kind"] not in HOSTS
                        or not before.keys().isdisjoint(after)
                    ):
                        continue
                    for field, (kind, value, _) in before.items():
                        offers = evidence[language, api, port, field, kind]
                        donor = next(
                            (
                                (p, m)
                                for p, v, m in offers
                                if p[0] != label and v != value
                            ),
                            None,
                        )
                        if donor:
                            key = route, field, frozenset(before), frozenset(after)
                            pending.append((key, prior, at, span, donor))
    for route, prior, at, first, last, before in identical:
        for peer, fields in forms[route[:3]]:
            if peer[0] == at[0]:
                continue
            # A peer must also witness a compatible companion field. A
            # renamed companion needs an equal, typed default as evidence.
            fresh = [
                k
                for k in fields
                if k not in before
                and (route, frozenset(before), k) not in partial
                and any(
                    other != k
                    and value[0] == source[0]
                    and (name == other or value[1] == source[1])
                    for other, source in fields.items()
                    for name, value in before.items()
                )
            ]
            if not fresh:
                continue
            field = fresh[0]
            yield from _separate(
                index, prior, at, first, last, peer, field, fields[field][2]
            )
            break
    for key, prior, at, span, (donor, member) in pending:
        if key in seen:
            continue
        route, field, _, _ = key
        host = at[0]
        baseline = index.text(host, span)
        changed = "{" + member.decode() + ", " + baseline[1:]
        where = position(index.raw[host], span[0])
        yield Contrast(
            at,
            donor,
            route[-1] + "." + field,
            f"Use {host}'s setup. Run {index.call(prior)} once per row and retain that exact result and all intervening actions up to {index.call(at)}. Preserve all other inputs.",
            f"At {where} in {host} use {baseline} in {route[3]}.",
            f"At the same site use {changed}. Carry {member.decode()} from {donor[0]}'s {index.call(donor)} into the later input so both operations supply {field} with different values.",
            f"Capture the original result before the later call, then the complete returned data including {field}, missing fields and errors immediately after {route[3]} in each row. Preserve both snapshots.",
            kind="joint",
            window=(prior,),
            delta=Edit(baseline, changed, f"{route[3]} result including {field}", span),
        )


def subject(index, at):
    """Identify the live receiver and its construction form without executing it."""
    receiver = index.events[at]["receiver"]
    if receiver is None:
        return None
    return at[0], receiver


def form(index, at):
    """Distinguish input modes (e.g. alternative named inputs), not literal spelling."""
    if at is None:
        return ()
    site = index.calls[at]
    root = index.roots[at[0]]
    shape = []
    for entry in site["inputs"]:
        if not entry["slot"].startswith("arg"):
            continue
        arg = root.named_descendant_for_byte_range(*entry["range"])
        if arg.type == "keyword_argument":
            shape.append(("keyword", arg.child_by_field_name("name").text.decode()))
        elif arg.type in {"object", "dictionary"}:
            keys = tuple(
                sorted(
                    key.text.decode()
                    for n in arg.named_children
                    if (key := n.child_by_field_name("key"))
                )
            )
            shape.append((arg.type, keys))
        else:
            shape.append((arg.type,))
    return site["api"], tuple(shape)


def interval(index, edit):
    """The retained events in the host, distinct from the comparison row."""
    return tuple(p for p in edit.window if p[0] == edit.at[0])


def decision(index, edit):
    """Independent coordinates for the ranking budget and model evidence."""
    at = edit.at
    if at[1] is None:
        return None
    receiver = subject(index, at)
    # A configuration write can be a free function. The witnessed interval
    # identifies the object created before that write and used afterwards.
    if edit.proof and edit.window and subject(index, edit.window[-1]) == edit.window[0]:
        receiver = edit.window[0]
    return {
        "subject": receiver,
        "setup": form(index, receiver),
        "operation": index.calls[at]["api"],
        "consumer": index.calls[edit.consumer or at]["api"],
        "consumed_at": edit.consumer or at,
        "input": edit.slot,
        "through": [index.calls[p]["api"] for p in interval(index, edit)],
        "exit": "normal_or_exception_before_cleanup"
        if edit.kind == "exit"
        else "observation",
        "observer": edit.delta.observer,
    }
