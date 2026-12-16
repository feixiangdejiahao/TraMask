"""Historical 20261214 comparison arm. Prefer a new way of reaching an observed value over a repeated API match.

A supplies actual checks. B must exhibit a different arrangement of the same
operations. Both are static examples, including the possible flow to a check.
Neither the feasibility of the transfer nor an expected value follows from it.
"""

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations

from eviweave.artifacts import read_json
from eviweave.context_material import (
    _add_locations,
    _locations,
    _matches,
    _short,
    grounded_evidence,
)
from eviweave.historical_portfolio import VALIDATION_USE
from eviweave.operation_contexts import locate_contexts, operation_sites
from eviweave.slice_behavior import read_behavior_graph


def _read(call, after):
    checks = [
        r["range"]
        for r in call["observations"]
        if r["kind"] in {"assert", "historical_predicate"}
        and r["scope"] == call["scope"]
        and r["range"][1] >= after
    ]
    return min(checks, key=lambda span: (span[0], -span[1]), default=None)


def _parts(call, raw):
    return {arg["slot"]: raw[slice(*arg["range"])] for arg in call["input_expressions"]}


def _orders(calls, providers, hosts, donors):
    """Match setup -> production -> first receiver use to the inverse prefix."""
    seen = set()
    for pos, use in enumerate(calls):
        for ref in providers[tuple(use["range"])]:
            if ref in seen:
                continue
            seen.add(ref)
            if pos < 2:
                continue
            first, second = calls[pos - 2 : pos]
            for creator, setup, host in ((second, first, True), (first, second, False)):
                if (creator["api"], *creator["range"]) != ref:
                    continue
                if setup["observations"] or providers[tuple(setup["range"])]:
                    continue
                if len({creator["api"], use["api"], setup["api"]}) < 3:
                    continue
                key = ("order", use["api"], creator["api"], setup["api"])
                sites = {
                    "create": creator["range"],
                    "setup": setup["range"],
                    "use": use["range"],
                }
                if host:
                    read = _read(creator, use["range"][1])
                    if read is not None:
                        hosts.setdefault(key, {**sites, "read": read})
                else:
                    donors.setdefault(key, sites)


def _nested(call):
    start, end = call["range"]
    return frozenset(
        api
        for slot in call["input_sources"]
        if slot["slot"].startswith("arg")
        for api, i, j in slot["operation_ranges"]
        if start <= i and j <= end
    )


def _joint(group, calls, key, hosts, donors):
    """Find independently checked arguments primed before a common event."""
    singles, prior, combined = {}, {}, []
    for pos, call, args in group:
        if len(args) == 2:
            combined.append(args)
            for op in _nested(call):
                donors.setdefault((*key, op), {"joint": call["range"]})
        if len(args) != 1:
            continue
        value = args[0]
        read = _read(call, call["range"][1])
        if read is None:
            prior[value] = pos, call
        elif value in prior:
            singles.setdefault(value, (*prior[value], pos, call, read))
    for x, y in combinations(singles, 2):
        if any({x, y} == set(args) for args in combined):
            continue
        a, b = singles[x], singles[y]
        last = max(a[0], b[0])
        first = min(a[2], b[2])
        if first <= last + 1 or a[4] == b[4]:
            continue
        # Require a shared operation with a strictly richer input path.
        # Two different literals along the same path give no such witness.
        left, right = _nested(a[3]), _nested(b[3])
        if not (left < right or right < left):
            continue
        for op in left & right:
            hosts.setdefault(
                (*key, op),
                {
                    "between": [
                        calls[last + 1]["range"][0],
                        calls[first - 1]["range"][1],
                    ],
                    "prior_1": a[1]["range"],
                    "prior_2": b[1]["range"],
                    "single_1": a[3]["range"],
                    "single_2": b[3]["range"],
                    "read_1": a[4],
                    "read_2": b[4],
                },
            )


def _contrasts(raw, call, variations):
    """Project one observed argument, holding the remaining input syntax fixed."""
    check = _read(call, call["range"][1])
    use = check or next(
        (
            r["range"]
            for r in call["observations"]
            if r["kind"] == "consumer"
            and r["scope"] == call["scope"]
            and r["basis"] == "nested_syntax"
            and r["range"] != call["range"]
        ),
        None,
    )
    if use is None:
        return
    parts = _parts(call, raw)
    for item in call["input_expressions"]:
        slot = item["slot"]
        if not slot.startswith("arg"):
            continue
        rest = tuple((k, v) for k, v in parts.items() if k != slot)
        key = ("contrast", call["api"], slot, rest)
        variations[key].setdefault(
            parts[slot],
            {
                "argument": item["range"],
                "call": call["range"],
                "read" if check else "consumer": use,
            },
        )


def _patterns(program, analysis, targets, spare):
    """Index non-nested calls once per fragment and lexical scope."""
    hosts, donors = {}, {}
    variations = defaultdict(dict)
    raw = program["text"].encode()
    scopes = defaultdict(list)
    for call in analysis["occurrences"]:
        # An unresolved macro scope cannot establish a shared window.
        if call["scope"] is None:
            continue
        scopes[tuple(call["scope"])].append(call)
        if spare:
            _contrasts(raw, call, variations)
    for group in scopes.values():
        calls = []
        for call in sorted(group, key=lambda c: (c["range"][0], -c["range"][1])):
            if not calls or calls[-1]["range"][1] <= call["range"][0]:
                calls.append(call)
        providers, by_receiver = {}, defaultdict(list)
        for pos, call in enumerate(calls):
            refs = [
                tuple(ref)
                for slot in call["input_sources"]
                if slot["slot"] == "receiver"
                for ref in slot["operation_ranges"]
            ]
            providers[tuple(call["range"])] = refs
            if not spare and call["api"] not in targets:
                continue
            parts = _parts(call, raw)
            if "receiver" in parts and not refs:
                continue
            owner = tuple(sorted({ref[0] for ref in refs}))
            args = tuple(
                value for slot, value in parts.items() if slot.startswith("arg")
            )
            by_receiver[call["api"], owner, parts.get("receiver"), tuple(refs)].append(
                (pos, call, args)
            )
        _orders(calls, providers, hosts, donors)
        for (api, owner, _, _refs), rows in by_receiver.items():
            _joint(rows, calls, ("joint", api, owner), hosts, donors)
    return hosts, donors, variations


def _joins(left, right):
    hosts, _, first = left
    _, donors, second = right
    for key in hosts.keys() & donors.keys():
        yield key, hosts[key], donors[key]
    for key in first.keys() & second.keys():
        # Prefer a contrast not already exercised in A.
        new_values = second[key].keys() - first[key].keys()
        if new_values:
            yield key, next(iter(first[key].values())), second[key][min(new_values)]


def _proposal(programs, analyses, pair, index, rank, observation):
    a, b = (programs[pair[k]]["id"] for k in ("a", "b"))
    return {
        "id": sha256((a + "\0" + b).encode()).hexdigest(),
        "A": a,
        "B": b,
        "rank": rank,
        "pair_index": index,
        "returned_proposal_refs": [],
        "source_relations": [],
        "source_frames": [],
        "context_witnesses": {"sources": [], "contrasts": []},
        "origins": [],
        "context_differences": [],
        "operation_sites": {
            programs[i]["id"]: operation_sites(analyses[i])
            for i in (pair["a"], pair["b"])
        },
        "observation": observation,
    }


def select(programs, analyses, qualified, candidates, *, budget=10):
    """Keep the first host instance and explicit links, then diversify uses."""
    result = list(candidates)
    common = [
        set(qualified[r["pair_index"]]["common"]) if r["B"] is not None else set()
        for r in result
    ]
    counts = Counter(api for names in common for api in names)
    repeated = {api for api, n in counts.items() if n > 1}
    spare = len(result) < budget
    if not repeated and not spare:
        return result
    cache = {}

    def patterns(i):
        if i not in cache:
            cache[i] = _patterns(programs[i], analyses[i], repeated, spare)
        return cache[i]

    positions = {(r["A"], r["B"]): i for i, r in enumerate(result)}
    options = []
    for index, pair in enumerate(qualified):
        if pair.get("returned_consumer_only") or (
            not spare and repeated.isdisjoint(pair["common"])
        ):
            continue
        a, b = pair["a"], pair["b"]
        left = patterns(a)
        if not left[0] and not left[2]:
            continue
        for key, host, donor in _joins(left, patterns(b)):
            kind, api, *_ = key
            if api not in pair["common"] or (not spare and api not in repeated):
                continue
            endpoints = programs[a]["id"], programs[b]["id"]
            old = positions.get(endpoints)
            options.append(
                (
                    old is None,
                    kind == "contrast",
                    -sum("read" in side for side in (host, donor)),
                    -len(pair["common"]),
                    pair["bytes"],
                    endpoints,
                    key,
                    index,
                    host,
                    donor,
                )
            )
    represented = set()
    for new, _, _, _, _, (a, b), key, index, host, donor in sorted(options):
        kind, api, *_ = key
        if api in represented:
            continue
        pair = qualified[index]
        observation = {
            "kind": kind,
            "api": api,
            "A": host,
            "B": donor,
        }
        if not new:
            pos = positions[a, b]
            if "observation" not in result[pos]:
                result[pos] = {**result[pos], "observation": observation}
                represented.add(api)
            continue
        if any((r["A"], r["B"]) in ((a, b), (b, a)) for r in result):
            continue
        other = set(pair["common"])
        taken = [i for i, r in enumerate(result) if r["B"] == b]
        if not taken and len(result) < budget:
            result.append(
                _proposal(programs, analyses, pair, index, len(result) + 1, observation)
            )
            represented.add(api)
            continue
        # A single argument contrast never displaces a ranked package.
        if kind == "contrast":
            continue
        for pos in taken or reversed(range(len(common))):
            old = result[pos]
            if "observation" in old:
                continue
            if api not in common[pos] or not any(api in s for s in common[:pos]):
                continue
            if old["source_relations"] or old["source_frames"]:
                continue
            if old["A"] != a and all(r["A"] != old["A"] for r in result[:pos]):
                continue
            # Rebinding a selected donor retains both fragments elsewhere in
            # the set. A new donor must additionally preserve API coverage.
            if not taken and any(counts[op] == 1 for op in common[pos] - other):
                continue
            result[pos] = _proposal(
                programs, analyses, pair, index, old["rank"], observation
            )
            counts.subtract(common[pos])
            counts.update(other)
            common[pos] = other
            represented.add(api)
            break
    return result


def describe(rank, pair, observation):
    """Render locations from exactly the bytes that supplied the offer."""
    instruction = {
        "order": "Compare A's and B's order with distinct setup values. Change the setting after creation, first use the original object, then inspect A's read. Reconsider the expectation.",
        "contrast": "Compare the marked argument in A and B. If compatible, vary just that input in A while keeping the consumer. Verify the outcome independently.",
        "joint": "Keep A's preparation and intervening event. Try the two separately checked arguments together at the first read using B's call shape, before either individual read.",
    }[observation["kind"]]
    lines = ["Static combination to check if applicable. " + instruction]
    for side in "AB":
        raw = pair[side]["text"].encode()
        for role, (start, end) in sorted(
            observation[side].items(), key=lambda item: item[1]
        ):
            line = raw.count(b"\n", 0, start) + 1
            code = " ".join(raw[start:end].decode().split())
            if len(code) > 160:
                code = code[:157] + "..."
            lines.append(f"{role} P{rank}.{side} L{line} {code}")
    return "\n".join(lines)


def _observation_lines(rank, pair, observation, sites):
    yield describe(rank, pair, observation)
    if observation["kind"] != "order":
        return
    setup = observation["A"]["setup"]
    api = next(site["api"] for site in sites if site["range"] == setup)
    raw = pair["A"]["text"].encode()
    for site in sites:
        if site["api"] != api or not any(
            item["slot"].startswith("arg") for item in site["inputs"]
        ):
            continue
        start, end = site["range"]
        if raw[start:end] != raw[slice(*setup)]:
            line = raw.count(b"\n", 0, start) + 1
            yield (
                f"Other setup values only, outside this sequence P{rank}.A "
                f"L{line} {_short(raw[start:end].decode(), 160)}"
            )
            break


def load_grounded_evidence(directory, issue):
    """Apply the historical observation and location budget to the saved pairs."""
    choices = read_json(directory / "choices.json")
    packages = read_behavior_graph(directory / "packages.json.gz")
    matches = read_behavior_graph(directory / "match_relations.json.gz")
    evidence = grounded_evidence(issue, choices, packages, matches)
    for pick, pair in zip(choices, evidence["pairs"], strict=True):
        rank = pick["rank"]
        links = matches[pick["complete_identity"]]
        lines = list(_matches(pair, pick, links))
        for match in links:
            if match["origin"] != VALIDATION_USE:
                continue
            rel = match["relation"]
            programs = rel["operation_sites"]
            if "observation" in rel:
                lines[:0] = _observation_lines(
                    rank, pair, rel["observation"], programs[pick["A"]]["sites"]
                )
            locations = _locations(
                rank,
                {**pair, "issue": issue},
                {**pick, "undirected": rel["context_differences"]},
                programs,
                locate_contexts(rel, programs),
                distinct_reads=True,
            )
            _add_locations(lines, locations)
        if lines:
            evidence["relations"][str(rank)] = "\n".join(lines)
        else:
            evidence["relations"].pop(str(rank), None)
    return evidence
