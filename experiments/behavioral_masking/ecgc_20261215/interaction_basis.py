"""Find uses that differ at one level of a call and can be joined at another."""

import re
from collections import defaultdict
from itertools import combinations

from eviweave.program_ranking import _terms


def _applications(workspace, profiles):
    """Direct arguments at each original site. Do not flatten nested calls."""
    indices = workspace["indices"] + workspace["neighbors"]
    for i, use in zip(indices, workspace["uses"][: len(indices)], strict=True):
        raw = use["text"].encode()
        for call in profiles[i]["sites"]:
            args = []
            for item in call["inputs"]:
                if item["slot"] not in ("receiver", "callable"):
                    args.append(raw[slice(*item["range"])].decode().strip())
            lo, hi = call["range"]
            if hi - lo > 200:
                continue
            text = raw[lo:hi].decode()
            head, sep, _ = text.partition("(")
            if sep and "\n" not in head and call["scope"] is not None:
                yield use["label"], call["api"], tuple(call["scope"]), head, args, text


def _join_sites(workspace, profiles, terms):
    """Offer the original, unverified arity hypotheses to the review prompt."""
    pairs = defaultdict(dict)
    arities = defaultdict(dict)
    for label, api, scope, head, args, text in _applications(workspace, profiles):
        if len(args) == 2:
            arities[api, "." in head].setdefault(label, text)
        if label.startswith("U") and len(args) == 1 and "(" in args[0]:
            pairs[label, api, scope, head].setdefault(args[0], text)
    for (label, api, scope, head), forms in pairs.items():
        exemplar = next(
            ((k, v) for k, v in arities[api, "." in head].items() if k != label), None
        )
        if not exemplar:
            continue
        other, source = exemplar
        for a, b in combinations(forms, 2):
            if a.partition("(")[0] != b.partition("(")[0]:
                continue
            names = _terms(a) | _terms(b) | _terms(head)
            if not names & terms:
                continue
            score = (a.count("(") != b.count("("), len(names & terms), -len(a + b))
            joint = f"{head}({a}, {b})"
            description = (
                f"{label} separate {forms[a]} and {forms[b]} | {other} binary {source} | "
                f"try both whole arguments at the outer call {joint}"
            )
            yield score, api, (description, label, other, joint)


def _client_context(workspace, terms):
    """Expose context of short client excerpts, including visible name bindings."""
    n = len(workspace["indices"])
    seen = {s.strip() for p in workspace["uses"][:n] for s in p["text"].splitlines()}
    host_terms = _terms(" ".join(sorted(seen)))
    for use in workspace["uses"][n : n + len(workspace["neighbors"])]:
        for line in use["text"].splitlines():
            s = line.strip()
            if not s or s in seen or len(s) > 180 or s.startswith(("#", "//", "*")):
                continue
            seen.add(s)
            words = _terms(s)
            overlap = words & terms
            binding = re.match(r"(?:import|from)\s+", s) is not None
            if not overlap and not (binding and words & host_terms):
                continue
            yield (binding, len(overlap), -len(s)), use["label"], f"{use['label']} {s}"


def _spread(offers, limit):
    groups = defaultdict(list)
    for _, key, text in sorted(offers, reverse=True):
        groups[key].append(text)
    return [
        line
        for _, line in sorted(
            ((j, text) for group in groups.values() for j, text in enumerate(group)),
            key=lambda pair: pair[0],
        )[:limit]
    ]


def context(workspace, profiles, issue):
    terms = _terms(issue)
    joined = _spread(_join_sites(workspace, profiles, terms), 16)
    clients = _spread(_client_context(workspace, terms), 72)
    return "\n".join(
        [
            "ALTERNATIVE CLIENT CONTEXT (source lines)",
            *clients,
            "SEPARATE OBSERVATIONS WITH A COMMON OUTER CALL (check feasibility)",
            *(row[0] for row in joined),
        ]
    )


COMPLEMENT = """You are selecting the final five entries of a ten-comparison validation plan. The first five are fixed. Maximize the chance of detecting an actual behavior the public request promises and the implementation misses. Your only inputs are public requirements, the delivered code, recovered uses and unverified suggestions. Produce five NEW comparisons, one per rank, complementary to those first five.

Begin with the public promises not yet convincingly tested by the fixed five. Look across validation fragments U, additional client contexts X and changed code D for simple ways the author could have tested two behaviors in isolation but missed their interaction. Do not merely find small variations of existing examples. Each selected comparison must actually exercise a new condition relative to the old checks and the fixed five. A new observation can be as important as a new input. Do not assume an assertion in the supplied examples is correct.

Think of a combination as transplanting a behavior from one context into another while preserving the stimulus that makes both relevant. Try to predict the state after the transplant on the submitted code. Find a concrete reason why that behavior could contradict the public contract. In particular, check whether a test accidentally masks the effect it claims to cover: a second input can absorb an effect, a guard can prevent reaching it, or a later read can hide an earlier failure. Use ordinary defaults unless the non-default setting is itself essential.

Use the additional static context to decide where the transfer belongs. If two readings are made separately, can their complete expressions be passed to one enclosing operation? Respect the level at which the operands are combined. Two independent invocations in one test do not exercise a joint condition. If the same result is produced and consumed, transfer the consumer's environment too, including its bindings. When an object is constructed under one assumption, use it for the first time under a different one, keeping the original receiver live. Whenever something is implicit in one use and explicit in another, vary the provider while holding the dependent use fixed. Choose only perspectives that make sense here.

The suggestions are raw ideas, with no execution feedback. Check them against the source. Keep the ones likely to expose real mistakes, improve them, or invent better ones. Prefer a short, decisive, new behavioral distinction over speculative edge cases. Consider all relevant promises even if the suggestions ignore one. Avoid duplicates, uncontrolled nondeterminism, hidden helpers, illegal setups and imagined public requirements.

Each item combines one runnable U and a distinct U, X or D. Both must contribute a specific operation, input, setting, conditional or read. The writer only gets your two sources and KEEP/CONTROL/CHANGE/READ. They cannot look up the public request or rediscover the gap. State concrete input values, bindings, activation conditions and chronology, exactly what is moved where, and the first decisive public read on each row. If the operation can throw, preserve any relevant state on that path. Make the transferred row expose the potential problem. One contrast per rank. No assertions, predicted outputs, menus or full programs.
Return JSON only {"selected":[{"host":"U1","donor":"X1","distinction":"briefly identify the uncovered interaction and its connection to the implementation","keep":"exact shared setup and activation","control":"baseline action","variant":"precise source, change, position and order","read":"public measurement and timing"}]}. Use actual labels. Return at most five."""


def completion_material(extra, fixed, ideas):
    """The new search cannot spend slots already allocated to acceptance checks."""
    from .transcript import review_message

    header = review_message("", fixed[:5], "FIXED FIVE")
    return review_message(extra + header, fixed[5:] + ideas)


def extend(fixed, alternative):
    """Two equal allocations. Invalid entries keep their rank in either half."""

    def signature(row):
        return tuple(
            row[k].strip()
            for k in ("host", "donor", "keep", "control", "variant", "read")
        )

    result = fixed[:5]
    seen = {signature(r) for r in result if "invalid" not in r}
    for row in alternative[:5]:
        rank = len(result) + 1
        if "invalid" not in row and signature(row) in seen:
            result.append({"rank": rank, "invalid": "duplicate of earlier comparison"})
        else:
            result.append({**row, "rank": rank})
            if "invalid" not in row:
                seen.add(signature(row))
    return result


def interleave(workspace, profiles, issue, supplement, review, *, prioritize_joins):
    """Merge unscored searches by within-list rank. Ties favor the gap search.

    Give priority only to actual transplants of a proposed outer call with
    both original endpoints. A shared API name alone cannot earn priority.
    """
    joins = defaultdict(list)
    if prioritize_joins:
        for _, a, b, call in _spread(
            _join_sites(workspace, profiles, _terms(issue)), 16
        ):
            joins[a, b].append(call)
    proposals = []
    for source, rows in (("supplement", supplement), ("review", review)):
        for row in rows:
            matched = None
            if "invalid" not in row:
                for call in joins[row["host"], row["donor"]]:
                    if any(call in row[k] for k in ("keep", "variant", "read")):
                        matched = call
                        break
            proposals.append(
                {
                    **row,
                    "proposal": source,
                    "proposal_rank": row["rank"],
                    "join": matched,
                }
            )
    return sorted(proposals, key=lambda r: (r["join"] is None, r["rank"]))[:5]
