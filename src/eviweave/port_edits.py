"""Rank single, directed source changes at observed operation inputs.

A site supplies an observation and the retained context. A second program must
witness the alternative at the corresponding input. Coordinates belong to the
two original UTF-8 snippets. Possible reads are static, not runtime guarantees.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache, lru_cache

from .program_ranking import _terms, public_guidance

# Whole scalar tokens only. Never import an unbound identifier from the donor.
_LITERAL = re.compile(
    rb"""(?:[bBrR]?"(?:\\.|[^"\\])*"|[bBrR]?'(?:\\.|[^'\\])*'|"""
    rb"""\x60(?:\\.|[^\x60\\])*\x60|[-+]?\d+(?:\.\d+)?|true|false|True|False|None|null|nil)"""
)


_SYMBOL = re.compile(rb"[A-Za-z_$]\w*")
# A symbolic input is transferable only if its operands already occur on A.
_NESTED = re.compile(rb"(?:[A-Za-z_$]\w*\(\s*)+[A-Za-z_$]\w*(?:\s*\))+")


@dataclass(frozen=True, slots=True)
class Port:
    api: str
    slot: str
    field: str
    span: tuple
    call: tuple
    value: tuple

    @property
    def key(self):
        return self.api, self.slot, self.field


def _ports(raw, site):
    """Intersect provider facts with this input, excluding upstream aliases."""
    api = site["api"]
    call = tuple(site["range"])
    for inp, source in zip(site["inputs"], site["providers"], strict=True):
        slot = inp["slot"]
        assert slot == source["slot"]
        if not slot.startswith("arg"):
            continue
        lo, hi = inp["range"]
        expr = raw[lo:hi]
        if _LITERAL.fullmatch(expr) and b"\x24{" not in expr:
            value = expr
            if expr.startswith((b'"', b"'", b"\x60")) and b"\\" not in expr:
                value = expr[1:-1]
                kind = "string"
            else:
                kind = "scalar"
            yield Port(api, slot, "", (lo, hi), call, (kind, value))
        elif _NESTED.fullmatch(expr):
            yield Port(
                api, slot, "", (lo, hi), call, ("call", tuple(_SYMBOL.findall(expr)))
            )
        for fact, start, end in source["input_relations"]:
            if fact[0] == "field_choice" and lo <= start < end <= hi:
                _, name, value = fact
                if value[0] == "opaque_string":
                    value = (value[0], raw[start:end])
                yield Port(api, slot, name, (start, end), call, tuple(value))


def _objects(raw, site):
    """Only closed records of direct scalar members prove a member absent."""
    for inp, source in zip(site["inputs"], site["providers"], strict=True):
        lo, hi = inp["range"]
        if (
            not inp["slot"].startswith("arg")
            or raw[lo : lo + 1] != b"{"
            or raw[hi - 1 : hi] != b"}"
        ):
            continue
        fields = {}
        pos = lo + 1
        for fact, start, end in sorted(source["input_relations"], key=lambda x: x[1]):
            if fact[0] == "field_choice" and lo < start < end < hi:
                if raw[pos:start].strip(b", \t\r\n") or fact[1] in fields:
                    break
                fields[fact[1]] = (start, end)
                pos = end
        else:
            if not raw[pos : hi - 1].strip(b", \t\r\n"):
                yield (site["api"], inp["slot"]), fields, (lo, hi)


def _read(raw, site, cue):
    """Prefer a concrete return member to the enclosing historical assertion."""
    readings = []
    for r in site["possible_reads"]:
        start, end = r["range"]
        expr = raw[start:end]
        lo, hi = site["range"]
        if (start, end) == (lo, hi):
            continue
        if r["kind"] == "field" and (
            b")" in expr or raw[end : end + 10].lstrip().startswith(b"(")
        ):
            continue
        if r["kind"] in ("observer_call", "historical_predicate") and re.search(
            rb"\)\s*\.\w+\s*(?:\(\s*)+$", raw[start:lo]
        ):
            # An operation passed to a chained matcher is an expected operand.
            continue
        if r["kind"] == "syntax" and b"\n" in expr and b"{" in expr:
            continue
        if start <= lo < hi <= end and re.search(
            rb"(?:==|!=|<=|>=)\s*$", raw[start:lo]
        ):
            continue
        readings.append(
            (
                (
                    r["kind"] == "field",
                    bool(_terms(expr.decode()) & cue),
                    -len(expr),
                    -start,
                ),
                (start, end),
            )
        )
    if readings:
        return max(readings)[1]


def _receiver(raw, site):
    inputs = site["inputs"]
    if inputs and inputs[0]["slot"] == "receiver":
        name = raw[slice(*inputs[0]["range"])]
        if re.fullmatch(rb"[A-Za-z_$]\w*(?:\.[A-Za-z_$]\w*)*", name):
            return tuple(site["scope"]), name


def _hosts(source, sites, cue, names):
    """Bind direct reads first, then later reads of a shared receiver.

    A standalone public setup call can precede a second public operation
    in the same fragment. This weaker relation warrants an explicit replay
    of the setup after the first observation, preserving the live subject.
    """
    later = {}
    downstream = {}
    for site in sorted(sites, key=lambda x: x["range"][0], reverse=True):
        key = _receiver(source, site)
        api = site["api"].rsplit(".", 1)[-1]
        ports = list(_ports(source, site))
        if not ports and not key and api not in names:
            continue
        read = _read(source, site, cue)
        basis = "direct"
        producer = tuple(site["range"])
        if read:
            if key:
                later[key] = (producer, read)
            if key and api in names:
                downstream[site["api"]] = (producer, read)
        elif key in later:
            producer, read = later[key]
            basis = "receiver"
        elif (
            not any(inp["slot"] == "receiver" for inp in site["inputs"])
            and api in names
            and downstream
            and not source[
                source.rfind(b"\n", 0, producer[0]) + 1 : producer[0]
            ].strip()
        ):
            producer, read = max(
                downstream.values(),
                key=lambda x: len(_terms(source[slice(*x[1])].decode()) & cue),
            )
            basis = "sequence"
        if ports and read:
            yield site, ports, read, (basis, producer)


def _edits(source, hosts, offers, objects, multi, cue):
    for site, ports, read, basis in hosts:
        for p in ports:
            for b, q in offers[p.key].values():
                if p.value == q.value:
                    continue
                if "call" in (p.value[0], q.value[0]):
                    # Nested operands have to be self-contained in A. Repeated
                    # operand shapes can also be joined in a single invocation.
                    if p.value[0] != q.value[0] or p.value[1][0] != q.value[1][0]:
                        continue
                    if not set(q.value[1]).issubset(p.value[1]):
                        continue
                    if (
                        basis[0] == "direct"
                        and p.api in multi
                        and p.slot == "arg0"
                        and site["inputs"][-1]["slot"] == "arg0"
                    ):
                        extra = Port(p.api, "append", "", p.span, p.call, p.value)
                        yield extra, b, q, read, basis
                if basis[0] == "receiver" and not p.field:
                    # No return consumer. Keep the original call and combine the
                    # two actions on the existing receiver before the same read.
                    start = p.call[0]
                    lo = source.rfind(b"\n", 0, start) + 1
                    if not source[lo:start].strip():
                        extra = Port(p.api, "repeat", p.slot, p.span, p.call, p.value)
                        yield extra, b, q, read, basis
                yield p, b, q, read, basis
        for key, fields, span in _objects(source, site):
            api, slot = key
            for names, (b, (other, call, values)) in objects[key].items():
                # Closed records can witness both absence and a new joint state.
                if len(fields) == len(names) + 1 and names < fields.keys():
                    (name,) = fields.keys() - names
                    p = next(p for p in ports if p.span == fields[name])
                    yield p, b, Port(api, slot, name, other, call, ()), read, basis
                if fields.keys() - names:
                    for name in sorted(names - fields.keys()):
                        q = values[name]
                        if _terms(name) & cue:
                            p = Port(
                                api, "insert", name, span, tuple(site["range"]), ()
                            )
                            yield p, b, q, read, basis


def rank_port_edits(programs, profiles, pairs, issue, patch, *, budget=10):
    """Join qualified neighbors on input coordinates and diversify edit coverage."""
    guidance = public_guidance(issue, patch)
    cue = guidance["terms"]
    names = guidance["api_names"]
    neighbors = defaultdict(dict)
    for pair in pairs:
        a, b = pair["a"], pair["b"]
        if a != b:
            neighbors[a][b] = None
    raw = {
        i: programs[i]["text"].encode()
        for i in set(neighbors).union(*neighbors.values())
    }

    @lru_cache(maxsize=4096)
    def words(text):
        return _terms(text) & cue

    @cache
    def index(i):
        ports = defaultdict(dict)
        records = defaultdict(dict)
        multi = set()
        for site in profiles[i]["sites"]:
            owned = {p.span: p for p in _ports(raw[i], site)}
            for p in owned.values():
                ports[p.key].setdefault(p.value, p)
            for key, fields, span in _objects(raw[i], site):
                records[key].setdefault(
                    frozenset(fields),
                    (
                        span,
                        tuple(site["range"]),
                        {k: owned[v] for k, v in fields.items()},
                    ),
                )
            if (
                sum(
                    port["slot"].startswith("arg")
                    and bool(_NESTED.fullmatch(raw[i][slice(*port["range"])]))
                    for port in site["inputs"]
                )
                > 1
            ):
                multi.add(site["api"])
        return ports, records, multi

    best = {}
    for a, linked in neighbors.items():
        source = raw[a]
        sites = profiles[a]["sites"]
        hosts = list(_hosts(source, sites, cue, names))
        offers = defaultdict(dict)
        objects = defaultdict(dict)
        multi = set()
        if not hosts:
            continue
        keys = {p.key for _, ps, _, _ in hosts for p in ps}
        containers = {k[:2] for k in keys if k[2]}
        for b in sorted(linked, key=lambda i: (not programs[i]["agent_eligible"], i)):
            other, records, repeated = index(b)
            multi.update(repeated)
            for target, available, match in (
                (offers, other, keys),
                (objects, records, containers),
            ):
                for key in match.intersection(available):
                    for value, datum in available[key].items():
                        target[key].setdefault(value, (b, datum))

        candidates = _edits(source, hosts, offers, objects, multi, cue)
        for p, b, q, read, basis in candidates:
            lo, hi = p.call
            name = p.api.rsplit(".", 1)[-1]
            observed = source[slice(*read)].decode()
            read_words = words(observed)
            base = 2 * (name in names) + 2 * bool(words(name)) + bool(read_words)
            base += bool(words(programs[a]["name"]))
            first, last = p.span
            before = source[first:last]
            after = raw[b][slice(*q.span)] if q.value else b""
            if before == after:
                continue
            axis = words(p.field or before.decode()) | words(after.decode())
            kept = words((source[lo:first] + source[last:hi]).decode()) - words(name)
            score = base + 3 * bool(axis) + bool(axis & read_words)
            score += bool(kept - axis) + programs[b]["agent_eligible"]
            score += bool(p.field and words(p.field))
            score += basis[0] == "direct"
            if p.slot in ("append", "insert", "repeat"):
                score += 2
            elif q.value:
                edited = source[lo:first] + after + source[last:hi]
                if edited not in source and edited not in raw[b]:
                    score += 2
            if p.value and q.value and p.value[0] != q.value[0]:
                score -= 1
            identity = (p.key, frozenset((p.value, q.value)))
            priority = (
                score,
                -len(before) - len(after),
                -len(source),
                -a,
                -first,
                -b,
                -q.span[0],
            )
            if identity not in best or priority > best[identity][0]:
                best[identity] = (priority, a, b, p, q, read, basis)

    chosen = []
    emitted = set()
    used = Counter()

    def utility(key):
        priority, a, b, p, _, _, _ = best[key]
        repeats = used[p.key] + used[a] + used[b]
        return ((priority[0] + 1) / (1 + repeats), priority)

    while best and len(chosen) < budget:
        key = max(best, key=utility)
        priority, a, b, p, q, read, basis = best.pop(key)
        action = p.slot if p.slot in ("append", "repeat", "insert") else "edit"
        effect = (raw[a], p.span, action, q.field, q.value)
        if effect in emitted:
            continue
        emitted.add(effect)
        used.update((p.key, a, b))
        chosen.append(
            _render(len(chosen) + 1, raw, a, b, p, q, read, basis, priority[0])
        )
    return chosen


def _render(rank, raw, a, b, p, q, read, basis, score):
    def show(i, span):
        line = 1 + raw[i].count(b"\n", 0, span[0])
        return f"L{line} " + raw[i][slice(*span)].decode()

    basis, producer = basis
    name = p.slot + ("." + p.field if p.field else "")
    action = "Replace only" if q.value else "Omit only"
    link = "with B" if q.value else "as absent in B"
    variant = f"{action} A {show(a, p.span)} {link} {show(b, q.span)}."
    control = f"Use A's {name} unchanged at {show(a, p.span)}."
    if p.slot in ("repeat", "append"):
        control = f"Run A unchanged at {show(a, p.call)}."
    if p.slot == "insert":
        control = f"Leave {p.field} absent in A {show(a, p.span)}."
        variant = f"Add just B {show(b, q.span)} to A {show(a, p.span)}. Retain every existing field."
    if p.slot == "repeat":
        variant = f"Immediately after A {show(a, p.call)}, repeat it on the same receiver with only {p.field} changed to B {show(b, q.span)}."
    if p.slot == "append":
        variant = f"Pass B {show(b, q.span)} as a second argument alongside A {show(a, p.span)} in that same invocation."
    if basis == "sequence":
        control = f"After A's first observation, reapply A {show(a, p.call)} unchanged, leaving the observed object alive."
        variant = f"At the same point reapply A {show(a, p.call)} on the same live subject with this edit. {variant}"
    measurement = f"Record the actual value at A {show(a, read)} before logging or asserting, including any earlier exception."
    if basis == "sequence":
        measurement = (
            f"After reconfiguration repeat A {show(a, producer)}. " + measurement
        )
    return {
        "rank": rank,
        "observed_call": producer,
        "a": a,
        "b": b,
        "score": score,
        "read_basis": basis,
        "api": p.api,
        "port": name,
        "host_call": p.call,
        "donor_call": q.call,
        "host_span": p.span,
        "donor_span": q.span,
        "read_span": read,
        "keep": f"Keep A's setup, receiver and all other inputs at {show(a, p.call)}.",
        "control": control,
        "variant": variant,
        "read": measurement,
    }
