"""Nominate a consumed input and an observer of the same line-reading stream port."""

import ast
import re
from bisect import bisect_right
from collections import defaultdict
from itertools import pairwise

# This branch consumes Python file-consumer receipts. Both the public issue and
# the source parser must identify a landmark as a comment head or quoted value.
MARKER = re.compile(r"#[ \t]*([\w]+(?:[-.][\w]+)*)")
QUOTED = re.compile(r"""([`"'])([\w]+(?:[-.][\w]+)*)\1""")


def _offsets(raw):
    return [0, *(m.end() for m in re.finditer(b"\n", raw))]


def _line_read(slot):
    """Bind a line operation to the actual stream read in the submitted callable."""
    function = slot["stream_callable"]
    raw = function["text"].encode()
    content = raw.lstrip(b" \t")
    offsets = _offsets(content)
    origin = function["range"][0] + len(raw) - len(content)

    def span(node):
        return (
            origin + offsets[node.lineno - 1] + node.col_offset,
            origin + offsets[node.end_lineno - 1] + node.end_col_offset,
        )

    reads = {tuple(r["range"]) for r in slot["stream_reader"]}
    body = ast.parse(content.decode()).body[0]
    for node in ast.walk(body):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if (
            node.func.attr == "splitlines"
            and isinstance(node.func.value, ast.Call)
            and span(node.func.value) in reads
        ):
            return {"source": function["source"], "range": list(span(node))}

    # Two consecutive statements in the same block establish a reaching
    # definition without assuming aliases or possible effects of intervening code.
    for node in ast.walk(body):
        for _, block in ast.iter_fields(node):
            if not isinstance(block, list):
                continue
            for read, use in pairwise(block):
                if not (
                    isinstance(read, ast.Assign)
                    and isinstance(read.value, ast.Call)
                    and len(read.targets) == 1
                    and isinstance(read.targets[0], ast.Name)
                    and span(read.value) in reads
                ):
                    continue
                value = (
                    use.value
                    if isinstance(use, (ast.Assign, ast.Return, ast.Expr))
                    else None
                )
                if (
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Attribute)
                    and value.func.attr == "splitlines"
                    and isinstance(value.func.value, ast.Name)
                    and value.func.value.id == read.targets[0].id
                ):
                    return {"source": function["source"], "range": list(span(value))}
    return None


def _layout(receipt, markers, quoted):
    """Locate public comment heads and quoted values relative to multiline statements."""
    raw = receipt["payload"]["text"].encode()
    starts = _offsets(raw)
    landmarks, statements = [], []
    for item in receipt["input_fact_sources"]:
        fact = item["fact"]
        if fact[0] != "ast_shape":
            continue
        kind, children = fact[1:]
        if kind in {"comment", "string_content"}:
            for piece in item["receipts"]:
                start, end = piece["program_text_range"]
                token = raw[start:end].decode()
                if kind == "string_content":
                    if token in quoted:
                        landmarks.append((start, end, kind, token, ""))
                    continue
                head = MARKER.match(token)
                if head and head[1].casefold() in markers:
                    landmarks.append(
                        (
                            start,
                            end,
                            kind,
                            head[1].casefold(),
                            token[head.end() :].strip(),
                        )
                    )
        elif kind.endswith("_statement") and all(
            child != "block" for _, child in children
        ):
            statements.extend(tuple(p["program_text_range"]) for p in item["receipts"])

    locations = []
    for start, end in statements:
        begin_line, end_line = (
            bisect_right(starts, start),
            bisect_right(starts, end - 1),
        )
        if begin_line == end_line:
            continue
        for left, right, kind, marker, argument in landmarks:
            marker_line = bisect_right(starts, left)
            if start < left < end:
                side, distance = "inside", marker_line - begin_line
            elif right <= start and not raw[right:start].strip():
                side, distance = "before", begin_line - marker_line
            elif end <= left and not raw[end:left].strip():
                side, distance = "after", marker_line - end_line
            else:
                continue
            locations.append(
                {
                    "marker": marker,
                    "marker_kind": kind,
                    "argument": argument,
                    "relation": side,
                    "statement_range": [start, end],
                    "marker_range": [left, right],
                    "line_distance": distance,
                    "end_column": end - starts[end_line - 1],
                    "marker_column": left - starts[marker_line - 1],
                }
            )
    return locations


def _relations(positions):
    return frozenset(
        (
            p["marker_kind"],
            p["relation"],
            p["line_distance"],
            p["marker_column"] - p["end_column"],
        )
        for p in positions
    )


def _reference(piece):
    return {"source": piece["source"], "range": piece["range"]}


def _observations(receipt):
    return [
        {"site": _reference(o["call"]), "kind": o["kind"], "fields": o["result_fields"]}
        for o in receipt["observation_sources"]
    ]


def consumed_input_positions(inventory, consumers, issue):
    """Return one A+B offer per input-position and observation relation.

    Both payloads written and consumed in a test, and historical file reads
    explicitly bound to argv, can supply the input. A reader and an observer
    must have the same canonical API and stream slot. Either endpoint can
    supply the Agent evidence when the opposite endpoint is a repository test.
    """
    markers = {marker.casefold() for marker in MARKER.findall(issue)}
    quoted = {m[2] for m in QUOTED.finditer(issue)}
    if not (markers or quoted):
        return []
    donors, hosts = defaultdict(list), defaultdict(list)
    line_reads, layouts = {}, {}
    for program, operations in zip(
        inventory, consumers["projection"]["programs"], strict=True
    ):
        seen = set()
        for api, rows in operations.items():
            for row in rows:
                receipt = row["receipt"]
                slot = receipt["canonical_stream_slot"]
                key = api, slot["slot"]
                if key not in line_reads:
                    line_reads[key] = _line_read(slot)
                if not line_reads[key]:
                    continue
                if receipt["observation_sources"]:
                    hosts[key].append((program, receipt))
                payload, incoming = receipt["payload"], receipt["consumer_input"]
                if payload is None or receipt["input_structure_status"] != "parsed":
                    continue
                if incoming["kind"] == "observed_file_version_read":
                    if not any(
                        b["argument_bindings"] for b in incoming["input_bindings"]
                    ):
                        continue
                elif incoming["kind"] != "bound_receiver_protocol":
                    continue
                if (key, payload["text"]) in seen:
                    continue
                seen.add((key, payload["text"]))
                positions = _layout(receipt, markers, quoted)
                if positions:
                    layouts[program["id"], key, payload["text"]] = _relations(positions)
                    donors[key].append((program, receipt, positions))

    pairs = {}
    for key, inputs in donors.items():
        for donor, consumed, positions in inputs:
            for host, driver in hosts[key]:
                if donor["id"] == host["id"] or not (
                    donor["agent_eligible"] or host["agent_eligible"]
                ):
                    continue
                own = driver["payload"]
                relations = layouts[donor["id"], key, consumed["payload"]["text"]]
                if own and (
                    own["text"] == consumed["payload"]["text"]
                    or relations
                    <= layouts.get((host["id"], key, own["text"]), frozenset())
                ):
                    continue
                a, b = (host, donor) if host["agent_eligible"] else (donor, host)
                obs_fields = {
                    (root, tuple(path))
                    for obs in driver["observation_sources"]
                    for root, path in obs["result_fields"]
                }
                group = (key, tuple(sorted(relations)), tuple(sorted(obs_fields)))
                size = sum(
                    p["body_range"][1] - p["body_range"][0] for p in (host, donor)
                )
                rank = size, a["id"], b["id"]
                if group in pairs and pairs[group][0] <= rank:
                    continue
                source = consumed["consumer_input"]
                if source["kind"] == "observed_file_version_read":
                    binding = {
                        "execution": source["execution"],
                        "file": consumed["payload"]["source"],
                        "sha256": consumed["payload"]["sha256"],
                        "arguments": [
                            a
                            for b in source["input_bindings"]
                            for a in b["argument_bindings"]
                        ],
                        "reads": [
                            event
                            for b in source["input_bindings"]
                            for event in b["read_events"]
                        ],
                        "coordinates": "original_input_utf8",
                    }
                else:
                    binding = {
                        "writer": _reference(consumed["payload"]["writer"]),
                        "literal": _reference(consumed["payload"]["literal"]),
                        "coordinates": "decoded_literal_utf8",
                    }
                pairs[group] = (
                    rank,
                    {
                        "kind": "consumed_input_positions",
                        "A": a["id"],
                        "B": b["id"],
                        "input": donor["id"],
                        "observer": host["id"],
                        "api": key[0],
                        "slot": key[1],
                        "line_read": line_reads[key],
                        "binding": binding,
                        "positions": positions,
                        "observations": _observations(driver),
                        "relation_group": group,
                    },
                )
    return [row for _, row in pairs.values()]
