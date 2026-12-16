"""Rank observed scalar contrasts on the same declared Go classifier field."""

import json
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import PurePosixPath
from eviweave.blobs import BlobStore
from eviweave.go_fixture_bindings import _children, _nodes, _unwrap
from eviweave.material_behavior import original_coordinates
from eviweave.invocations import named_results
from eviweave.validation_programs import _SourcePool
from .duration_relation import (
    Source,
    assertion,
    direct_call,
    field,
    slot,
    spelling,
    struct_range,
    unpack_call,
)
from .go_fmt_output import render_outputs


def stdout_record(folder, runner):
    store = BlobStore(folder / "blobs")
    lines = []
    with (folder / "events.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            if row["execution"] == runner and row["kind"] == "stream_write" and row["descriptor"] == 1:
                data = store.read(row["data"])
                if not data.endswith(b"\n") or data.count(b"\n") != 1:
                    return []  # Cannot assign one complete runner write to one rendered row.
                try:
                    lines.append(data[:-1].decode())
                except UnicodeDecodeError:
                    return []  # The literal table contains decoded Go strings.
    return lines


def named_window(name, output):
    """Isolate one passing test in the runner's own verbose output."""
    starts = [(i, line.split()[-1]) for i, line in enumerate(output) if re.match(r"^=== RUN\s+\S+$", line)]
    ends = [(i, row) for i, line in enumerate(output) for row in named_results(line, "go")]
    if (len(starts) != 1 or starts[0][1] != name or len(ends) != 1
            or ends[0][1]["name"] != name or ends[0][1]["status"] != "passed"):
        return None
    start, end = starts[0][0] + 1, ends[0][0]
    return start + 1, output[start:end]


def imported_member(source, expr, package):
    if expr is None or expr.type != "selector_expression":
        return None
    owner = field(expr, "operand")
    if (owner.type == "identifier" and source.source_scope(owner)
            and source.imports.get(spelling(owner)) == package):
        return spelling(field(expr, "field"))
    return None


def trace_observations(source, printer, value, return_name, literals, output, first_line):
    """Bind source operands, then require their exact Go-rendered bytes on stdout."""
    function, args = unpack_call(printer)
    method = imported_member(source, function, "fmt")
    if method in {"Fprint", "Fprintln", "Fprintf"} and args and imported_member(source, args[0], "os") == "Stdout":
        method, args = "P" + method[2:], args[1:]
    if method not in {"Printf", "Print", "Println"}:
        return None
    fmt = None
    if method == "Printf":
        if not args or (fmt := source.string(args[0])) is None:
            return None
        args = args[1:]
    operands, raw_slots, class_slots, members = [], [], [], set()
    for index, node in enumerate(map(_unwrap, args)):
        literal = source.string(node)
        if node.type == "identifier" and source.bindings.key(spelling(node), node) == value:
            raw_slots.append(index)
        elif (member := slot(source, node, return_name)) is not None:
            class_slots.append(index)
            members.add(member)
        elif literal is None:
            return None
        operands.append(literal)
    if not raw_slots or len(members) != 1 or not literals:
        return None

    # Numeric tokens only propose class values. Width, base, signs, quoting,
    # indexing and separators are all checked by the real fmt implementation.
    numeric = set()
    for line in output:
        for token in re.findall(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[oO][0-7]+|0[bB][01]+|[0-9a-fA-F]+)", line):
            for base in (2, 8, 10, 16):
                try:
                    number = int(token, base)
                except ValueError:
                    continue
                if -(2**63) <= number < 2**63:
                    numeric.add(number)
    if not numeric:
        return None
    # A format can ignore a positional operand, truncate strings, or pad two
    # different strings to identical output. Require unique attribution among
    # the actual table rows and a change to the line under each operand control.
    def request(raw, number):
        values = operands.copy()
        for i in raw_slots:
            values[i] = raw
        for i in class_slots:
            values[i] = number
        return method, fmt, values

    candidates = [(raw, number) for raw in literals for number in sorted(numeric)]
    lines = {line.encode() for line in output}
    printed = render_outputs([request(*pair) for pair in candidates])
    matches = defaultdict(list)
    for pair, data in zip(candidates, printed, strict=True):
        line = data.removesuffix(b"\n")
        if data.endswith(b"\n") and line in lines and b"%!" not in line:
            matches[line].append(pair)
    unique = [(line, *pairs[0]) for line, pairs in matches.items() if len(pairs) == 1]
    if not unique:
        return None
    controls = render_outputs([req for _, raw, number in unique for req in
                               (request("?" + raw, number), request(raw, number ^ 1))])
    decoded = {line: (raw, number) for i, (line, raw, number) in enumerate(unique)
               if all(data.removesuffix(b"\n") != line for data in controls[2*i:2*i+2])}
    # A passing straight-line literal range prints every row once, in order.
    # Extra or substituted writes, including output inside a callee, cannot
    # silently contribute just the coincidentally matching subset.
    pairs = [decoded.get(line.encode()) for line in output]
    if any(pair is None for pair in pairs) or [pair[0] for pair in pairs] != list(literals):
        return None
    return members.pop(), {raw: {"value": number, "output_line": i}
                           for i, (raw, number) in enumerate(pairs, first_line)}


def passive_binding(statement, protected):
    """Local data bindings cannot skip iterations or call another writer."""
    if statement.type not in {"short_var_declaration", "assignment_statement"}:
        return False
    targets = _children(field(statement, "left"))
    if any(node.type != "identifier" or spelling(node) in protected for node in targets):
        return False
    if statement.type == "assignment_statement" and any(spelling(node) != "_" for node in targets):
        return False
    return not any(n.type in {"call_expression", "func_literal", "receive_statement"}
                   for n in _nodes(field(statement, "right")))


def probes(source, body, output):
    # A runner write identifies the process, not a PC. Only a named test
    # whose literal loop reaches both operations on every iteration can own it.
    if body.type != "function_declaration":
        return
    window = named_window(spelling(field(body, "name")), output)
    if window is None:
        return
    first_line, payload = window
    block = field(body, "body")
    statements = _children(block.named_children[0]) if block.named_children else []
    for loop in (node for node in statements if node.type == "for_statement"):
        if any(not passive_binding(stmt, ()) for stmt in statements if stmt != loop):
            continue
        clause = next((node for node in _children(loop) if node.type == "range_clause"), None)
        if clause is None or not any(node.type == ":=" for node in clause.children):
            continue
        table = field(clause, "right")
        loop_names = _children(field(clause, "left"))
        if table.type != "composite_literal" or len(loop_names) != 2 or loop_names[1].type != "identifier":
            continue
        kind = field(table, "type")
        if kind.type not in {"slice_type", "array_type", "implicit_length_array_type"}:
            continue
        value = source.bindings.key(spelling(loop_names[1]), loop_names[1], declaration=True)
        elements = [_unwrap(node) for node in _children(field(table, "body"))]
        rows = {source.string(node): node for node in elements}
        if None in rows or len(rows) != len(elements) or len(rows) != len(payload) or not rows:
            continue
        block = field(loop, "body")
        inside = _children(block.named_children[0]) if block.named_children else []
        # An extra call, including an unknown helper, callback, indirect writer
        # or defer, has no site-level trace. Treat it as a competing observer.
        for index, declaration in enumerate(inside):
            if declaration.type != "short_var_declaration":
                continue
            bound, rhs = (_children(field(declaration, side)) for side in ("left", "right"))
            if len(bound) != 1 or len(rhs) != 1 or bound[0].type != "identifier":
                continue
            api, argument = direct_call(source, rhs[0])
            if api is None or len(argument) != 1 or argument[0].type != "identifier" or source.bindings.key(spelling(argument[0]), argument[0]) != value:
                continue
            protected = {spelling(loop_names[1]), spelling(bound[0])}
            for observer in inside[index+1:]:
                if observer.type != "expression_statement":
                    continue
                if any(not passive_binding(stmt, protected) for stmt in inside if stmt not in (declaration, observer)):
                    continue
                printer = observer.named_children[0]
                observed = trace_observations(source, printer, value, bound[0], rows, payload, first_line)
                if observed is None:
                    continue
                member, results = observed
                literals = [{"raw": raw, "observed": decoded, "literal": source.receipt(rows[raw])}
                            for raw, decoded in results.items()]
                yield {"api": api, "member": member, "call": source.receipt(rhs[0]),
                       "observer": source.receipt(printer), "literals": literals}


def checked_domains(source, body):
    for loop in (node for node in _nodes(body) if node.type == "for_statement"):
        table = struct_range(loop)
        if table is None:
            continue
        row, records = table
        for call in _nodes(field(loop, "body")):
            check, arguments = assertion(source, call)
            if check not in {"Equal", "Equalf"} or len(arguments) < 3:
                continue
            expected, observed = arguments[1:3]
            want = slot(source, expected, row)
            if want is None or observed.type != "selector_expression":
                continue
            operation = field(observed, "operand")
            api, actual = direct_call(source, operation)
            value = slot(source, actual[0], row) if len(actual) == 1 else None
            if api is None or value is None or want == value:
                continue
            inputs = []
            for item in records:
                raw = source.string(item[value])
                if raw is not None:
                    inputs.append({"raw": raw, "literal": source.receipt(item[value]),
                                   "expected_class": source.receipt(item[want])})
            if inputs:
                yield {"api": api, "member": spelling(field(observed, "field")),
                       "call": source.receipt(operation), "observer": source.receipt(call), "inputs": inputs}


def local_edits(variants, references):
    """Rank a one-character edit by the distinct positions it reproduces at."""
    groups = defaultdict(list)
    for reference in references:
        before = reference["raw"]
        for variant in variants:
            after = variant["raw"]
            size = min(len(before), len(after))
            if abs(len(before) - len(after)) > 1 or before == after:
                continue
            start = next((i for i in range(size) if before[i] != after[i]), size)
            old_end = start + int(len(before) >= len(after))
            new_end = start + int(len(after) >= len(before))
            if before[old_end:] != after[new_end:]:
                continue
            old, new = before[start:old_end], after[start:new_end]
            groups[before, old, new, variant["observed"]["value"]].append((start, variant, reference))
    for (_, old, new, _), rows in groups.items():
        positions = sorted({start for start, _, _ in rows})
        for start, variant, reference in rows:
            yield variant, reference, {"offset": start, "removed": old, "inserted": new,
                                       "witness_positions": positions}


def class_links(programs, agents, pairs, sources, provenance):
    authority = {(row["path"], row["sha256"]): sid for sid, row in sources.items()}
    indices, by_path = defaultdict(list), defaultdict(list)
    for index, program in enumerate(programs):
        indices[program["source"]].append((index, program))
        by_path[program["path"]].append((index, program))
    qualified = {(pair["a"], pair["b"]): i for i, pair in enumerate(pairs)}
    links = defaultdict(list)
    for receipt, output in provenance:
        original = receipt["source"]
        if original not in indices:
            continue
        pkg = PurePosixPath(receipt["path"]).parent
        co_reads = {
            authority[path, row["sha256"]]: Source(authority[path, row["sha256"]], sources[authority[path, row["sha256"]]])
            for path, row in receipt["co_reads"].items()
            if PurePosixPath(path).parent == pkg and (path, row["sha256"]) in authority
        }
        source_pool = _SourcePool({sid: {"path": obj.path, "raw": obj.raw} for sid, obj in co_reads.items()})
        source_objects = dict(co_reads)
        for a, program in indices[original]:
            if a not in agents or original not in co_reads or program["name"] != receipt["name"]:
                continue
            source = co_reads[original]
            body = source.root.descendant_for_byte_range(program["body_range"][0], program["body_range"][1] - 1)
            for probe in probes(source, body, output):
                declarations = [other.receipt(other.functions[probe["api"]]) for other in co_reads.values()
                                if other.package == source.package and probe["api"] in other.functions]
                if len(declarations) != 1:
                    continue
                for sid, other in co_reads.items():
                    if sid == original or other.package != source.package:
                        continue
                    for b, donor in by_path[other.path]:
                        if (a, b) not in qualified:
                            continue
                        declaration = other.functions.get(donor["name"])
                        if declaration is None:
                            continue
                        ranges, unknown = source_pool.closure(sid, declaration.start_byte, declaration.end_byte)
                        closed = b"\n".join(other.raw[begin:end] for begin, end in ranges)
                        if unknown or closed != donor["text"].encode():
                            continue
                        donor_source = donor["source"]
                        if donor_source not in source_objects:
                            source_objects[donor_source] = Source(donor_source, sources[donor_source])
                        actual = source_objects[donor_source]
                        donor_body = actual.root.descendant_for_byte_range(donor["body_range"][0], donor["body_range"][1] - 1)
                        for control in checked_domains(actual, donor_body):
                            if (probe["api"], probe["member"]) != (control["api"], control["member"]):
                                continue
                            edits = list(local_edits(probe["literals"], control["inputs"]))
                            support = max((len(edit["witness_positions"]) for _, _, edit in edits), default=0)
                            for variant, raw, edit in edits:
                                if len(edit["witness_positions"]) == support:
                                    links[qualified[a, b]].append({"api": probe["api"], "member": probe["member"],
                                        "classifier": declarations[0], "probe": probe["call"],
                                        "control": control["call"], "observed": probe["observer"],
                                        "assertion": control["observer"], "variant": variant, "reference": raw,
                                        "edit": edit, "control_compiled_declaration": other.receipt(declaration),
                                        "control_closed_text_sha256": sha256(closed).hexdigest(),
                                        "action": receipt["action"], "runner": receipt["runner"]})
    return dict(links)


def ranking_relations(programs, pairs, projection, links):
    result = defaultdict(list)
    for index, rows in links.items():
        pair = pairs[index]
        for link in rows:
            roots = []
            for side, kind in (("a", "probe"), ("b", "control")):
                endpoint = pair[side]
                targets = set()
                for name in pair["common"]:
                    for row in projection["programs"][endpoint].get(name, ()):
                        for span in row["receipt"]["operation_ranges"]:
                            location = original_coordinates(programs[endpoint]["ranges"], span)
                            if (location["status"] == "one_original_interval"
                                    and tuple(location["source_ranges"][0]) == tuple(link[kind]["range"])):
                                targets.update(row["targets"])
                roots.append(targets)
            edit = link["edit"]
            atom = ("classified_literal_edit", link["member"], link["reference"]["raw"],
                    edit["offset"], edit["removed"], edit["inserted"])
            for target in sorted(roots[0] & roots[1], key=repr):
                result[index].append({"target": target, "port": "result", "atom": atom, "receipt": link})
    return dict(result)
