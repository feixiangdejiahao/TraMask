"""Seek distinct observed conditions in the compatible pairs of validation fragments."""

import re
from functools import cache

from .program_ranking import _terms


def _features(program, analysis, intent):
    """Index arguments, including nested literals and object fields."""
    text = program["text"]
    raw = text.encode()
    words = _terms(program["name"] + " " + text)
    features = {("intent", word) for word in words & intent}
    inputs = set()
    for call in analysis["occurrences"]:
        api = call["api"].rsplit(".", 1)[-1]
        features.add(("operation", api))
        for obs in call["observations"]:
            if obs["kind"] in {
                "assert",
                "historical_predicate",
                "field",
                "observer_call",
            }:
                features.add(("read", api, obs["kind"]))
        for part in call["input_expressions"]:
            value = raw[slice(*part["range"])].decode()
            for token in re.findall(r"""["'`][^"'\n`]*['"`]|\w+""", value):
                inputs.add(token)
                features.add(("input", api, part["slot"], token))
    # Decorators and sample tables can bind test inputs outside the call site.
    features.update(
        ("sample", token)
        for token in re.findall(r"""["'`][^"'\n`]{0,128}['"`]|\b\d+\b""", text)
        if token not in inputs
    )
    return features


def _validations(programs, analyses, qualified, prior, issue, *, budget=10):
    """Select compatible A/B assignments. Reusing either endpoint brings no new conditions."""
    ids = {p["id"]: i for i, p in enumerate(programs)}
    links = {(r["a"], r["b"]) for r in qualified if not r.get("returned_consumer_only")}
    links.update((ids[r["A"]], ids[r["B"]]) for r in prior)
    intent = _terms(issue)
    # Encode the exact union in a bitset per endpoint, not per pair. A condition
    # present on both sides contributes only once, even in the first round.
    atoms = {}
    masks = {}
    for i in sorted({member for pair in links for member in pair}):
        mask = 0
        for atom in _features(programs[i], analyses[i], intent):
            mask |= 1 << atoms.setdefault(atom, len(atoms))
        masks[i] = mask

    covered = 0
    selected = []
    donors = set()
    lengths = [len(p["text"]) for p in programs]
    for _ in range(budget):
        fresh = {i: mask & ~covered for i, mask in masks.items()}
        best = None
        for a, b in links:
            if b in donors or (b, a) in selected:
                continue
            gain = (fresh[a] | fresh[b]).bit_count()
            item = (gain, -(lengths[a] + lengths[b]), -a, -b)
            if best is None or item > best:
                best = item
        if best is None:
            break
        a, b = -best[2], -best[3]
        selected.append((a, b))
        covered |= masks[a] | masks[b]
        donors.add(b)
    return selected


def add_donors(
    programs, analyses, qualified, eligible, additions, issue, *, excluded=()
):
    """Link an invoked example to a matching validation by shared, task-grounded names."""
    if not additions:
        return
    intent = _terms(issue)
    for p in additions:
        programs.append(p)
        analyses.append({"occurrences": [], "issues": []})
    names = [set(re.findall(r"\b[A-Za-z_]\w{2,}", p["text"])) for p in programs]
    mentions = [_terms(p["text"]) & intent for p in programs]
    for j in range(len(programs) - len(additions), len(programs)):
        for i in range(j):
            if i in excluded:
                continue
            if programs[j]["kind"] == "interface_projection":
                if i in eligible or programs[i]["kind"] == "validation_invocation":
                    shared = names[i].intersection(programs[j]["symbols"])
                    if shared:
                        qualified.append(
                            {"a": i, "b": j, "common": [], "anchors": sorted(shared)}
                        )
                continue
            if not (mentions[i] and mentions[j]):
                continue
            shared = mentions[i] & mentions[j]
            common = names[i] & names[j]
            if not common:
                continue
            if not shared:
                if programs[i]["kind"] != "repository_test":
                    continue
                shared = _terms(" ".join(sorted(common)))
                if not shared:
                    continue
            if i in eligible or programs[i]["kind"] == "validation_invocation":
                qualified.append(
                    {"a": i, "b": j, "common": [], "anchors": sorted(shared)}
                )
            if (
                programs[j]["agent_eligible"]
                and programs[i]["kind"] != "source_declaration"
            ):
                qualified.append(
                    {"a": j, "b": i, "common": [], "anchors": sorted(shared)}
                )


def _place_projection(pairs, suggestion, budget, uses, documents):
    """Prefer the replacement losing the fewest distinct issue terms, then endpoints."""
    if len(pairs) < budget:
        pairs.append(suggestion)
        return

    def damage(j):
        old = set(pairs[j])
        keep = set(suggestion) | {x for k, p in enumerate(pairs) if j != k for x in p}
        lost = set().union(*(uses[i] for i in old)) - set().union(
            *(uses[i] for i in keep)
        )
        return len(lost), len(old - keep), -j

    replaceable = [k for k, (_, b) in enumerate(pairs) if b not in documents]
    if replaceable:
        pairs[min(replaceable, key=damage)] = suggestion


def choose(programs, analyses, qualified, prior, issue, *, budget=10):
    """Select real validations first, then at most one changed and one adjacent interface."""
    if not budget:
        return []
    documents = {
        i: p for i, p in enumerate(programs) if p["kind"] == "interface_projection"
    }
    base = [r for r in qualified if r["b"] not in documents]
    pairs = _validations(programs, analyses, base, prior, issue, budget=budget)
    if not documents:
        return pairs
    intent = _terms(issue)
    uses = {i: _terms(programs[i]["text"]) & intent for pair in pairs for i in pair}

    @cache
    def mentioned(symbol):
        return bool(_terms(symbol) & intent)

    boundaries = [r for r in qualified if r["b"] in documents]
    for changed in (True, False):
        selected = {i for pair in pairs for i in pair}
        options = []
        for r in boundaries:
            a, b = r["a"], r["b"]
            if documents[b]["changed"] != changed:
                continue
            p = documents[b]
            match = {x for x in r["anchors"] if mentioned(x)}
            expanded = {x for x in p["novelty"] if mentioned(x)}
            if not match and not expanded:
                continue
            relevance = len(match | expanded)
            bindings = len(set(r["anchors"]))
            options.append(
                (relevance, bindings, a in selected, -len(p["text"]), -a, -b)
            )
        if not options:
            continue
        top = max(options)
        a, b = -top[-2], -top[-1]
        for i in (a, b):
            if i not in uses:
                uses[i] = _terms(programs[i]["text"]) & intent
        _place_projection(pairs, (a, b), budget, uses, documents)
    return pairs
