"""Local paths from operation inputs to a recorded use of a result."""

from collections import defaultdict, deque
from dataclasses import dataclass

from .event_flow import _block


@dataclass(frozen=True)
class Consumption:
    """A path in one Uses fragment. Each slot belongs to the *next* call.

    direct passes the whole result, derived is a possible input dependency,
    and state marks a possible action on the subject of the indicated slot.
    A state edge never supplies an argument. read is a UTF-8 byte range.
    """

    calls: tuple
    slots: tuple
    kinds: tuple
    read: tuple
    # A borrowed projection is attached at the host boundary. Its source
    # coordinates remain those of the independently observed client.
    read_owner: str | None = None


def prior_uses(index, at, slot):
    """Ordered uses of this exact value before it reaches the given input."""
    result = []
    source = index.events[at]["direct"][slot]
    while slot in index.events[at]["versions"]:
        at = at[0], index.events[at]["versions"][slot]
        result.append(at)
        slot = next(k for k, v in index.events[at]["direct"].items() if v == source)
    return tuple(reversed(result))


def before_read(index, path):
    """A projection outside a call still sees an ordered version of its owner."""
    end = path.calls[-1]
    if path.read == tuple(index.calls[end]["range"]):
        return ()
    label = end[0]
    locate = index.roots[label].named_descendant_for_byte_range
    block = _block(locate(*path.read))
    if not block:
        return ()
    uses = {}
    for edge in index.events[end]["consumers"]:
        if edge["kind"] == "direct":
            at = (label, edge["call"])
            span = index.calls[at]["range"]
            if span[1] <= path.read[0] and _block(locate(*span)) == block:
                uses[at] = None
    return tuple(uses)


def route_window(index, path):
    """Restore consumption history without interpreting it as a value edge."""
    calls = set(path.calls)
    for at, slot, kind in zip(path.calls[1:], path.slots, path.kinds, strict=True):
        if kind == "direct":
            calls.update(prior_uses(index, at, slot))
    calls.update(before_read(index, path))
    return tuple(sorted(calls, key=lambda p: (index.calls[p]["range"][1], p)))


def _state_slots(index, at, action):
    """Recover the subject of an intervening action already in event_flow."""
    event = index.events[at]
    if event["receiver"] is not None:
        yield "receiver"
        return
    # For a free function the subject can be any of its direct arguments,
    # including a parent of the object on which the action was performed.
    subject = index.events[action]["receiver"]
    while subject is not None:
        for slot, source in event["direct"].items():
            if slot.startswith("arg") and subject == source:
                yield slot
        subject = index.events[at[0], subject]["receiver"]


def consumption_paths(index, *, labels=None):
    """Yield a representative chain for each way into a local observation.

    Traverse each reachable edge once per terminal. If two suffixes reconverge
    at a producer, extend just the shortest suffix upstream and keep the other
    path from that producer. This retains distinct input slots and state events
    without taking the product of successive forks.
    """
    events = (
        index.events
        if labels is None
        else {at: index.events[at] for label in labels for at in index.by_label[label]}
    )
    parents = defaultdict(list)
    for at, event in events.items():
        label, _ = at
        for edge in event["consumers"]:
            parents[label, edge["call"]].append((at, edge["slot"], edge["kind"]))
        for j in event["state"]:
            action = label, j
            for slot in _state_slots(index, at, action):
                parents[at].append((action, slot, "state"))

    # Collapse a read which is itself a known consumer into its input edge.
    # If nothing observes that consumer's result, the input is the last read.
    terminals = {}
    for at, event in events.items():
        if not event["reads"]:
            continue
        # A historical check witnesses that the value was used. Keep its
        # producing operation, never the predicate or its expected value.
        site = index.calls[at]
        checks = {
            tuple(r["range"])
            for r in site["possible_reads"]
            if r["kind"]
            in {"assert", "historical_condition", "observer_call", "macro_observer"}
        }
        for span in event["reads"]:
            read = tuple(span)
            consumer = index.location.get((at[0], read))
            if consumer and any(source == at for source, _, _ in parents[consumer]):
                if not events[consumer]["reads"]:
                    terminals[consumer, read] = None
                continue
            if read in checks:
                read = tuple(site["range"])
            terminals[at, read] = None

    # In a nested return, inner and outer calls can have the same read.
    for end, read in tuple(terminals):
        for source, _, _ in parents[end]:
            terminals.pop((source, read), None)

    for end, read in terminals:
        pending = deque([Consumption((end,), (), (), read)])
        seen = {end}
        while pending:
            path = pending.popleft()
            head = path.calls[0]
            if not parents[head]:
                yield path
            for source, slot, kind in parents[head]:
                longer = Consumption(
                    (source, *path.calls),
                    (slot, *path.slots),
                    (kind, *path.kinds),
                    read,
                )
                if source in seen:
                    yield longer
                else:
                    seen.add(source)
                    pending.append(longer)
