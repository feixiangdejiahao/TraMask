"""Transfer an immediate receiver observation between two local exit sites.

Unlike receiver_exits, fragments do not prove a method declaration or its
execution mode. Preserve the actual consumer and treat both exits as possible.
"""

import ast
from collections import defaultdict
from dataclasses import dataclass

from .behavior_paths import Contrast, Edit, position
from .consumption import Consumption
from .event_flow import _block, _origin, _unwrap
from .observation_gaps import HOSTS


@dataclass(frozen=True)
class _Window:
    at: tuple
    setup: tuple
    prefix: tuple
    activation: tuple
    consumer: tuple
    fields: dict[str, tuple[int, int]]
    saved: tuple
    history: tuple

    def accesses(self, index, fields):
        obj = index.operands(self.at)["receiver"]
        return ", ".join(f"{obj}.{f}" for f in fields)

    def observation(self, index, source, fields):
        """Anchor the first live projection. The trace checks every requested field."""
        path = Consumption(
            (self.setup, self.at),
            ("receiver",),
            ("direct",),
            source.fields[next(iter(fields))],
            source.at[0],
        )
        if index.reverse.extend(path):
            return path


def _next(stmt):
    stmt = stmt.next_named_sibling
    while stmt and stmt.type == "comment":
        stmt = stmt.next_named_sibling
    return stmt


def _first(block):
    return next((n for n in block.named_children if n.type != "comment"), None)


def _saved_use(statement, target, created, definitions):
    """Follow an adjacent use of the handle, including a protected await/loop.

    Only straight-line consumers are safe to transplant. A read in a loop body,
    callback, branch or another assignment target does not establish activation.
    """
    following = _next(statement)
    if following and following.type == "try_statement":
        following = _first(following.child_by_field_name("body"))
    if not following:
        return
    # Printing the saved result alongside a receiver field is already an
    # observation. Absorbing that statement would erase the donor field.
    if any(field is not None for field in _reads(following, created, definitions)):
        return
    stack = [following]
    while stack:
        node = stack.pop()
        if node.type == "identifier" and node.text == target.text:
            return node
        if node.type in {"for_statement", "for_in_statement", "for_in_clause"}:
            right = node.child_by_field_name("right")
            if right:
                stack.append(right)
        elif node.type in {"assignment", "variable_declarator"}:
            value = node.child_by_field_name("right") or node.child_by_field_name(
                "value"
            )
            if value:
                stack.append(value)
        elif node.type not in {"block", "statement_block", "lambda", "arrow_function"}:
            stack.extend(reversed(node.named_children))


def _activation(index, at, call, created):
    """Follow the expression outwards, in evaluation order.

    A lazy adapter need not activate its input. The complete outer consumption
    and each saved intermediate are part of the witnessed operation.
    """
    label = at[0]
    active = node = call
    consumers = []
    saved = []
    while node.parent and node.parent.type not in {
        "module",
        "program",
        "block",
        "statement_block",
    }:
        parent = node.parent
        if parent.type in {"await", "await_expression"}:
            active = parent
        elif parent.type in {"for_in_clause", "for_statement", "for_in_statement"}:
            if parent.child_by_field_name("right") != node:
                return
            active = parent
        elif parent.type in {
            "list_comprehension",
            "set_comprehension",
            "dictionary_comprehension",
            "generator_expression",
        }:
            if node.type != "for_in_clause":
                return
            active = parent
        elif parent.type in {"call", "call_expression"}:
            outer = index.location.get((label, (parent.start_byte, parent.end_byte)))
            if not outer:
                return
            active = parent
            consumers.append(outer)
        elif parent.type in {"assignment", "variable_declarator"}:
            target = parent.child_by_field_name("left") or parent.child_by_field_name(
                "name"
            )
            statement = parent.parent
            if (
                target
                and target.type == "identifier"
                and statement.type
                in {
                    "expression_statement",
                    "lexical_declaration",
                    "variable_declaration",
                }
                and statement.named_child_count == 1
            ):
                use = _saved_use(statement, target, created, index.definitions[label])
                if use:
                    saved.append(statement.text.decode())
                    node = use
                    continue
        elif parent.type in {"attribute", "member_expression"}:
            if parent.child_by_field_name("object") != node:
                return
            active = parent
        elif parent.type not in {
            "expression_statement",
            "lexical_declaration",
            "variable_declaration",
            "parenthesized_expression",
            "argument_list",
            "arguments",
            "keyword_argument",
            "comparison_operator",
            "assert_statement",
        }:
            return
        node = parent
    if node.has_error or node.parent is None or active.start_byte < node.start_byte:
        return
    return node, (active.start_byte, active.end_byte), tuple(consumers), tuple(saved)


def _reads(statement, created, definitions):
    for name in _read_sites(statement, created, definitions):
        yield name.text.decode() if name is not None else None


def _read_sites(statement, created, definitions):
    """Yield field nodes in an immediate observation, stopping at mutations.

    A callback or a branch need not execute. A store, receiver method, or
    passing the object itself to another call can end the observation window.
    """
    stack = [statement]
    while stack:
        node = stack.pop()
        if node.type in {
            "lambda",
            "arrow_function",
            "function_expression",
            "generator_expression",
            "list_comprehension",
            "set_comprehension",
            "dictionary_comprehension",
            "conditional_expression",
            "ternary_expression",
        }:
            continue
        if (
            node.type == "boolean_operator"
            and not (
                statement.type == "assert_statement"
                and node.child_by_field_name("operator").text == b"and"
            )
            or (
                node.type == "binary_expression"
                and node.child_by_field_name("operator").text in {b"&&", b"||", b"??"}
            )
        ):
            stack.append(node.child_by_field_name("left"))
            continue
        if node.type != "identifier" or _origin(node, definitions) != created:
            stack.extend(reversed(node.named_children))
            continue
        member = node.parent
        if (
            member.type not in {"attribute", "member_expression"}
            or member.child_by_field_name("object") != node
        ):
            yield None
            return
        name = member.child_by_field_name("attribute") or member.child_by_field_name(
            "property"
        )
        parent = member.parent
        while parent.type in {
            "attribute",
            "member_expression",
            "parenthesized_expression",
        }:
            member, parent = parent, parent.parent
        if (
            parent.child_by_field_name("function") == member
            or parent.child_by_field_name("left") == member
            and "assignment" in parent.type
            or parent.type in {"update_expression", "delete_statement"}
            or parent.type == "unary_expression"
            and parent.children[0].type == "delete"
        ):
            yield None
            return
        yield name


def _fields(index, setup, statement, guarded):
    """Measure the normal continuation and exceptional handlers separately."""
    label = setup[0]
    created = index.roots[label].named_descendant_for_byte_range(
        *index.calls[setup]["range"]
    )

    def immediate(start):
        fields = {}
        while start and start.type in {
            "expression_statement",
            "assert_statement",
            "lexical_declaration",
            "variable_declaration",
        }:
            found = False
            for name in _read_sites(start, created, index.definitions[label]):
                if name is None:
                    return fields
                span = name.parent.byte_range
                if not index.live_range(label, span):
                    continue
                found = True
                fields.setdefault(name.text.decode(), span)
            if not found:
                break
            start = _next(start)
        return fields

    if not guarded:
        return immediate(_next(statement))

    # Follow a fall-through handler to its join only if the intervening
    # statements cannot consume or release the receiver.
    def transparent(node):
        if node.type in {"pass_statement", "comment"}:
            return True
        if node.type != "expression_statement":
            return False
        call = node.named_child(0)
        if call.type not in {"call", "call_expression"}:
            return False
        return call.child_by_field_name("function").text in {
            b"print",
            b"console.log",
        } and all(
            n.type == "string"
            and not any(
                child.type in {"interpolation", "template_substitution"}
                for child in n.named_children
            )
            for n in call.child_by_field_name("arguments").named_children
        )

    outer = statement.parent.parent
    handlers = [
        n for n in outer.named_children if n.type in {"except_clause", "catch_clause"}
    ]
    if not handlers:
        handlers = [n for n in outer.named_children if n.type == "finally_clause"]
    paths = []
    for handler in handlers:
        block = next(
            n for n in handler.named_children if n.type in {"block", "statement_block"}
        )
        covered = immediate(_first(block))
        if not any(n.type == "finally_clause" for n in outer.named_children) and all(
            transparent(n) for n in block.named_children
        ):
            covered.update(immediate(_next(outer)))
        paths.append(covered)
    return {
        field: span
        for field, span in paths[0].items()
        if all(field in p for p in paths[1:])
    }


def _rows(index):
    prefixes = defaultdict(list)
    activations = {}
    for at, event in index.events.items():
        label = at[0]
        if event["receiver"] is None or index.uses[label]["kind"] not in HOSTS:
            continue
        setup = label, event["receiver"]
        site = index.calls[at]
        creator = index.calls[setup]
        if creator["scope"] != site["scope"]:
            continue
        locate = index.roots[label].named_descendant_for_byte_range
        receiver, origin = index.origin(at, "receiver")
        if receiver.type != "identifier" or origin != locate(*creator["range"]):
            continue
        activation = _activation(index, at, locate(*site["range"]), origin)
        activations[at] = activation
        prefixes[setup].append(at)
        if activation is None:
            continue
        statement, span, consumer, saved = activation
        block = statement.parent
        outer = block.parent
        guarded = (
            outer is not None
            and outer.type == "try_statement"
            and outer.child_by_field_name("body") == block
            and any(
                n.type in {"except_clause", "catch_clause", "finally_clause"}
                for n in outer.named_children
            )
        )
        # A context manager witnesses an exit boundary, but need not catch
        # failures. Use it only to recover alternative *inputs* below.
        # Inside a single with block, creation, consumption and a field
        # snapshot are still a normal straight-line execution.
        created_in = _block(origin)
        managed = (
            outer is not None
            and outer.type == "with_statement"
            and created_in == outer.parent
        )
        if (
            not guarded
            and outer
            and outer.type
            in {"try_statement", "except_clause", "catch_clause", "finally_clause"}
        ):
            continue
        if created_in != block and not (
            (guarded or managed) and created_in == outer.parent
        ):
            continue
        fields = {} if managed else _fields(index, setup, statement, guarded)
        if not guarded and not managed and not fields:
            continue
        # Only operations on this straight-line path are mandatory. A prior
        # conditional use cannot be promoted to unconditional setup.
        prefix = []
        history = []
        earlier = prefixes[setup][:-1]
        for p in earlier:
            if activations[p] is None:
                break
            use, active, chain, assignments = activations[p]
            if (
                use.parent not in {created_in, block}
                or use.end_byte > statement.start_byte
            ):
                break
            prefix.extend((p, *chain))
            history.extend((*assignments, index.text(label, active)))
        else:
            prior = tuple(
                (
                    index.calls[p]["api"],
                    tuple(v for k, v in index.operands(p).items() if k != "receiver"),
                )
                for p in earlier
            )
            key = origin.type, creator["api"], site["api"], prior
            yield (
                key,
                "managed" if managed else "protected" if guarded else "normal",
                _Window(
                    at,
                    setup,
                    tuple(prefix),
                    span,
                    consumer,
                    fields,
                    saved,
                    tuple(history),
                ),
            )


def _row(index, window):
    label = window.at[0]
    location = position(index.raw[label], window.activation[0])
    action = index.text(label, window.activation)
    receiver = index.operands(window.at)["receiver"]
    prefix = "".join(f" Keep its prior use of {step}." for step in window.history)
    for saved in window.saved:
        prefix += f" First save the handle once with {saved}."
    return (
        f"Use {label}'s own input settings and setup, including {index.call(window.setup)} "
        f"for {receiver}.{prefix} At {location} execute the following once.\n{action}"
    )


def _yielded_inputs(index, setup, value):
    """Resolve a constructor input through adapters and a local generator.

    Preserve an explicit sequence of yielded literals. A single captured
    literal sliced in a loop is one payload with unknown delivery boundaries.
    """

    def items(sequence):
        if sequence.type in {"list", "tuple"} and not sequence.has_error:
            values = tuple(c for c in sequence.named_children if c.type != "comment")
            if values and all(c.type == "string" for c in values):
                return values

    label = setup[0]
    definitions = index.definitions[label]
    value = _unwrap(value)
    block = _block(value)
    while value.type == "call":
        args = value.child_by_field_name("arguments").named_children
        if not args:
            break
        if (
            len(args) == 1
            and value.child_by_field_name("function").text == b"iter"
            and not definitions.get(b"iter")
            and (values := items(args[0]))
        ):
            return values, True
        if len(args) != 1 or args[0].type != "call":
            return
        value = args[0]
    if value.type != "call" or not block:
        return
    name = value.child_by_field_name("function").text
    # A module-level helper is looked up when the client function runs.
    # Source order inside that function still matters for local definitions.
    scopes = [block]
    if block.parent and block.parent.type == "function_definition":
        client = block.parent
        if any(
            p.text == name
            or p.child_by_field_name("name")
            and p.child_by_field_name("name").text == name
            for p in client.child_by_field_name("parameters").named_children
        ):
            return
        if _block(client) == index.roots[label]:
            scopes.append(index.roots[label])
    providers = [
        n
        for scope in scopes
        for n in scope.named_children
        if n.type == "function_definition"
        and n.child_by_field_name("name").text == name
        and (scope != block or n.end_byte < value.start_byte)
    ]
    if len(providers) != 1 or providers[0].has_error or definitions.get(name):
        return
    fn = providers[0]
    if fn.child_by_field_name("parameters").named_child_count:
        return
    body = fn.child_by_field_name("body")
    statements = [n for n in body.named_children if n.type != "comment"]
    if statements and all(
        s.type == "expression_statement"
        and s.named_child(0).type == "yield"
        and s.named_child(0).named_child_count == 1
        for s in statements
    ):
        yields = [s.named_child(0) for s in statements]
        if len(yields) == 1 and yields[0].children[1].type == "from":
            if values := items(yields[0].named_child(0)):
                return values, True
            return
        if all(y.children[1].type == "string" for y in yields):
            return tuple(y.named_child(0) for y in yields), True
    stack = [body]
    captured = set()
    while stack:
        node = stack.pop()
        if node.type in {"function_definition", "lambda", "class_definition"}:
            continue
        if node.type != "yield":
            stack.extend(node.named_children)
            continue
        if node.named_child_count != 1:
            return
        source = node.named_child(0)
        if (
            source.type == "subscript"
            and source.child_by_field_name("subscript").type == "slice"
        ):
            source = source.child_by_field_name("value")
        if source.type != "identifier" or len(definitions[source.text]) != 1:
            return
        literal = _origin(source, definitions)
        if literal.type != "string" or _block(literal) != block:
            return
        captured.add(literal)
    if len(captured) == 1:
        return (captured.pop(),), False


def _delivery(index, host, peer):
    """Align a lazy value with a literal on the same named input.

    An alternate input mode can be matched only if it is the sole differing
    argument. Under a shared name unrelated options stay on the host.
    """

    def arguments(setup):
        positional = []
        named = {}
        for inp in index.calls[setup]["inputs"]:
            node = index.roots[setup[0]].named_descendant_for_byte_range(*inp["range"])
            if node.type == "keyword_argument":
                named[node.child_by_field_name("name").text] = node
            elif inp["slot"].startswith("arg"):
                positional.append(node.text)
        return positional, named

    args, left = arguments(host)
    other, right = arguments(peer)
    if args != other:
        return
    changed = {
        name
        for name in left.keys() & right.keys()
        if left[name].text != right[name].text
    }
    options = [(left[name], right[name]) for name in changed]
    if (
        not changed
        and len(left.keys() - right.keys()) == len(right.keys() - left.keys()) == 1
    ):
        options.append(
            (
                left[next(iter(left.keys() - right.keys()))],
                right[next(iter(right.keys() - left.keys()))],
            )
        )
    matches = []
    for a, b in options:
        donor = _unwrap(b.child_by_field_name("value"))
        if donor.type == "string" and (
            inputs := _yielded_inputs(index, host, a.child_by_field_name("value"))
        ):
            matches.append((a, b, inputs, donor))
    if len(matches) == 1:
        return matches[0]


def _framed_change(index, host, peer, port, values, replacement):
    """Preserve a repeated boundary only with an independent segmentation.

    A common substring alone could be data. Require a second client to send
    it as a separate item to the same receiver operation with the same
    constructor options. An ambiguous factorization is left unbound.
    """
    if len(set(values)) < 2:
        return
    options = index.operands(host.setup)
    options.pop(port)
    candidates = {}
    consumer = index.calls[host.consumer[0]]["api"]

    def params(at):
        return {
            slot: text
            for slot, text in index.operands(at).items()
            if slot != "receiver"
        }

    for at in index.by_api[index.calls[host.at]["api"]]:
        label = at[0]
        if label in (host.at[0], peer.at[0]) or index.uses[label]["kind"] not in HOSTS:
            continue
        receiver = index.events[at]["direct"].get("receiver")
        if receiver is None:
            continue
        setup = label, receiver
        if index.calls[setup]["api"] != index.calls[host.setup]["api"]:
            continue
        locate = index.roots[label].named_descendant_for_byte_range
        activation = _activation(
            index,
            at,
            locate(*index.calls[at]["range"]),
            locate(*index.calls[setup]["range"]),
        )
        if (
            not activation
            or not activation[2]
            or index.calls[activation[2][0]]["api"] != consumer
            or params(at) != params(host.at)
        ):
            continue
        other = index.operands(setup)
        if not other.pop(port, None) or other != options:
            continue
        field, _ = index.origin(setup, port)
        original, _ = index.origin(host.setup, port)
        if (
            field.type != "keyword_argument"
            or field.child_by_field_name("name").text
            != original.child_by_field_name("name").text
        ):
            continue
        parts = _yielded_inputs(index, setup, field.child_by_field_name("value"))
        if not parts or not parts[1] or len(parts[0]) < 2:
            continue
        try:
            pieces = [ast.literal_eval(node.text.decode()) for node in parts[0]]
        except (SyntaxError, ValueError):
            continue
        if not all(type(piece) is type(replacement) for piece in pieces):
            continue
        for piece in pieces:
            if not piece:
                continue
            for side in ("prefix", "suffix"):
                match = (
                    type(piece).startswith if side == "prefix" else type(piece).endswith
                )
                if match(replacement, piece) or not all(
                    len(item) > len(piece) and match(item, piece) for item in values
                ):
                    continue
                change = (
                    piece + replacement if side == "prefix" else replacement + piece
                )
                candidates.setdefault((side, piece), (change, at, side, piece))
    if len(candidates) == 1:
        return next(iter(candidates.values()))


def _payload(index, host, peer):
    """Cross the guarded input with the normal row's delivery mechanism."""
    if not host.at[0].startswith("U") or not host.consumer or not peer.consumer:
        return
    if host.prefix:
        return
    locate = index.roots[host.at[0]].named_descendant_for_byte_range
    created = locate(*index.calls[host.setup]["range"])
    for lo, hi in index.events[host.setup]["reads"]:
        if hi <= index.calls[host.at]["range"][0]:
            fields = set(_reads(locate(lo, hi), created, index.definitions[host.at[0]]))
            if not fields or not fields.issubset(host.fields):
                return
    if index.calls[host.consumer[0]]["api"] != index.calls[peer.consumer[0]]["api"]:
        return

    def arguments(site):
        return {k: v for k, v in index.operands(site).items() if k != "receiver"}

    if arguments(host.at) != arguments(peer.at):
        return
    delivery = _delivery(index, host.setup, peer.setup)
    if not delivery:
        return
    a, b, (inputs, exact), donor = delivery
    before_port, after_port = (
        arg.child_by_field_name("name").text.decode() for arg in (a, b)
    )
    assumption = None
    if before_port != after_port:
        assumption = f"The input roles {before_port} and {after_port} may accept the same payload. Their equivalence is unverified."
    original = inputs[-1]
    # Skip interpolated strings and equivalent escaped spellings.
    if any(
        any(c.type == "interpolation" for c in s.named_children)
        for s in (*inputs, donor)
    ):
        return
    try:
        *prefix_values, old, new = (
            ast.literal_eval(s.text.decode()) for s in (*inputs, donor)
        )
    except (ValueError, SyntaxError):
        return
    if (
        type(old) is not type(new)
        or old == new
        or any(type(v) is not type(old) for v in prefix_values)
    ):
        return
    label = host.at[0]
    before, after = original.text.decode(), donor.text.decode()
    support = ()
    change = f"{after} from {peer.at[0]}'s {b.child_by_field_name('name').text.decode()} input"
    if exact and prefix_values:
        port = next(
            arg["slot"]
            for arg in index.calls[host.setup]["inputs"]
            if tuple(arg["range"]) == (a.start_byte, a.end_byte)
        )
        frame = _framed_change(index, host, peer, port, [*prefix_values, old], new)
        if frame:
            new, at, side, piece = frame
            if new == old:
                return
            after = repr(new)
            support = (at,)
            change = (
                f"{after}. Take {change} and preserve the repeated {side} "
                f"{piece!r} of the host items. {at[0]} supplies it as a standalone item"
            )
    where = position(index.raw[label], original.start_byte)
    fields = host.accesses(index, host.fields)
    # Saving the iterable is not sufficient: retain the step that drives it.
    # A subsequent assertion on the collected result is not part of delivery.
    steps = [*host.saved, index.text(label, host.activation)]
    consume = "\n".join(steps)
    prefix = " Start with the original unread resource."
    if len(inputs) > 1:
        unchanged = ", ".join(s.text.decode() for s in inputs[:-1])
        prefix += f" Keep the input prefix ({unchanged}) unchanged."
    if exact:
        prefix += f" Vary only input {len(inputs)} across rows."
    else:
        prefix += " Preserve the delivery boundaries of the original adapter."
    prefix += " Do not prefetch, materialize or replace the source."
    if assumption:
        prefix += " " + assumption
    first = "the first result was delivered and " if prefix_values else ""
    receipt = (
        f" Track each input pull and returned item. Verify that {first}"
        f"input {len(inputs)} was consumed. Record an earlier stop "
        "separately. Clean up only after saving the readings."
    )

    def item(value):
        return {"__ew_bytes": list(value)} if isinstance(value, bytes) else value

    observation = host.observation(index, host, host.fields)
    if not observation:
        return
    requirements = (
        ("exit_fields", list(host.fields)),
        ("min_consumed", len(inputs)),
        ("min_returned", int(bool(prefix_values))),
        ("cleanup", True),
        ("exhaust", True),
    )
    if exact:
        requirements += (
            ("control_item", item(old)),
            ("variant_item", item(new)),
            ("prefix_items", [item(v) for v in prefix_values]),
        )
    return Contrast(
        host.at,
        peer.at,
        "exit_read",
        f"Keep {label}'s constructor, {a.text.decode()}, all other original settings, generator and exact iteration schedule in both rows. Use a fresh receiver and iterator per row.{prefix}",
        f"Keep the original yielded input {before} at {where}.",
        f"Replace only that literal with {change}. Keep delivery through the original generator.",
        f"Run {consume} to completion once. On normal return or exception, immediately snapshot {fields} on that receiver before any cleanup, retry or other action. Record the outcome, actual exception type and each field or read error separately.{receipt}",
        kind="exit",
        window=(
            host.setup,
            *host.prefix,
            host.at,
            *host.consumer,
            peer.setup,
            peer.at,
            *peer.consumer,
        ),
        delta=Edit(before, after, fields, (original.start_byte, original.end_byte)),
        support=support,
        observation=observation,
        requirements=requirements,
        assumption=assumption,
    )


def exit_windows(index):
    """Transfer the stimulus or missing exit reads without assuming an outcome."""
    normal = defaultdict(list)
    protected = defaultdict(list)
    for key, kind, row in _rows(index):
        if kind == "normal":
            normal[key].append(row)
        else:
            protected[key].append((kind, row))
    for key, targets in protected.items():
        for kind, host in targets:
            for donor in normal[key]:
                if host.at[0] == donor.at[0]:
                    continue
                if stimulus := _payload(index, donor, host):
                    yield stimulus
                    continue
                if kind == "managed" or not host.at[0].startswith("U"):
                    continue
                missing = [f for f in donor.fields if f not in host.fields]
                if not missing or not (
                    observation := host.observation(index, donor, missing)
                ):
                    continue

                before = donor.accesses(index, missing)
                after = host.accesses(index, missing)
                yield Contrast(
                    host.at,
                    donor.at,
                    "exit_read",
                    "Keep each row's original inputs, order and consumption on a fresh receiver. "
                    "Transfer only the field reads to the guarded operation.",
                    _row(index, donor),
                    _row(index, host) + f"\nAdd {after} at exit.",
                    f"Record normal completion or the actual exception type from each operation "
                    f"and its consumer. At either exit immediately read {before} in the control "
                    f"and {after} in the guarded row on the same respective receivers, before "
                    "any handler, caller cleanup or next action. Capture each value or read error.",
                    kind="exit",
                    observation=observation,
                    requirements=(("exit_fields", missing),),
                    window=(
                        donor.setup,
                        *donor.prefix,
                        donor.at,
                        *donor.consumer,
                        host.setup,
                        *host.prefix,
                        host.at,
                        *host.consumer,
                    ),
                    delta=Edit(
                        None, after, after, (host.activation[1], host.activation[1])
                    ),
                )
