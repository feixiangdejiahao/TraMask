"""Candidate argument transfers between two ranked pairs, for Trace experiments."""

from collections import defaultdict
from itertools import combinations, product
from pathlib import PurePosixPath

from .anchors import JS_REGISTRATION_NAMES, SUFFIXES, _call_name, _parser
from .evidence import CALLS, OBS
from .usage_projection import _excerpt


def _calls(part, tag, issues):
    if part["kind"] in {"source_declaration", "receiver_declaration_material"}:
        return
    suffix = PurePosixPath(part["path"]).suffix
    if suffix not in SUFFIXES:
        issues.append([tag, "unsupported suffix"])
        return
    raw = part["text"].encode()
    shown = _excerpt(part["text"], 2600)
    root = _parser(suffix).parse(raw).root_node
    if root.has_error:
        issues.append([tag, "parse error in fragment, using only intact calls"])
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if (
            node.type not in CALLS
            or node.has_error
            or node.end_byte - node.start_byte > 140
        ):
            continue
        name = _call_name(raw, node)
        if not name or name in JS_REGISTRATION_NAMES or OBS.match(name):
            continue
        args = node.child_by_field_name("arguments")
        if args is None or node.text.decode() not in shown:
            continue
        callee = raw[node.start_byte : args.start_byte].decode().strip()
        if callee.startswith(("expect(", "assert.", "console.")):
            continue
        values = tuple(n.text.decode() for n in args.named_children if not n.is_extra)
        yield callee, values, node.start_point[0] + 1


def _one_argument(left, right):
    # Only the trailing argument may be absent. Do not guess positional shifts.
    if len(left) == len(right):
        diff = [i for i, (a, b) in enumerate(zip(left, right)) if a != b]
        if len(diff) != 1:
            return False
        i = diff[0]
        return not (left[i].isidentifier() and right[i].isidentifier())
    return len(left) + 1 == len(right) and left == right[:-1]


def call_sites(pairs):
    sites = defaultdict(lambda: defaultdict(dict))
    fragments, issues = {}, []
    for pair in pairs:
        rank = pair["rank"]
        for side in "AB":
            part = pair[side]
            key = (part["path"], part["text"])
            tag = f"P{rank}.{side}"
            if key not in fragments:
                fragments[key] = list(_calls(part, tag, issues))
            for callee, args, line in fragments[key]:
                sites[callee][args].setdefault(rank, f"{tag}@{line}")

    return sites, len(fragments), issues


def argument_contrasts(sites):
    for callee, uses in sites.items():
        for a, b in combinations(sorted(uses, key=len), 2):
            if uses[a].keys() & uses[b].keys() or not _one_argument(a, b):
                continue
            # A single arbitrary argument on a bare function has no fixed input
            # or receiver. Keep the special case of omitted arguments.
            if len(a) == len(b) == 1 and callee.isidentifier():
                continue
            yield callee, a, b, uses[a], uses[b]


def cross_pair_contrasts(pairs):
    """Find distinct settings never shown together in one P. No alias inference."""
    sites, fragments, issues = call_sites(pairs)
    edges = {}
    candidates = 0
    for callee, a, b, left, right in argument_contrasts(sites):
        candidates += 1
        first, second = (f"{callee}({', '.join(args)})" for args in (a, b))
        # Prefer a longer shared call context, then a shorter edit.
        fixed = len(callee) + sum(len(x) for x, y in zip(a, b) if x == y)
        for i, j in product(left, right):
            edge = tuple(sorted((i, j)))
            option = (
                -fixed,
                len(first) + len(second),
                callee,
                first,
                second,
                left[i],
                right[j],
            )
            if edge not in edges or option < edges[edge]:
                edges[edge] = option
    chosen = []
    seen = set()
    for edge, (_, _, callee, a, b, src, dst) in sorted(
        edges.items(), key=lambda item: (item[1][:2], item[0])
    ):
        if callee not in seen:
            seen.add(callee)
            chosen.append(
                {"ranks": list(edge), "left": src, "right": dst, "a": a, "b": b}
            )
    return {
        "fragments": fragments,
        "issues": issues,
        "contrasts": candidates,
        "linked_pairs": len(edges),
        "choices": chosen[: len(pairs)],
    }
