"""Enumerate interventions backwards from observed uses of the same result.

An occurrence can license an operand without having observed its result. Only a
complete, single history can cover a proposed joint condition. The table refers
to source observations. Executing a containing test does not certify any row.
"""

import re
from collections import defaultdict
from dataclasses import dataclass

from .consumption import prior_uses
from .observation_gaps import HOSTS


def projection_name(text):
    """Ignore grouping and dot spacing only for a simple member expression."""
    value = text.strip()
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    if re.fullmatch(r"[\w$]+(?:\s*\.\s*[\w$]+)*", value):
        return re.sub(r"\s+", "", value)
    return text.strip()


def returns(api, observer):
    return observer in {
        f"{name} {kind}"
        for name in (api, api.rsplit(".", 1)[-1])
        for kind in ("result", "return")
    }


def applied_input(index, edit):
    """Reconstruct the same call argument for whole-value and member edits."""
    if edit.kind not in {"input", "joint", "condition"} or edit.delta.after is None:
        return
    span = edit.delta.span
    if not span:
        return
    at = edit.at
    for arg in index.calls[at]["inputs"]:
        start, end = arg["range"]
        if arg["slot"].startswith("arg") and start <= span[0] < span[1] <= end:
            expr = (
                index.text(at[0], (start, span[0]))
                + edit.delta.after
                + index.text(at[0], (span[1], end))
            )
            return arg["slot"], expr


@dataclass(frozen=True)
class Observation:
    at: tuple
    fixed: tuple
    value: object
    fields: frozenset
    evidence: object


class JointConditions:
    """One input axis at a time. Compare the same continuation and fixed context."""

    def __init__(self, index):
        self.reverse = index.reverse
        self.seen = defaultdict(set)
        self.rows = defaultdict(list)

    def cover(self, at, fixed, value, fields=frozenset()):
        """A demonstrated joint outcome can close a cell without licensing a new edit."""
        if at in self.reverse.paths:
            self.seen[fixed, value].add(fields)

    def observe(self, at, fixed, value, evidence, fields=frozenset(), *, required=None):
        self.cover(at, fixed, value, fields)
        if at in self.reverse.hosts:
            self.rows[at].append(
                Observation(
                    at,
                    fixed,
                    value,
                    required if required is not None else fields,
                    evidence,
                )
            )

    def covers(self, fixed, value, requested):
        return any(requested <= fields for fields in self.seen.get((fixed, value), ()))

    def gaps(self, alternatives, *, first=False):
        """Donors may license different values or shapes, never a new host."""
        for row in self.reverse.observations(self.rows):
            for at, value, source in alternatives(row):
                if at[0] == row.at[0] or value == row.value:
                    continue
                if not self.covers(row.fixed, value, row.fields):
                    yield row.evidence, source
                    if first:
                        break


class ReverseIndex:
    """Join the terminal read to each upstream action, keeping forks separate."""

    def __init__(self, index):
        self.index = index
        self.paths = defaultdict(list)
        self.hosts = {}
        self.order = {}
        self.implicit = {}
        self._history = {}
        self._held = {}
        self._observed = {}
        for path in index.routes:
            self._add(path)

    def _add(self, path):
        for at in reversed(path.calls):
            if at not in self.paths:
                self.order[at] = len(self.order)
            self.paths[at].append(path)
            if at[0].startswith("U") and self.index.uses[at[0]]["kind"] in HOSTS:
                self.hosts[at] = None

    def extend(self, path):
        if not all(self.index.reachable(p) for p in path.calls):
            return False
        if not self.index.live_range(path.read_owner or path.calls[-1][0], path.read):
            return False
        if path not in self.implicit:
            self.implicit[path] = None
            self._add(path)
        return True

    def upstream(self, calls):
        """Project only requested occurrences. A continuation retains its edge roles."""
        for at in calls:
            for path in self.paths.get(at, ()):
                if path not in self.implicit:
                    yield at, path, path.calls.index(at)

    def observations(self, rows):
        """Visit eligible cells in read-to-producer order, once per occurrence."""
        for at in sorted(rows, key=self.order.__getitem__):
            yield from rows[at]

    def history(self, at):
        """Hold the branch and object versions independently of argument alignment."""
        from .behavior_paths import _context

        if at not in self._history:
            index = self.index
            earlier = tuple(
                (slot, tuple(index.fixed_call(p) for p in prior_uses(index, at, slot)))
                for slot in index.events[at]["versions"]
            )
            self._history[at] = (_context(index, at), earlier)
        return self._history[at]

    def held(self, at, port):
        """Every unchanged argument and previous use, including non-transferable ones."""
        key = at, port
        if key not in self._held:
            fixed = tuple(
                (v["slot"], self.index.origin(at, v["slot"])[1].text)
                for v in self.index.calls[at]["inputs"]
                if v["slot"] != port
            )
            self._held[key] = (self.history(at), fixed)
        return self._held[key]

    def endpoint(self, path, projection):
        """A terminal reporting call may be reading its argument, not its own result."""
        end = path.calls[-1]
        if returns(self.index.calls[end]["api"], projection):
            return end
        if (
            len(path.calls) > 1
            and not self.index.events[end]["reads"]
            and path.slots[-1].startswith("arg")
        ):
            previous = path.calls[-2]
            if returns(self.index.calls[previous]["api"], projection):
                return previous
        if (
            projection_name(self.index.text(path.read_owner or end[0], path.read))
            == projection
        ):
            return end

    def covered(self, edit, path):
        """The direct read must already have seen the full changed input in context."""
        if (
            path is None
            or path in self.implicit
            or (edit.consumer and edit.consumer != edit.at)
        ):
            return False
        applied = applied_input(self.index, edit)
        if not applied or self.endpoint(path, edit.delta.observer) != edit.at:
            return False
        slot, value = applied
        api = self.index.calls[edit.at]["api"]
        key = api, slot
        if key not in self._observed:
            from .behavior_paths import direct_paths

            seen = JointConditions(self.index)
            for peer in self.index.by_api[api]:
                if peer not in self.paths:
                    continue
                arg = next(
                    (p for p in self.index.calls[peer]["inputs"] if p["slot"] == slot),
                    None,
                )
                if not arg:
                    continue
                reads = direct_paths(self.index, peer)
                if reads:
                    supplied = self.index.text(peer[0], arg["range"])
                    seen.cover(
                        peer,
                        self.held(peer, slot),
                        supplied,
                        frozenset(projection_name(f).partition(".")[2] for f in reads),
                    )
            self._observed[key] = seen
        requested = edit.delta.observer.split(", ")
        if not all(re.fullmatch(r"[\w$]+(?:\.[\w$]+)+", f) for f in requested):
            return False
        fields = {f.partition(".")[2] for f in requested}
        return self._observed[key].covers(self.held(edit.at, slot), value, fields)

    def recover(self, at, projection):
        """An uncited continuation must be unique, including its object history."""
        matches = [
            path
            for path in self.paths.get(at, ())
            if path not in self.implicit and self.endpoint(path, projection) is not None
        ]
        if len(matches) == 1:
            return matches[0]

    def bind(self, edit):
        """Find one real suffix, never a union of two branches of a diamond."""
        at = edit.at
        if at not in self.hosts or not all(
            self.index.reachable(p) for p in (edit.donor, *edit.support, *edit.window)
        ):
            return
        end = edit.consumer or at
        paths = self.paths[at]
        if edit.observation is not None:
            paths = (edit.observation,) if edit.observation in paths else ()
        best = None
        chosen = None
        for path in paths:
            if edit.observation is None and path in self.implicit:
                continue
            start = path.calls.index(at)
            if end not in path.calls[start:]:
                continue
            if end != at and edit.window:
                chain = path.calls[start + 1 : path.calls.index(end)]
                if any(p not in edit.window for p in chain):
                    continue
            preference = (
                self.index.text(path.read_owner or at[0], path.read)
                == edit.delta.observer,
                set(edit.window).issubset(path.calls),
                end == path.calls[-1],
            )
            if best is None or preference > best:
                best, chosen = preference, path
        return chosen

    def enumerate(self, facts):
        """Materialize only actions licensed by a read and a complete history."""
        for kind, change in facts:
            if (path := self.bind(change)) and not self.covered(change, path):
                yield kind, change, path


def joint_condition(index, edit, path):
    """Separate observed dependency evidence from the proposed intervention.

    In particular, the read at the end of an old trace may come *after* the
    experiment's observation. Do not force the author to execute that suffix.
    """
    from .behavior_paths import _context

    at, end = edit.at, edit.consumer or edit.at
    calls = path.calls if path else tuple(dict.fromkeys((at, end)))
    history = tuple(p for p in edit.window if p not in (at, end))
    held = dict.fromkeys((*calls, *history, end))
    guards, versions = [], []
    for place in held:
        if place[0] != at[0]:
            continue
        guard = _context(index, place)[0]
        guards.extend((place, *condition) for condition in guard)
        for slot, prior in index.events[place]["versions"].items():
            versions.append((place, slot, (place[0], prior)))
    span = edit.delta.span
    fixed = []
    incoming = {}
    if path:
        for destination, slot, kind in zip(
            calls[1:], path.slots, path.kinds, strict=True
        ):
            if kind in {"direct", "derived"}:
                incoming[destination] = slot
    for place in held:
        for operand in index.calls[place]["inputs"]:
            lo, hi = operand["range"]
            if place != at and incoming.get(place) == operand["slot"]:
                continue
            if place == at and span and lo <= span[0] <= span[1] <= hi:
                continue
            fixed.append((place, operand["slot"], (lo, hi)))
    return {
        "read": path.read if path else None,
        "read_owner": (path.read_owner or at[0]) if path else None,
        "basis": "source" if path else "proposed",
        "calls": calls,
        "edges": tuple(zip(path.slots, path.kinds, strict=True)) if path else (),
        "consumer": end,
        "history": history,
        "held": tuple(fixed),
        "guards": tuple(guards),
        "versions": tuple(versions),
        "operand": index.operand(edit),
        "applied": applied_input(index, edit),
        "predicates": edit.conditions,
        "change": (at, edit.delta.span, edit.delta.before, edit.delta.after),
        "projection": edit.delta.observer,
        "phase": "reentry"
        if edit.kind == "reentry"
        else "exit"
        if edit.kind == "exit"
        else "checkpoint"
        if edit.kind == "observation"
        else "return",
    }
