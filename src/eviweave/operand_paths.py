"""Transport a witnessed difference to an independent use of the same port.

A cell factors a call into an input and its surrounding context. An edit is
supported by an observed alternative at the same port. Opaque
regions also need paired observations in one context. Its destination needs a read,
a compatible input role and an unobserved combination. A context can be an
argument list, a region inside an input string, or the prefix of an execution.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from itertools import chain

from .anchors import STRINGS
from .behavior_paths import (
    Contrast,
    Edit,
    direct_paths,
    native_whole_result,
    position,
    unchanged_at,
)
from .consumption import Consumption
from .directed_index import _grammar
from .event_flow import _block, _origin
from .observation_search import JointConditions
from .port_edits import _ports, _read, _receiver
from .program_bindings import JavaScriptBindings
from .program_ranking import _terms
from .program_source_facts import SourceFacts
from .regions import _decode_literal
from .source_parameter_relations import _nodes


def _scalar(root, raw, language, p):
    node = root.named_descendant_for_byte_range(*p.span)
    if p.field:
        if node.type == "pair":
            # A dynamic overwrite or duplicate key defeats the intervention.
            names = [
                n.child_by_field_name("key")
                for n in node.parent.named_children
                if n.type != "comment"
            ]
            if any(
                n is None or n.type not in ("property_identifier", "string")
                for n in names
            ):
                return
            if len({n.text.strip(b"'\"") for n in names}) != len(names):
                return
        node = SourceFacts._unwrap(node.child_by_field_name("value"))
    if node is None or node.has_error or node.type == "identifier":
        return
    if node.type in STRINGS:
        text, _, _, reason = _decode_literal(raw, node, language)
        if reason is not None:
            return
        value = ("string", text)
    else:
        value = p.value
    return node, value


@dataclass(frozen=True)
class Cell:
    at: tuple
    port: tuple
    context: tuple
    content: str
    left: str
    right: str
    value: tuple

    def insert(self, value):
        return self.left + value + self.right


def _regions(text):
    """Delimited regions indexed by delimiter and depth, with no grammar vocabulary."""
    stack = []
    closing = {"(": ")", "[": "]", "{": "}"}
    groups = []
    for j, ch in enumerate(text):
        if ch in "'\"`":
            return
        if ch in closing:
            stack.append((ch, j))
        elif ch in closing.values():
            if not stack or closing[stack[-1][0]] != ch:
                return
            opened, k = stack.pop()
            if text[k + 1 : j].strip():
                groups.append((opened, len(stack), k + 1, j))
    if not stack:
        yield from groups


def _cells(index):
    for at, site in index.calls.items():
        raw = index.raw[at[0]]
        operands = index.operands(at)
        for p in _ports(raw, site):
            if p.value[0] == "call":
                continue
            label = at[0]
            if any(
                lo <= p.span[0] and p.span[1] <= hi
                for v in site["providers"]
                for _, lo, hi in v["operation_ranges"]
            ):
                continue
            language = _grammar(index.programs[index.ids[label]]["path"])
            scalar = _scalar(index.roots[label], raw, language, p)
            if scalar is None:
                continue
            node, value = scalar
            slot = p.slot
            rest = tuple(
                (k, v) for k, v in operands.items() if k.startswith("arg") and k != slot
            )
            a, b = site["range"]
            lo, hi = node.start_byte, node.end_byte
            term = raw[lo:hi].decode()
            left, right = raw[a:lo].decode(), raw[hi:b].decode()
            yield Cell(at, p.key, (rest, left, right), term, left, right, value)
            if p.value[0] != "string" or p.field:
                continue
            for opening, depth, start, end in _regions(term[1:-1]):
                start += 1
                end += 1
                yield Cell(
                    at,
                    (*p.key, opening, depth),
                    (*rest, term[:start], term[end:]),
                    term[start:end],
                    left + term[:start],
                    term[end:] + right,
                    _tokens(term[start:end]),
                )


def _observer(index, host, peers):
    """Only extend a read along a path whose parent the host already inspects."""
    paths = direct_paths(index, host)
    fields = ", ".join(sorted(paths))
    support = ()
    if paths:
        # Require the same parent object, never prefer an unrelated long path.
        parents = {p.rsplit(".", 1)[0] for p in paths if "." in p.rsplit(".", 1)[0]}
        for other in peers:
            if other[0] == host[0]:
                continue
            peers_reads = direct_paths(index, other)
            normalized = {
                re.sub(r"^[\w$]+", paths[0].split(".")[0], p) for p in peers_reads
            }
            if not set(paths) <= normalized:
                continue
            extra = sorted(
                p
                for p in normalized - set(paths)
                if any(p.startswith(parent + ".") for parent in parents)
            )
            if extra:
                fields += f" and {', '.join(extra)} from {other[0]}"
                paths = (*paths, *extra)
                support = (other,)
                break
    return fields, support, paths


def _tokens(s):
    return tuple(re.findall(r"\w+|[^\s\w]", s))


def _anchor(before, after):
    """Locate a single token edit by the immediately surrounding operands.

    An opaque literal provides no grammar. Two separated changes do not
    license moving a single feature. Require an unchanged neighbour and
    hold the boundary fixed if the change touches the start or end.
    """
    left = 0
    n = min(len(before), len(after))
    while left < n and before[left] == after[left]:
        left += 1
    right = 0
    while right < n - left and before[-right - 1] == after[-right - 1]:
        right += 1
    if not left and not right:
        return
    old = before[left : len(before) - right]
    new = after[left : len(after) - right]
    if set(old).intersection(new):
        return
    return (
        before[left - 1 : left] if left else (),
        old,
        before[len(before) - right : len(before) - right + 1],
    )


def _applies(tokens, anchor):
    left, old, right = anchor
    pattern = left + old + right
    if not left:
        return tokens[: len(pattern)] == pattern
    if not right:
        return tokens[-len(pattern) :] == pattern
    return (
        sum(
            tokens[j : j + len(pattern)] == pattern
            for j in range(len(tokens) - len(pattern) + 1)
        )
        == 1
    )


def _retained_inputs(index, cell):
    """Fixed operands with exactly one hole, including siblings in a record."""
    site = index.calls[cell.at]
    start = site["range"][0] + len(cell.left.encode())
    stop = start + len(cell.content.encode())

    def tokens(node):
        if (node.start_byte, node.end_byte) == (start, stop):
            yield None
        elif node.type in STRINGS and node.start_byte < start < stop < node.end_byte:
            # A region edit preserves both surrounding pieces of this literal.
            yield (
                node.text[: start - node.start_byte],
                node.text[stop - node.start_byte :],
            )
        elif not node.child_count or node.type in STRINGS:
            yield node.text
        else:
            for child in node.children:
                if child.type != "comment":
                    yield from tokens(child)

    def retained(slot):
        _, value = index.origin(cell.at, slot)
        if slot == "receiver" and value.type == "identifier":
            # Mere renaming supplies no evidence of a different setup.
            return ()
        return tuple(tokens(value))

    return tuple((arg["slot"], retained(arg["slot"])) for arg in site["inputs"])


def _projections(fields):
    return frozenset(re.sub(r"^[^.\[]+", "", f) for f in fields)


def _variations(index, values):
    """Look up the missing corner. Compare every context at the same
    port but do not allow just renaming a receiver to license a transfer.
    """
    api, _slot, field, *region = values[0].port
    if not region and not (
        (_terms(api.rsplit(".", 1)[-1]) | _terms(field)) & index.request
    ):
        return
    contexts = defaultdict(lambda: defaultdict(dict))
    for c in values:
        # Both sides of an opaque region edit must occur in the same use.
        context = (c.context, c.at[0]) if region else c.context
        contexts[context][c.value].setdefault(c.at[0], c)
    changes = defaultdict(list)
    for group in contexts.values():
        if len(group) < 2:
            continue
        for x, bases in group.items():
            for y, alternatives in group.items():
                if x == y:
                    continue
                if region:
                    # A free-text input is opaque. Only transfer witnessed
                    # alternatives in a delimited region with a shared anchor.
                    anchor = _anchor(x, y)
                    if not anchor:
                        continue
                    if (
                        index.request
                        and not _terms(" ".join(sum(anchor, ()))) & index.request
                    ):
                        continue
                    changes[anchor].append((bases, alternatives))
                else:
                    changes[x].append((bases, alternatives))
    if not changes:
        return
    # An isolated alternative cannot settle the whole experiment. One prior
    # call must preserve the other inputs and observe every required field.
    table = JointConditions(index)
    contexts_by_site = {
        c: (_retained_inputs(index, c), index.reverse.held(c.at, c.port[1]))
        for c in values
    }
    for c, fixed in contexts_by_site.items():
        if c.at not in index.reverse.paths or not (paths := direct_paths(index, c.at)):
            continue
        fields, observer, required = (
            _observer(index, c.at, index.by_api[api])
            if region
            else (", ".join(sorted(paths)), (), paths)
        )
        table.observe(
            c.at,
            fixed,
            c.value,
            (c, fields, observer),
            _projections(paths),
            required=_projections(required),
        )

    def alternatives(row):
        c, _, _ = row.evidence
        label = c.at[0]
        if not index.events[c.at]["read"] or not _read(
            index.raw[label], index.calls[c.at], index.request
        ):
            return
        if region:
            tokens = _tokens(c.content)
            matches = (k for k in changes if _applies(tokens, k))
        else:
            matches = [c.value]
        for k in matches:
            for bases, alternatives in changes[k]:
                for donor, other in alternatives.items():
                    if donor == label:
                        continue
                    base = (
                        bases.get(donor)
                        or bases.get(label)
                        or next(iter(bases.values()))
                    )
                    if region and base.value == c.value:
                        continue
                    # An observation gap elsewhere does not by itself make
                    # two identical inputs a transferable variation.
                    if row.fixed[0] == contexts_by_site[other][0]:
                        continue
                    yield other.at, other.value, (base, other)

    for (c, fields, observer), (base, other) in table.gaps(alternatives):
        support = (base.at,) if base.at[0] not in (c.at[0], other.at[0]) else ()
        yield c, base, other, support, fields, observer, False


def _whole_result(index, at):
    """Trace one complete value to its first read, including a literal log prefix."""
    label = at[0]
    if index.roots[label].type == "source_file":
        return native_whole_result(index, at)
    site = index.calls[at]
    span = index.events[at]["read"]
    if not span:
        return False
    locate = index.roots[label].named_descendant_for_byte_range
    call = locate(*site["range"])
    read = locate(*span)
    args = read.child_by_field_name("arguments")
    if not args:
        return False
    for arg in args.named_children:
        if arg.type == "comment":
            continue
        arg = _origin(arg, index.definitions[label])
        if arg.type in {"binary_expression", "binary_operator"}:
            op = arg.child_by_field_name("operator")
            if not op or op.text != b"+":
                continue
            a, b = arg.child_by_field_name("left"), arg.child_by_field_name("right")
            if a.type in STRINGS:
                arg = b
            elif b.type in STRINGS:
                arg = a
        if _origin(arg, index.definitions[label]) == call:
            return True
    return False


def _adapter_bindings(index, label):
    """Named functions are hoisted and need not be callable inputs in the trace."""
    root = index.roots[label]
    bindings = JavaScriptBindings(index.raw[label], root)
    definitions = defaultdict(list)
    for node in _nodes(root):
        if node.type == "function_declaration":
            name = node.child_by_field_name("name")
            if name:
                definitions[bindings.key(name.text.decode(), node.parent)].append(node)
    return bindings, definitions


def _forwarded_port(index, c, path, adapters):
    """Match the effective option and other operands of a one-call adapter."""
    label = c.at[0]
    api, slot, _ = c.port
    root = index.roots[label]
    fixed = _retained_inputs(index, c)
    direct = (api, slot, path), fixed
    if root.type != "program":
        return direct
    locate = root.named_descendant_for_byte_range
    if "callable" in index.operands(c.at):
        _, fn = index.origin(c.at, "callable")
    else:
        fn = locate(*index.calls[c.at]["range"]).child_by_field_name("function")
        if not fn or fn.type != "identifier":
            return direct
    if fn.type == "identifier":
        bindings, declarations = adapters(label)
        name = fn.text.decode()
        if not bindings.bound(name, fn):
            return direct
        found = declarations[bindings.key(name, fn)]
        if len(found) != 1:
            return
        fn = found[0]
    if fn.type not in {"arrow_function", "function_declaration", "function_expression"}:
        return
    params = fn.child_by_field_name("parameters")
    body = fn.child_by_field_name("body")
    if not params or not body:
        return
    if body.type == "statement_block":
        statements = [n for n in body.named_children if n.type != "comment"]
        if len(statements) != 1 or statements[0].type != "return_statement":
            return
        body = SourceFacts._unwrap(statements[0].named_child(0))
    if not body or body.type != "call_expression":
        return
    inner = index.location.get((label, (body.start_byte, body.end_byte)))
    if inner is None:
        return
    formals = {}
    for arg in params.named_children:
        if arg.type == "comment":
            continue
        param = arg.child_by_field_name("pattern") or arg
        if param.type != "identifier" or param.text in formals:
            return
        formals[param.text] = f"arg{len(formals)}"
    sink = index.calls[inner]
    inputs = dict(fixed)
    destinations, retained = [], []
    for inp in sink["inputs"]:
        dest = inp["slot"]
        if not dest.startswith("arg"):
            continue
        arg = locate(*inp["range"])
        source = formals.get(arg.text) if arg.type == "identifier" else None
        if arg.type == "object":
            for member in arg.named_children:
                if member.type == "comment":
                    continue
                if member.type == "spread_element":
                    source = formals.get(member.named_children[-1].text)
                    continue
                key = member.child_by_field_name("key") or member
                if (
                    key.type
                    not in {
                        "property_identifier",
                        "shorthand_property_identifier",
                        "string",
                    }
                    or b"\\" in key.text
                    or key.text.strip(b"'\"") == path[0]
                ):
                    source = None
            if source != slot:
                continue
        if source == slot:
            destinations.append((sink["api"], dest, path))
        elif source in inputs:
            # Only an independently forwarded operand distinguishes contexts.
            # Adapter parameter names and discarded arguments have no effect.
            retained.append((dest, inputs[source]))
    if len(destinations) == 1 and retained:
        return destinations[0], (*retained, (destinations[0][1], inputs[slot]))


def _field_variations(index, values, adapters):
    """Move a concrete option to a different, observed input, with one hole.

    A donor licenses a value, not its other arguments. Require the same nested
    position and a complete result use. Suppress only a joint observation.
    """
    groups = defaultdict(list)
    for c in values:
        # Even an adapter must forward a second actual argument to distinguish
        # contexts. Check this before tokenizing the entire enclosing record.
        if not any(
            arg["slot"].startswith("arg") and arg["slot"] != c.port[1]
            for arg in index.calls[c.at]["inputs"]
        ):
            continue
        path = _field_path(index, c)
        if not path or not (_terms(c.port[2]) & index.request):
            continue
        projection = _forwarded_port(index, c, path, adapters)
        if projection is None:
            continue
        port, fixed = projection
        groups[port].append((c, fixed, _whole_result(index, c.at)))
    for group in groups.values():
        table = JointConditions(index)
        for c, fixed, read in group:
            if read:
                # The adapter has already resolved the effective destination
                # arguments. Its local formal names are not additional inputs.
                table.observe(c.at, (fixed, index.reverse.history(c.at)), c.value, c)

        def changes(row, peers=group):
            seen = set()
            for other, context, _ in peers:
                if other.at[0] == row.at[0] or other.value in seen:
                    continue
                if context != row.fixed[0] and row.value[0] == other.value[0]:
                    seen.add(other.value)
                    yield other.at, other.value, other

        for c, other in table.gaps(changes):
            yield c, c, other, (), "the complete return value", (), True


def _declared_members(index, host, path, siblings):
    """Match the local record schema carried by a second argument.

    Only direct annotations count. Keep unexpected keys and anonymous records
    as ordinary sibling evidence, without inferring field membership.
    """
    label = host.at[0]
    declarations = index.declarations(label)
    for slot, argument in host.context[0]:
        name = argument.encode()
        for component in path:
            decl = declarations.get(name)
            if (
                not decl
                or decl.type != "class_definition"
                or decl.end_byte > index.calls[host.at]["range"][0]
            ):
                break
            declared = {}
            for stmt in decl.child_by_field_name("body").named_children:
                if stmt.type != "expression_statement":
                    continue
                assignment = stmt.named_child(0)
                if assignment and (
                    annotation := assignment.child_by_field_name("type")
                ):
                    field = assignment.child_by_field_name("left")
                    if field and field.type == "identifier":
                        declared[field.text] = annotation.text
            if component not in declared:
                break
            name = declared[component]
        else:
            if all(k.encode() in declared for k in siblings):
                yield ("declared_members", slot, argument, name.decode())


def _conditions(index, host, donor):
    """Observable coordinates held apart by the old inputs.

    Record a fixed argument and the actual record path, not the field
    spelling alone. A different literal category is not a type-error proof.
    """
    _api, _slot, field = host.port
    if not field:
        return ()
    fixed = tuple(k for k, v in host.context[0] if (k, v) not in donor.context[0])
    result = [("argument", name) for name in fixed]
    path = _field_path(index, host)
    if not path:
        return tuple(result)
    start = index.calls[host.at]["range"][0] + len(host.left.encode())
    node = index.roots[host.at[0]].named_descendant_for_byte_range(
        start, start + len(host.content.encode())
    )
    if node.parent.type == "pair":
        siblings = tuple(
            sorted(
                key.text.strip(b"'\"").decode()
                for child in node.parent.parent.named_children
                if child != node.parent and (key := child.child_by_field_name("key"))
            )
        )
        if siblings:
            result.extend(_declared_members(index, host, path, siblings))
            result.append(("siblings", tuple(k.decode() for k in path), siblings))
    if host.value[0] != donor.value[0]:
        result.append(("category", host.value[0], donor.value[0]))
    return tuple(result)


def _transfers(index, cells):
    @cache
    def adapters(label):
        return _adapter_bindings(index, label)

    for (_, port), values in cells.items():
        transfers = _variations(index, values)
        if len(port) == 3 and port[2] and len(values) > 1:
            transfers = chain(transfers, _field_variations(index, values, adapters))
        for c, base, target, support, fields, observer, whole in transfers:
            x, y, other = (
                base.content if len(c.port) > 3 else c.content,
                target.content,
                target.at,
            )
            api, slot, field, *region = c.port
            call = index.calls[c.at]
            location = position(index.raw[c.at[0]], call["range"][0])
            if not region:
                begin = call["range"][0] + len(c.left.encode())
                to = index.calls[other]["range"][0] + len(target.left.encode())
                name = f"the value of {field}" if field else slot
                yield Contrast(
                    c.at,
                    other,
                    field or slot,
                    f"Use {c.at[0]}'s setup for this call only. Preserve its receiver, dependency definitions, prior actions on its inputs and all other arguments. Omit independent examples.",
                    f"Run {index.call(c.at)} at {c.at[0]} {location}.",
                    f"In {c.at[0]} at {position(index.raw[c.at[0]], begin)}, change only {name} from {x} to {y} as in {other[0]} {position(index.raw[other[0]], to)}. Run {c.insert(y)}.",
                    f"Immediately after {api} completes in each row, record {fields} before any checks or further actions. Preserve the complete returned contents, missing fields, types and exceptions.",
                    support,
                    conditions=_conditions(index, c, target),
                    whole_result=whole,
                    delta=Edit(x, y, fields, (begin, begin + len(c.content.encode()))),
                )
                continue
            read = f"Immediately on return record {fields} in both rows, retaining types, missing fields with their nearest existing parent, and any exception. Take this snapshot before any further use."
            # Only the borrowed observation contributes an additional
            # execution detail. Other support establishes substitutability.
            if observer and observer[0][0] != other[0]:
                (point,) = observer
                read += (
                    f" {point[0]} observes the return of {index.call(point)}. "
                    "Use the corresponding result in the host, without repeating that call."
                )
            yield Contrast(
                c.at,
                other,
                slot,
                f"Use the setup and dependencies of {c.at[0]}'s {index.call(c.at)} at {location}. Preserve the surrounding context and all other arguments.",
                f"At that site run {c.insert(x)}.",
                f"Transfer the {slot} change in {other[0]} to this site. Run {c.insert(y)} in place of the control.",
                read,
                support + observer,
                delta=Edit(
                    x,
                    y,
                    fields,
                    (
                        call["range"][0] + len(c.left.encode()),
                        call["range"][1] - len(c.right.encode()),
                    ),
                ),
            )


def _forwarding(index, at, receiver, args):
    """Resolve the method forwarding its full positional pack in its first action."""
    if not args or not args[0].startswith(b"*"):
        return
    site = index.calls[at]
    if site["scope"][0] != "function_definition":
        return
    locate = index.roots[at[0]].named_descendant_for_byte_range
    fn = locate(*site["scope"][1:])
    if fn.type != "function_definition":
        return
    parameters = fn.child_by_field_name("parameters")
    if parameters is None:
        return
    head = parameters.named_children
    if (
        len(head) < 2
        or head[0].text != receiver
        or head[1].type != "list_splat_pattern"
        or head[1].text != args[0]
    ):
        return
    node = locate(*site["range"])
    if node.parent.type == "assignment":
        if node.parent.child_by_field_name("right") != node:
            return
        node = node.parent
    statement = node.parent
    if statement.type not in {"expression_statement", "return_statement"}:
        return
    body = fn.child_by_field_name("body")
    if not body or body.named_child(0) != statement:
        return
    name = fn.child_by_field_name("name").text.decode()
    for read in site["possible_reads"]:
        if read["kind"] != "consumer":
            continue
        expr = locate(*read["range"])
        assign = expr.parent
        if (
            assign
            and assign.type == "assignment"
            and assign.child_by_field_name("right") == expr
        ):
            return name, expr.text.decode()
    return name, ""


def _observed_path(index, at):
    """A destructuring use may observe one component of the converted result."""
    node = index.roots[at[0]].named_descendant_for_byte_range(*index.calls[at]["range"])
    if node.parent.type != "assignment":
        return ""
    target = node.parent.child_by_field_name("left")
    if target.type == "pattern_list":
        target = target.named_child(0)
    if target.type != "identifier":
        return ""
    # Read an actual access from a recorded use, never text in a string.
    for r in index.calls[at]["possible_reads"]:
        expr = index.roots[at[0]].named_descendant_for_byte_range(*r["range"])
        stack = [expr]
        while stack:
            obj = stack.pop()
            if obj.type in {"subscript", "attribute"}:
                base = obj
                while base.type in {"subscript", "attribute"}:
                    base = base.named_child(0)
                if base.text == target.text:
                    return obj.text.decode()
            stack.extend(reversed(obj.named_children))
    return ""


def _prefixes(index, literals):
    """Match a donor call against a later invocation in a retained context.

    A forwarding wrapper can consume the same argument vector and provide
    an extra observation. Preserve that observation, not the wrapper verdict.
    """
    forwards, offers = {}, defaultdict(list)
    repeated = []
    # Retain only the earliest and latest occurrence in each scope.
    # A pair has been seen if the first precedes the last in some common scope.
    intervals = defaultdict(dict)
    for at, site in index.calls.items():
        label, _j = at
        raw = index.raw[label]
        key = _receiver(raw, site)
        if not key:
            continue
        scope, receiver = key
        args = tuple(
            raw[slice(*a["range"])]
            for a in site["inputs"]
            if a["slot"].startswith("arg")
        )
        api = site["api"]
        family = index.programs[index.ids[label]]["path"], receiver, api
        forwarding = _forwarding(index, at, receiver, args)
        if forwarding:
            name, conversion = forwarding
            forwards[label, receiver, name] = family, conversion, at
        if not args:
            continue
        signature = family, args
        block = label, scope
        start = site["range"][0]
        positions = intervals[signature]
        if block not in positions:
            positions[block] = [start, start]
        else:
            positions[block][0] = min(positions[block][0], start)
            positions[block][1] = max(positions[block][1], start)
        earlier_call = index.events[at]["previous"]
        if label.startswith("U") and earlier_call is not None:
            first = (label, earlier_call)
            node = index.roots[label].named_descendant_for_byte_range(
                *index.calls[first]["range"]
            )
            if node.parent.type == "expression_statement":
                repeated.append((at, signature, first))
        offers[family].append((at, args))
    for at, (family, args), first in repeated:
        label = at[0]
        site = index.calls[at]
        member = _observed_path(index, at)
        actions = tuple((label, j) for j in index.events[at]["state"])
        keep = (
            f"Start each row with fresh {label} setup. Run {index.call(first)} once. "
        )
        if actions:
            sequence = " then ".join(index.call(action) for action in actions)
            keep += f"On the same live objects run {sequence}. "
        keep += "Keep the same receiver, resources and resulting state. Inline the helpers exactly."
        prefix = "sequence" if actions else "first use"
        timing = "after those actions" if actions else "as the second operation"
        targets = [(family, "", None)]
        if (label, *family[1:]) in forwards:
            targets.append(forwards[label, *family[1:]])
        for target, convert, via in targets:
            for other, dargs in offers[target]:
                if other[0] == label or len(args) != len(dargs):
                    continue
                previous = intervals[family, args]
                later = intervals[target, dargs]
                if any(
                    previous[k][0] < later[k][1] for k in previous.keys() & later.keys()
                ):
                    continue
                delta = [k for k, (x, y) in enumerate(zip(args, dargs)) if x != y]
                if len(delta) != 1:
                    continue
                slot = f"arg{delta[0]}"
                if (at, slot) not in literals or (other, slot) not in literals:
                    continue
                if literals[at, slot] == literals[other, slot]:
                    continue
                call = index.calls[other]
                text = index.raw[other[0]]
                lo, hi = next(a["range"] for a in call["inputs"] if a["slot"] == slot)
                begin, end = call["range"]
                control = (text[begin:lo] + args[delta[0]] + text[hi:end]).decode()
                fields = ", ".join(direct_paths(index, other))
                if not fields:
                    continue
                point = next(
                    (
                        p
                        for p in index.reverse.paths.get(other, ())
                        if p not in index.reverse.implicit
                    ),
                    None,
                )
                if point is None:
                    continue
                sequence = tuple(dict.fromkeys((first, *actions, at)))
                borrowed = Consumption(
                    sequence,
                    ("receiver",) * (len(sequence) - 1),
                    ("state",) * (len(sequence) - 1),
                    point.read,
                    other[0],
                )
                if not index.reverse.extend(borrowed):
                    continue
                observation = f"Immediately capture {fields} on the second result in both rows before any checks. Preserve empty values and record exceptions as data."
                if convert:
                    observation += f" Then apply {label}'s {convert} to that same result and record its value or error."
                if member:
                    observation += f" In particular record {label}'s {member} from the second result, including if unavailable."
                yield Contrast(
                    at,
                    other,
                    slot,
                    keep,
                    f"Immediately run {control} {timing}.",
                    f"After the identical {prefix}, change only {slot} from {args[delta[0]].decode()} to {text[lo:hi].decode()}. Run {index.call(other)} {timing}.",
                    observation,
                    (via,) if via else (),
                    (first, *actions),
                    observation=borrowed,
                    delta=Edit(
                        args[delta[0]].decode(),
                        text[lo:hi].decode(),
                        fields,
                        tuple(
                            next(
                                a["range"] for a in site["inputs"] if a["slot"] == slot
                            )
                        ),
                    ),
                )


def _consumers(index, cells):
    """Find a missing operand at the end of a witnessed consumption path.

    A use C(P(y)) covers that edge but not necessarily D(C(P(y))). Index
    prefixes by the entire sequence of consumers, slots and fixed inputs.
    At each step exactly one input may depend on the transferred value.
    """

    @cache
    def rest(use, role):
        """Track data dependencies separately from the fixed operand texts."""
        fixed, dependencies = [], set()
        for p in index.calls[use]["providers"]:
            slot = p["slot"]
            if slot != role:
                dependencies.update(tuple(r) for r in p["operation_ranges"])
                fixed.append((slot, index.origin(use, slot)[1].text))
        return (index.calls[use]["api"], role, tuple(fixed)), dependencies

    # Project only those input runs that actually reach a local observation.
    # A call without an observed output licenses inputs but cannot close a read.
    feeds = defaultdict(dict)
    starts = dict.fromkeys(
        c.at for group in cells.values() for c in group if len(c.port) == 3
    )
    for at, path, i in index.reverse.upstream(starts):
        if i < len(path.kinds) and path.kinds[i] == "direct":
            feeds[at][path.calls[i + 1 :], path.slots[i:], path.kinds[i:]] = None

    @cache
    def routes(start):
        found = {}
        for calls, slots, kinds in feeds[start]:
            at, prefix, changed = start, (), set()
            for i, (target, role, kind) in enumerate(
                zip(calls, slots, kinds, strict=True)
            ):
                current = index.calls[at]
                changed.add((current["api"], *current["range"]))
                first = index.events[at]["read"]
                step = index.calls[target]
                lo, hi = step["range"]
                if (
                    kind != "direct"
                    or role == "callable"
                    or not first
                    or current["scope"] != step["scope"]
                    or not lo <= first[0] < first[1] <= hi
                    or not unchanged_at(index, at, lo)
                ):
                    break
                key, dependencies = rest(target, role)
                if not changed.isdisjoint(dependencies):
                    break
                prefix = (*prefix, key)
                found[prefix, calls[: i + 1]] = None
                at = target
        return tuple(found)

    for group in cells.values():
        api, slot, field, *region = group[0].port
        if region:
            continue
        targets = defaultdict(lambda: defaultdict(dict))
        for c in group:
            targets[c.context][c.value].setdefault(c.at[0], c)
        table = JointConditions(index)
        for c in group:
            if len(targets[c.context]) < 2:
                continue
            for path, calls in routes(c.at):
                end = calls[-1]
                if index.events[end]["read"] and (fields := direct_paths(index, end)):
                    table.observe(
                        c.at,
                        (c.context, index.reverse.held(c.at, slot), path),
                        c.value,
                        (c, path, calls, fields),
                        _projections(fields),
                    )

        def changes(row, sources=targets):
            for value, donors in sources[row.evidence[0].context].items():
                for other in donors.values():
                    yield other.at, value, other

        for (c, path, calls, fields), other in table.gaps(changes):
            client = path[-1][0]
            if (
                not _terms(" ".join([api, field, *(p[0] for p in path)]))
                & index.request
            ):
                continue
            label = c.at[0]
            read = ", ".join(sorted(fields))
            route = " then ".join(
                f"the {step[1]} of {index.call(where)}"
                for step, where in zip(path, calls, strict=True)
            )
            start = index.calls[c.at]["range"][0] + len(c.left.encode())
            yield Contrast(
                c.at,
                other.at,
                field or slot,
                f"Run {label}'s setup and keep the data flow from {index.call(c.at)} to {route}. Keep the other arguments and the same observation.",
                f"Run this sequence once with {index.call(c.at)}.",
                f"At {position(index.raw[label], start)} substitute {other.content} from {other.at[0]} for {c.content}. Run {c.insert(other.content)}. Pass each successive result to the indicated input in that same sequence.",
                f"Immediately after {client} returns in each row, capture {read}, including missing fields and exceptions. Do not perform later operations first.",
                consumer=calls[-1],
                window=calls,
                delta=Edit(
                    c.content,
                    other.content,
                    read,
                    (start, start + len(c.content.encode())),
                ),
            )


def _field_path(index, cell):
    """Distinguish nested fields even when their final names are identical."""
    pos = index.calls[cell.at]["range"][0] + len(cell.left.encode())
    value = index.roots[cell.at[0]].named_descendant_for_byte_range(
        pos, pos + len(cell.content.encode())
    )
    owner = value.parent
    if owner.type == "keyword_argument":
        return (cell.port[2],)
    path = []
    while owner.type == "pair":
        record = owner.parent
        if record.type not in {"dictionary", "object"}:
            return
        keys = [
            n.child_by_field_name("key")
            for n in record.named_children
            if n.type != "comment"
        ]
        if any(
            k is None or k.type not in {"string", "property_identifier"} for k in keys
        ):
            return
        if len({k.text.strip(b"'\"") for k in keys}) != len(keys):
            return
        path.append(owner.child_by_field_name("key").text.strip(b"'\""))
        owner = record.parent
    if owner.type in {"argument_list", "arguments"} and path:
        return tuple(reversed(path))


def _receiver_window(index, at, uses):
    """Replay uses of an object until its first observed method result.

    Calls on this receiver may change it. Keep those calls in order, including
    inner calls consumed by an outer call on the same instance. Reject other
    escapes and writes rather than extrapolating the state across them.
    """
    label = at[0]
    locate = index.roots[label].named_descendant_for_byte_range
    source = locate(*index.calls[at]["range"])
    block = _block(source)
    if not block:
        return
    window = []
    receivers = set()
    for step in sorted(uses, key=lambda p: index.calls[p]["range"][1]):
        node = locate(*index.calls[step]["range"])
        if _block(node) != block:
            return
        receivers.add(index.origin(step, "receiver")[0].id)
        window.append(step)
        fields = direct_paths(index, step)
        if fields:
            break
    else:
        return
    # Every preceding method is either a standalone action or feeds a
    # subsequent method in this exact interval. Keep evaluation order.
    consumed = set()
    for step in reversed(window):
        method = locate(*index.calls[step]["range"])
        if (
            step != window[-1]
            and step[1] not in consumed
            and method.parent.type != "expression_statement"
        ):
            return
        consumed.update(index.events[step]["direct"].values())

    stack = [block]
    while stack:
        n = stack.pop()
        if (
            n.end_byte <= source.end_byte
            or n.start_byte >= node.end_byte
            or n.id in receivers
        ):
            continue
        if n.type == "identifier" and _origin(n, index.definitions[label]) == source:
            # Only a local copy is safe. A property store, dynamic call or
            # passing the receiver to another function breaks the interval.
            if n.parent.type not in {
                "assignment",
                "variable_declarator",
                "assignment_expression",
            }:
                return
            target = n.parent.child_by_field_name(
                "name"
            ) or n.parent.child_by_field_name("left")
            if target.type != "identifier":
                return
        stack.extend(n.named_children)
    # A renamed receiver or a saved inner result still denotes the same
    # sequence. Independent arguments keep their original input recipes.
    recipe = []
    prior = {}
    for step in window:
        operands = []
        for slot in index.events[step]["sources"]:
            if slot == "receiver":
                continue
            producer = index.events[step]["direct"].get(slot)
            if producer in prior:
                operands.append((slot, prior[producer]))
            else:
                operands.append((slot, index.origin(step, slot)[1].text))
        prior[step[1]] = len(recipe)
        recipe.append((index.calls[step]["api"], tuple(operands)))
    return tuple(window), fields, tuple(recipe)


def _configured_uses(index, cells):
    """Change one declared input shared by several uses of a live receiver."""
    uses = defaultdict(list)
    for step, ev in index.events.items():
        if ev["receiver"] is not None:
            uses[step[0], ev["receiver"]].append(step)
    settings = defaultdict(dict)
    groups = defaultdict(list)
    for (language, port), group in cells.items():
        api, slot, field, *region = port
        if region or not field:
            continue
        for c in group:
            if c.at not in uses or not (path := _field_path(index, c)):
                continue
            settings[c.at][slot, path] = c.value
            if _terms(field) & index.request:
                groups[language, api, slot, path].append(c)

    @cache
    def window_for(at):
        return _receiver_window(index, at, uses[at])

    for (_, _, slot, path), group in groups.items():
        if len({c.value for c in group}) < 2:
            continue
        peers = []
        table = JointConditions(index)
        for c in group:
            trace = window_for(c.at)
            if not trace:
                continue
            window, fields, recipe = trace
            fixed = settings[c.at].copy()
            del fixed[slot, path]
            signature = (
                frozenset(fixed.items()),
                c.context[0],
                recipe,
            )
            # A public projection shared by both clients anchors the read.
            # One client may look deeper within that same returned member.
            projections = {re.split(r"[.\[]", f, maxsplit=2)[1] for f in fields}
            # A sibling projection only helps find a donor. To establish
            # coverage the same execution must observe every requested field.
            paths = _projections(fields)
            entry = (c, fixed, window, fields, projections)
            peers.append(entry)
            table.observe(c.at, signature, c.value, entry, paths)

        def changes(row, contexts=peers):
            c, fixed, window, _, projections = row.evidence
            if len(window) < 2:
                return
            offered = set()
            for other, companion, steps, _, reads in contexts:
                if (
                    other.at[0] == c.at[0]
                    or other.value in offered
                    or other.value[0] != c.value[0]
                    or other.context[0] != c.context[0]
                    or projections.isdisjoint(reads)
                    or index.calls[steps[-1]]["api"] != index.calls[window[-1]]["api"]
                    or not companion.items() <= fixed.items()
                ):
                    continue
                offered.add(other.value)
                yield other.at, other.value, other

        for (c, _, window, fields, _), other in table.gaps(changes):
            label = c.at[0]
            begin = index.calls[c.at]["range"][0] + len(c.left.encode())
            read = ", ".join(fields)
            name = c.port[2]
            sequence = " then ".join(index.call(p) for p in window)
            yield Contrast(
                c.at,
                other.at,
                name,
                f"Keep {label}'s full input construction and intervening actions. Use one fresh receiver per row. On it preserve {sequence} in evaluation order, executing each nested call only once.",
                f"Create that receiver with {index.call(c.at)}.",
                f"At {position(index.raw[label], begin)} in {label} replace only {name}={c.content} by {other.content} from {other.at[0]}. Use {c.insert(other.content)}. Preserve all other settings and the same uses.",
                f"Immediately after {index.call(window[-1])} snapshot {read} in both rows, including missing fields and exceptions, before any later action.",
                consumer=window[-1],
                window=window,
                delta=Edit(
                    c.content,
                    other.content,
                    read,
                    (begin, begin + len(c.content.encode())),
                ),
            )


def operand_relations(index):
    cells = defaultdict(list)
    literals = {}
    for cell in _cells(index):
        language = _grammar(index.programs[index.ids[cell.at[0]]]["path"])
        cells[language, cell.port].append(cell)
        if len(cell.port) == 3 and not cell.port[2]:
            literals[cell.at, cell.port[1]] = cell.value
    yield "changes/_transfers", _transfers(index, cells)
    yield "changes/_prefixes", _prefixes(index, literals)
    yield "changes/_configured_uses", _configured_uses(index, cells)
    yield "changes/_consumers", _consumers(index, cells)
