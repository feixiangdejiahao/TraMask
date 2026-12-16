"""Align recorded stdout with literal output calls in the same source version.

A match describes the rendering of the entire argument list. It cannot
establish a branch trace, a runtime type or the value of one operand.
"""

import json
from collections import defaultdict
from itertools import islice
from pathlib import Path

from .anchors import _parser
from .blobs import BlobStore
from .event_flow import _bindings, _origin
from .regions import _decode_literal


def _writes(trace, windows):
    """Read one action once, skipping gaps between the requested windows."""
    store = BlobStore(trace / "blobs")
    chunks = {proc: [] for proc in windows}
    spans = [(p, p) for p in windows]
    spans.extend((w["first"], w["last"]) for w in windows.values())
    pids = {}
    offset = 0
    with (trace / "events.jsonl").open("rb") as events:
        for start, end in sorted(spans):
            if end < offset:
                continue
            lines = islice(events, max(0, start - offset), end - offset + 1)
            for row in map(json.loads, lines):
                proc = row["execution"]
                if proc not in windows:
                    continue
                if row["kind"] == "exec":
                    pids[proc] = row["pid"]
                # Forked children share the execution id until their next exec.
                elif (
                    row["kind"] == "stream_write"
                    and row["descriptor"] == 1
                    and row["pid"] == pids[proc]
                    and windows[proc]["first"] <= row["id"] <= windows[proc]["last"]
                ):
                    chunks[proc].append(store.read(row["data"]))
            offset = end + 1
    return chunks


def _labels(program):
    raw = program["text"].encode()
    suffix = Path(program["path"]).suffix
    root = _parser(suffix).parse(raw).root_node
    if root.has_error:
        return None
    outputs = {b"print", b"builtins.print"} if suffix == ".py" else {b"console.log"}
    bindings, writes = _bindings(root)
    labels = []
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(node.named_children)
        if node.type not in {"call", "call_expression"}:
            continue
        fn = _origin(node.child_by_field_name("function"), bindings)
        if fn.text not in outputs:
            continue
        args = [
            a
            for a in node.child_by_field_name("arguments").named_children
            if a.type != "comment"
        ]
        if not args or args[0].type not in {"string", "template_string"}:
            continue
        text, _, _, reason = _decode_literal(raw, args[0], suffix)
        if reason or not text.strip() or b"\n" in text:
            continue
        label = text.decode()
        # A custom separator, a replacement logger or a single literal can
        # compete for the prefix without providing an attributable value.
        rebound = any(
            pos <= fn.start_byte < end
            and (name == fn.text or fn.text.startswith(name + b"."))
            for pos, name, end in writes
        )
        expression = None
        if (
            len(args) > 1
            and not rebound
            and not any(a.type == "keyword_argument" for a in args)
            and not (fn.text == b"console.log" and "%" in label)
        ):
            expression = ", ".join(a.text.decode() for a in args[1:])
        labels.append(
            {
                "label": label,
                "source_line": node.start_point.row + 1,
                "call_range": [node.start_byte, node.end_byte],
                "expression": expression,
                "arguments": len(args) - 1,
            }
        )
    return labels


def _records(chunks, python):
    """Keep newlines inside one value. Never match a continuation as a label.

    Unbuffered Python writes the terminator separately. A buffered Python
    write containing several lines has no reliable call boundary. Node's
    console.log normally writes its complete rendering including the newline.
    """
    pending = bytearray()
    first = 1
    for chunk in chunks:
        split = bool(pending)
        pending.extend(chunk)
        if not chunk.endswith(b"\n") or (python and split and chunk != b"\n"):
            continue
        count = pending.count(b"\n")
        if python and chunk != b"\n" and count > 1:
            yield first, None, "ambiguous_buffered_output"
        else:
            yield first, pending[:-1], None
        first += count
        pending.clear()
    if pending:
        yield first, None, "unterminated_output"


def _align(record, labels, chunks, python):
    matches = record["observations"]
    unresolved = record["unresolved"]
    for number, text, reason in _records(chunks, python):
        if reason:
            unresolved.append({"output_line": number, "reason": reason})
            continue
        try:
            text = text.decode()
        except UnicodeDecodeError:
            unresolved.append({"output_line": number, "reason": "non_utf8_stdout"})
            continue
        owners = [
            site
            for site in labels
            if text == site["label"] or text.startswith(site["label"] + " ")
        ]
        if not owners:
            continue
        if len(owners) > 1:
            unresolved.append(
                {
                    "output_line": number,
                    "reason": "ambiguous_label",
                    "calls": [s["call_range"] for s in owners],
                }
            )
            continue
        site = owners[0]
        if site["expression"] is None or text == site["label"]:
            continue
        matches.append(
            dict(site, output_line=number, value_text=text[len(site["label"]) + 1 :])
        )
    if not matches:
        record["reason"] = (
            unresolved[0]["reason"]
            if unresolved and unresolved[0]["reason"] != "ambiguous_label"
            else "no_unique_label_match"
        )


def script_observations(manifest, observed, programs, *, indices=None):
    """Read only selected script executions. Keep their original order and exits."""
    calls = manifest.parent.parent / "runtime" / "calls"
    records = {}
    pending = defaultdict(list)
    selected = observed if indices is None else (i for i in indices if i in observed)
    for index in selected:
        runs = [r for r in observed[index]["runs"] if r["scope"] == "script"]
        if not runs:
            continue
        program = programs[index]
        labels = _labels(program)
        records[index] = []
        for run in runs:
            window = run["stdout"]
            record = {
                "ref": run["ref"],
                "exit": run["exit"],
                "output_bytes": window["bytes"] if window else 0,
                "observations": [],
                "unresolved": [],
                "reason": None,
            }
            records[index].append(record)
            if window is None:
                record["reason"] = "no_stdout"
            elif labels is None:
                record["reason"] = "source_parse_error"
            elif not labels:
                record["reason"] = "no_literal_label"
            else:
                action, number = run["ref"].split(":")
                pending[action].append(
                    (
                        int(number),
                        window,
                        record,
                        labels,
                        program["path"].endswith(".py"),
                    )
                )
    for action, group in pending.items():
        chunks = _writes(calls / action / "trace", {p: w for p, w, *_ in group})
        for proc, _, record, labels, python in group:
            _align(record, labels, chunks[proc], python)
    return records
