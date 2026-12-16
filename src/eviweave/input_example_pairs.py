"""Compare examples from the public issue inside inputs bound to one consumer slot."""
from collections import defaultdict
from itertools import combinations

from .program_relations import KEYWORDS, embedded_syntax


def tokens(text):
    parse = embedded_syntax(text)
    return (
        ()
        if parse["issues"]
        else tuple((word, kind) for word, kind, *_ in parse["tokens"])
    )


def contains(source, example):
    """Allow consistent renaming of multi-token example operands; preserve callee and member spelling."""
    width = len(example)
    if width == 0:
        return False
    for start in range(len(source) - width + 1):
        names, values = {}, {}
        for i, ((word, kind), (actual, actual_kind)) in enumerate(
            zip(example, source[start : start + width], strict=True)
        ):
            callee = i + 1 < width and example[i + 1][0] == "("
            member = i > 0 and example[i - 1][0] == "."
            fixed = kind != "identifier" or width == 1 or word in KEYWORDS or callee or member
            if kind != actual_kind:
                break
            if fixed and word != actual:
                break
            if not fixed and (
                actual in KEYWORDS
                or names.setdefault(word, actual) != actual
                or values.setdefault(actual, word) != word
            ):
                break
        else:
            return True
    return False


def split_examples(site_profiles, candidate_ports):
    """Find two examples supplied separately at a port and unseen together in one input.

    Site profiles must be for individual input values. Candidate ports must already
    support a source-bound whole-input replacement with an observation in its host.
    """
    supplied = defaultdict(set)
    seen = defaultdict(set)
    for material, port, examples in site_profiles:
        supplied[material, port].update(examples)
        seen[port].update(combinations(sorted(examples), 2))
    supported = defaultdict(set)
    for a, b, ports in candidate_ports:
        for port in ports:
            left = supplied[a, port]
            right = supplied[b, port]
            for a_example in left - right:
                for b_example in right - left:
                    pair = tuple(sorted((a_example, b_example)))
                    if pair not in seen[port]:
                        supported[a, b].add((port, *pair))
    return supported


def select(supports, sizes, budget=10):
    """Cover different pairs of issue examples with concrete two-material witnesses."""
    alternatives = defaultdict(list)
    for row in supports:
        relations = frozenset(map(tuple, row["combinations"]))
        alternatives[relations].append((row["A"], row["B"]))
    # Select the smallest concrete two-material witness for each distinct set.
    # Identical clause matches can still correspond to different behaviors.
    representatives = {
        keys: min(pairs, key=lambda ab: (sum(sizes[x] for x in ab), ab))
        for keys, pairs in alternatives.items()
    }
    result, covered = [], set()
    while representatives and len(result) < budget:
        key = min(
            representatives,
            key=lambda s: (
                -len(s - covered),
                sum(sizes[x] for x in representatives[s]),
                representatives[s],
            ),
        )
        if key <= covered:
            break
        a, b = representatives.pop(key)
        result.append({"A": a, "B": b, "evidence": sorted(key - covered)})
        covered.update(key)
    return result
