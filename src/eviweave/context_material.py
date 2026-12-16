"""Render source-bound contrasts, keeping static direction separate from execution."""

import json
import re
from collections import defaultdict
from functools import cache

from .anchors import STRINGS, _parser
from .artifacts import read_json
from .contrast_design import evidence_relevance
from .directed_index import _grammar
from .linked_trace import history_blocks, static_hints
from .operation_contexts import locate_contexts
from .relation_probe import relation_record
from .slice_behavior import read_behavior_graph


def _short(text, limit):
    # A string literal's spacing can itself be the observation (e.g. layout).
    text = text.replace("\r", r"\r").replace("\n", r"\n")
    if len(text) <= limit:
        return text
    return text[: limit - 18] + " … " + text[-15:]


def _matches(doc, pick, matches):
    """Use upstream edit/operand data, without assigning it a test objective."""
    left = dict(doc["A"], id=pick["A"])
    for match in matches:
        origin, rel = match["origin"], match["relation"]
        if origin == "condition_coverage":
            if rel["anchors"]:
                names = ", ".join(rel["anchors"][:12])
                if "usage_basis" in rel:
                    guidance = {
                        "alternate form": "Compare the attachment of the same expression or prefix in A and B.",
                        "interface": "Check unexercised declarations in B against the inputs or reads in A.",
                        "co-usage": "Check whether a sibling option from the same group can occupy the input slot in A.",
                        "input": "B is the submitted version of the input prepared by A. Check the changed fields.",
                        "fixture reader": "Trace the prepared input through the test directory and the reader in B.",
                        "implementation": "Compare alternate implementations of the same base. Preserve the observation in A.",
                        "citation": "B is an example from documentation cited by the original sources. Check version and applicability.",
                    }
                    yield f"{guidance[rel['usage_basis']]} Static anchors: {names}."
                else:
                    yield f"Lexical overlap only ({names}). Check bindings against the fragments."
                if rel.get("members_outside_validation"):
                    unseen = ", ".join(rel["members_outside_validation"][:8])
                    yield f"B also declares {unseen}. These names were absent from the validation code. Verify reachability before use."
            elif rel["common"]:
                yield "Shared operations " + ", ".join(rel["common"][:10])
            else:
                yield "Static source connection. Verify both endpoints before transferring a value."
            continue
        if origin == "same_operation_and_source_connections" and rel["source_frames"]:
            # A return-use reference does not contain an input graft's operands.
            grafts = [
                f for f in rel["source_frames"] if "returned_proposal_ref" not in f
            ]
            rel = {**rel, "source_frames": grafts}
        record = relation_record(origin, rel, left, doc["B"], [])
        if "context_differences" in record:
            continue
        if "input_context_graft" in record:
            graft = record["input_context_graft"]
            for edit in graft["edits"][:2]:
                replacement, parent, hole = (
                    _short(graft["nodes"][edit[key]], 120)
                    for key in ("replacement", "parent", "hole")
                )
                yield f"Recorded edit in {edit['operation']}: insert A {replacement} in B {parent} at {hole}"
        else:
            body = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            yield "Recorded match " + _short(body, 1800)


def _source_width(source, limit):
    """Measure the uncut source with compact spacing for selection only."""
    return min(limit, len(" ".join(source.split())))


def _possible_consumers(raw, call, *, distinct_reads):
    """Keep potential reads bound to the exact call whose input was selected."""
    end = call["range"][1]
    reads = sorted(
        (
            r["range"]
            for r in call["possible_reads"]
            if r["kind"] in {"field", "observer_call", "consumer", "assert"}
            and r["range"] != call["range"]
        ),
        key=lambda span: (span[0] < end, span[0], span[1]),
    )
    extra = 0
    suffix = ""
    if reads:
        first = raw[slice(*reads[0])].decode()
        if distinct_reads:
            # A consumer and the subexpression it contains are one read.
            # Keep other independent consumers of this exact call result.
            outer = []
            for a, b in sorted(reads, key=lambda span: (span[0], -span[1])):
                if not outer or b > outer[-1][1]:
                    outer.append((a, b))
            spans = sorted(outer, key=lambda span: span[0] < end)
        else:
            spans = reads[:1]
        observations = dict.fromkeys(_short(raw[a:b].decode(), 65) for a, b in spans)
        visible = " | also reads ".join(list(observations)[:3])
        extra = len(visible) - _source_width(first, 65)
        suffix = " may feed " + visible
    return suffix, extra


def _locations(rank, doc, pair, programs, view, *, distinct_reads):
    """Resolve call occurrences by their owning program and byte range."""
    side = {pair[k]: k for k in "AB"}
    bodies = {k: doc[k]["text"].encode() for k in "AB"}

    @cache
    def show(program, index, *, compact=False):
        label = side[program]
        raw = bodies[label]
        call = programs[program]["sites"][index]
        start, end = call["range"]
        line = raw.count(b"\n", 0, start) + 1
        source = raw[start:end].decode()
        limit = 62 if compact else 96
        code = _short(source, limit)
        suffix, extra = (
            ("", 0)
            if compact
            else _possible_consumers(raw, call, distinct_reads=distinct_reads)
        )
        extra += len(code) - _source_width(source, limit)
        return f"P{rank}.{label} L{line} {code}{suffix}", extra

    entries = {}
    if view:
        for group in view["contrasts"]:
            ends = []
            for role in ("hosts", "donors"):
                rows = [view["sources"][i] for i in group[role]]
                # A proposed graft has no call occurrence in the original text.
                ends.append(
                    tuple(
                        (r["program"], i)
                        for r in rows
                        if "frame" not in r
                        for i in r["sites"]
                    )
                )
            host, donor = ends
            if not host or not donor:
                continue
            op = group["operation"]
            varies = tuple(group["varies"])
            target = group["target"]
            key = op, host, donor, varies
            entries.setdefault(key, set()).add(str(target))
    lines = []
    for (op, host, donor, varies), targets in entries.items():
        cross = host[0][0] != donor[0][0]
        (left, a), (right, b) = show(*host[0]), show(*donor[0])
        label = "Host" if cross else "Within one fragment only, host"
        near = "" if op in targets else " near " + _short(min(targets), 55)
        row = f"{label} {left} <- donor {right} | {op}{near} differs in {','.join(varies)}"
        lines.append(
            (op, cross, op in targets, varies, row, (host[0], donor[0]), a + b)
        )

    # An old marginal cell can describe a change within A. Pairing these
    # occurrences is a search cue only, even when concrete expressions differ.
    weak = defaultdict(set)
    for change in pair["undirected"]:
        weak[change["operation"]].update(change["varies"])
    for op, slots in weak.items():
        sites = []
        for k in "AB":
            program = pair[k]
            calls = programs[program]["sites"]
            indices = [i for i, c in enumerate(calls) if c["api"] == op]
            for i in dict.fromkeys(indices[:1] + indices[-1:]):
                sites.append(show(program, i))
        lines.append(
            (
                op,
                False,
                False,
                sorted(slots),
                f"Undirected hint {op} ({','.join(sorted(slots))}), verify sites: "
                + " / ".join(text for text, _ in sites),
                (),
                sum(extra for _, extra in sites),
            )
        )
    if not lines:
        return
    score = evidence_relevance(doc["issue"], [l[0] for l in lines])

    def priority(item):
        op, cross, direct, slots, _, _, _ = item
        return (
            score(op) > 0,
            cross,
            direct,
            any(k.startswith("arg") for k in slots),
            "result" in slots,
            score(op),
        )

    used = set()
    for op, cross, _, _, text, ends, extra in sorted(lines, key=priority, reverse=True):
        if op in used:
            continue
        if cross:
            # A repeated call may omit or supply an argument differently.
            # Keep a second actual occurrence on each side, without claiming
            # it took part in this particular static transfer.
            others = []
            for program, index in ends:
                calls = programs[program]["sites"]
                remaining = [
                    i for i, c in enumerate(calls) if c["api"] == op and i != index
                ]
                if remaining:
                    alt = max(
                        remaining,
                        key=lambda i: (
                            len(calls[i]["inputs"]) != len(calls[index]["inputs"]),
                            abs(i - index),
                        ),
                    )
                    other, spacing = show(program, alt, compact=True)
                    others.append(other)
                    extra += spacing
            if others:
                text += " | also present " + " / ".join(others)
        yield text, len(text) - extra
        used.add(op)


def _add_locations(lines, locations):
    # Select links at the original width. Enriching one read must never
    # displace an unrelated operation from the same evidence pair.
    remaining = 1350 - sum(map(len, lines))
    for text, width in locations:
        if width <= remaining:
            lines.append(text)
            remaining -= width


def _trace_locations(rank, pair, sites):
    """Show the lexical order of shared calls and their reads within one scope."""
    common = {c["api"] for c in sites["A"]} & {c["api"] for c in sites["B"]}
    if not common:
        return
    for side, calls in sites.items():
        raw = pair[side]["text"].encode()
        by_scope = defaultdict(list)
        for call in calls:
            if call["api"] in common and call["scope"] is not None:
                by_scope[tuple(call["scope"])].append(call)
        if not by_scope:
            continue
        local = max(by_scope.values(), key=lambda group: len({c["api"] for c in group}))
        spans = {tuple(c["range"]) for c in local}
        spans.update(
            tuple(obs["range"])
            for c in local
            for obs in c["possible_reads"]
            if obs["kind"]
            in {"assert", "historical_predicate", "field", "observer_call"}
            and obs["scope"] == c["scope"]
        )
        outside = {
            tuple(c["range"])
            for group in by_scope.values()
            if group is not local
            for c in group
        }
        lines = []
        for a, b in [*sorted(spans)[:6], *sorted(outside)[:1]]:
            code = _short(raw[a:b].decode(), 70)
            line = raw.count(b"\n", 0, a) + 1
            prefix = "outside this sequence " if (a, b) in outside else ""
            lines.append(f"{prefix}P{rank}.{side} L{line} {code}")
        yield _short(" | ".join(lines), 360)


def _argument_key(root, start, end):
    """Discard spacing between tokens, keeping literal contents and token boundaries."""
    node = root.descendant_for_byte_range(start, end)
    if node.has_error or (node.start_byte, node.end_byte) != (start, end):
        # An opaque macro argument or damaged syntax has no reliable token cut.
        return None
    stack = [node]
    tokens = []
    while stack:
        current = stack.pop()
        if current.type in {"comment", "line_comment", "block_comment"}:
            continue
        if not current.child_count or current.type in STRINGS:
            tokens.append((current.type, current.text))
        else:
            stack.extend(reversed(current.children))
    return tuple(tokens)


def _reuse_locations(pair, rel, sites, issue):
    """Show a concrete difference without implying that a call or read succeeded."""
    rank = pair["rank"]
    if "usage_basis" in rel:
        from .usage_closure import usage_sites

        selected = usage_sites(pair["A"], pair["B"], rel)
        for side, positions in selected.items():
            lines = pair[side]["text"].split("\n")
            for n in positions[:2]:
                yield f"P{rank}.{side} L{n} {_short(lines[n - 1], 160)}"
        return
    if not rel["common"]:
        return

    # Compare only occurrences of the shared operation. A slot missing on one
    # side and a slot explicitly set on both sides are different experiments.
    raw = {s: pair[s]["text"].encode() for s in "AB"}
    calls = {s: defaultdict(dict) for s in "AB"}
    for s in "AB":
        root = _parser(_grammar(pair[s]["path"])).parse(raw[s]).root_node
        for c in sites[s]:
            if c["api"] not in rel["common"]:
                continue
            args = tuple(
                (a["slot"], _argument_key(root, *a["range"]))
                for a in c["inputs"]
                if a["slot"] != "receiver"
            )
            if all(key is not None for _, key in args):
                calls[s][c["api"]].setdefault(args, c)

    shared = sorted(calls["A"].keys() & calls["B"].keys())
    score = evidence_relevance(issue, shared)
    candidates = {}
    for api in shared:
        a, b = (calls[s][api] for s in "AB")
        if a.keys() == b.keys():
            continue
        left = next((k for k in a if k not in b), next(iter(a)))
        right = next((k for k in b if k not in a), next(iter(b)))
        slots = sorted({slot for slot, _ in set(left) ^ set(right)})
        if not slots:
            continue
        candidates[api] = slots, a[left], b[right]
    if not candidates:
        return

    api = max(candidates, key=score)
    slots, left_call, right_call = candidates[api]
    # check(f(x)) vs check(f(y)) describes the same change twice. Unwrap
    # only if the entire changed slot on both sides is the same inner API.
    if len(slots) == 1:
        spans = [
            arg["range"]
            for c in (left_call, right_call)
            for arg in c["inputs"]
            if arg["slot"] == slots[0]
        ]
        for inner, (args, a, b) in candidates.items():
            if [a["range"], b["range"]] == spans and score(inner) == score(api):
                api, slots, left_call, right_call = inner, args, a, b
                break
    yield f"Argument difference at {api} ({', '.join(slots)}). Verify relevance:"
    for s, c in (("A", left_call), ("B", right_call)):
        start, end = c["range"]
        n = raw[s].count(b"\n", 0, start) + 1
        code = _short(raw[s][start:end].decode(), 150)
        suffix, _ = _possible_consumers(raw[s], c, distinct_reads=True)
        yield f"P{rank}.{s} L{n} {code}{suffix}"


def grounded_evidence(
    issue, choices, packages, match_relations, checks="", *, method="grounded_minimal"
):
    """Project a single current search directly into Grounded's planning inputs."""
    from .anchored_transfer import fixed_change
    from .grounded import edits

    pairs, changes, relations = [], {}, {}
    complements = []
    key = re.compile(r"""["'](\w+)["']\s*:""")
    requested_keys = set(key.findall(issue))
    for pick in choices:
        rank, identity = pick["rank"], pick["complete_identity"]
        a, b = packages[identity]
        matches = match_relations[identity]
        ids = pick["A"], pick["B"]
        if (a["id"], b["id"]) != ids or any(
            (m["relation"]["A"], m["relation"]["B"]) != ids for m in matches
        ):
            raise ValueError(f"Directed combination differs from P{rank}")
        fields = ("id", "kind", "name", "path", "text", "ranges")
        pair = {
            "rank": rank,
            "complete_identity": identity,
            "A": {k: a[k] for k in fields},
            "B": {k: b[k] for k in fields},
        }
        pairs.append(pair)
        change = fixed_change(pair, matches)
        if change and change not in changes.values():
            changes[str(rank)] = change

        lines = list(_matches(pair, pick, matches))
        # A named output field can be far from the call in a large declaration.
        for side in "AB":
            source = pair[side]
            if "declaration" in source["kind"] and requested_keys:
                found = set()
                for num, line in enumerate(source["text"].split("\n"), 1):
                    for name in key.findall(line):
                        if name in requested_keys and name not in found:
                            lines.append(f"P{rank}.{side} L{num} named field {name}")
                            found.add(name)
        for match in matches:
            if match["origin"] not in {
                "same_operation_and_source_connections",
                "condition_coverage",
            }:
                continue
            rel = match["relation"]
            programs = rel["operation_sites"]
            sites = {k: programs[pick[k]]["sites"] for k in "AB"}
            lines[:0] = _trace_locations(rank, pair, sites)
            if match["origin"] == "condition_coverage":
                if method in {"grounded_reuse", "grounded_suite"}:
                    lines.extend(_reuse_locations(pair, rel, sites, issue))
                    if "usage_basis" in rel:
                        complements.append(rank)
                continue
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
            relations[str(rank)] = "\n".join(lines)
    return {
        "cross": method,
        **({"complements": complements} if complements else {}),
        "pairs": pairs,
        "changes": changes,
        "relations": relations,
        "check_blocks": edits(history_blocks(checks)),
    }


def load_grounded_evidence(directory, issue, checks="", *, method="grounded_minimal"):
    """Read the selected rows and their source-bound matches from one search."""
    return grounded_evidence(
        issue,
        read_json(directory / "choices.json"),
        read_behavior_graph(directory / "packages.json.gz"),
        read_behavior_graph(directory / "match_relations.json.gz"),
        checks,
        method=method,
    )


def project(records, archive_case, directed, *, distinct_reads=False):
    """Replay archived contexts. Never enrich a scope-limited pair."""
    result = {}
    for rank, doc, pick, _, matches in records:
        if "input_scope" in doc:
            continue
        pair = archive_case["pairs"][str(rank)]
        if any(pair[k] != pick[k] for k in "AB"):
            raise ValueError(f"Contrast source differs from P{rank}")
        lines = list(_matches(doc, pick, matches))
        locations = _locations(
            rank,
            doc,
            pair,
            archive_case["programs"],
            directed.get(str(rank)),
            distinct_reads=distinct_reads,
        )
        _add_locations(lines, locations)
        links = static_hints(doc["code_connections"], [], [])
        if links:
            lines.append("Static clues: " + _short(" / ".join(links), 270))
        if lines:
            result[rank] = "\n".join(lines)
    return result


def operation_groups(records, archive_case):
    """Group source calls across ranked pairs by the upstream operation identity.

    Keep distinct examples of actual inputs and consumers. Sharing an operation
    invites a comparison but implies neither substitutability nor execution.
    """
    groups = defaultdict(dict)
    seen = set()
    for rank, doc, pick, _, _ in records:
        if "input_scope" in doc:
            continue
        for side in "AB":
            key = pick[side]
            if key in seen:
                continue
            seen.add(key)
            raw = doc[side]["text"].encode()
            for call in archive_case["programs"][key]["sites"]:
                start, end = call["range"]
                expression = raw[start:end].decode()
                if len(expression) > 360:
                    continue
                reads = []
                for read in call["possible_reads"]:
                    if read["kind"] not in {
                        "field",
                        "observer_call",
                        "consumer",
                        "assert",
                    }:
                        continue
                    a, b = read["range"]
                    if b - a <= 150 and (a, b) != (start, end):
                        reads.append(raw[a:b].decode())
                read = " / ".join(dict.fromkeys(reads))
                line = raw.count(b"\n", 0, start) + 1
                groups[call["api"]].setdefault(
                    (expression, read), f"P{rank}.{side} L{line}"
                )
    result = []
    for api, calls in groups.items():
        if len(calls) < 2:
            continue
        lines = []
        for (expr, read), tag in calls.items():
            row = f"{tag} {_short(expr, 240)}"
            if read:
                row += " ~> " + _short(read, 140)
            lines.append(row)
        result.append([api, lines])
    return result


def render_operations(groups, issue, budget=1500):
    """Mention two uses before spending context on more of the same operation."""
    score = evidence_relevance(issue, [line for _, lines in groups for line in lines])
    ordered = []
    for api, lines in groups:
        rows = sorted(lines, key=score, reverse=True)
        if score(rows[0]) > 0:
            ordered.append((api, rows))
    ordered.sort(key=lambda item: score(item[1][0]), reverse=True)
    selected = defaultdict(list)
    for offset in (0, 2, 3):
        for api, rows in ordered:
            addition = rows[:2] if offset == 0 else rows[offset : offset + 1]
            width = sum(len(r) + 1 for r in addition) + (0 if offset else len(api) + 1)
            if width <= budget and (not offset or api in selected):
                selected[api].extend(addition)
                budget -= width
    return "\n".join(api + "\n" + "\n".join(lines) for api, lines in selected.items())
