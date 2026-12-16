"""Find repository examples of a ranked caller. No match implies execution."""

import math
import re
from collections import defaultdict

_CALL = re.compile(r"\b([A-Za-z_$]\w*)\s*\(")


def _terms(text):
    lines = {s.strip() for s in text.splitlines() if re.search(r"\w", s)}
    return {("call", c) for c in _CALL.findall(text)} | {("line", s) for s in lines}


def neighbors(records, inventory, sources):
    """One distinct short-list entry per pair from unselected repository tests.

    Require a shared full line containing a call. Order by inverse document
    frequency of common lines and called names. Abstain on tied candidates.
    """
    ends = defaultdict(list)
    for rank, doc, pick, _, _ in records:
        if "input_scope" not in doc:
            for side in "AB":
                ends[pick[side]].append((rank, side))

    hosts, tests = {}, {}
    for entry in inventory:
        key = entry["id"]
        if key not in ends and entry["kind"] != "repository_test":
            continue
        source = sources[entry["source"]]
        if entry["sha256"] != source["sha256"]:
            raise ValueError(f"Inventory and source versions differ for {key}")
        body = source["text"].encode()[slice(*entry["body_range"])].decode().strip()
        if key in ends:
            hosts[key] = body
        else:
            tests.setdefault(body, entry)
    for body in hosts.values():
        tests.pop(body, None)

    queries = {key: _terms(text) for key, text in hosts.items()}
    index = {term: [] for terms in queries.values() for term in terms}
    for text in tests:
        for term in _terms(text).intersection(index):
            index[term].append(text)

    choices = []
    for key, terms in queries.items():
        scores, eligible = defaultdict(float), set()
        for kind, name in sorted(terms):
            matches = index[kind, name]
            if not matches:
                continue
            if kind == "line" and _CALL.search(name):
                eligible.update(matches)
            weight = math.log((len(tests) + 1) / len(matches))
            for text in matches:
                scores[text] += weight
        if eligible:
            best = max(scores[text] for text in eligible)
            winners = [text for text in eligible if scores[text] == best]
            if len(winners) == 1:
                for rank, side in ends[key]:
                    choices.append((-best, rank, side, key, winners[0]))

    used, ranks = set(), set()
    for score, rank, side, key, text in sorted(choices):
        if rank in ranks or text in used:
            continue
        common = [t for t in queries[key] if t[0] == "line" and text in index[t]]
        common.sort(key=lambda term: (len(index[term]), term))
        yield {
            "pair": rank,
            "side": side,
            "host": key,
            "test": tests[text]["id"],
            "path": tests[text]["path"],
            "name": tests[text]["name"],
            "score": -score,
            "call_line": next(line for _, line in common if _CALL.search(line)),
            "anchor": common[0][1],
        }
        used.add(text)
        ranks.add(rank)
