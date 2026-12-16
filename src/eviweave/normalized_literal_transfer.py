"""Transfer an observed presentation policy to inputs entering a changed literal comparison."""

import re
from collections import defaultdict

from .anchors import _parser, test_path
from .directed_index import _grammar
from .js_public_identity import SUFFIXES, ModuleIndex, _imports
from .program_bindings import JavaScriptBindings
from .source_parameter_relations import _nodes
from .source_task_entries import _changed_lines

WORDS = re.compile(r"\w+")
TRANSFORMS = {"toUpperCase": str.upper, "toLowerCase": str.lower}


def _name(n):
    return n.text.decode()


def _literal(n):
    if n.type in {"string", "template_string"} and all(
        c.type == "string_fragment" for c in n.named_children
    ):
        return _name(n)[1:-1]
    return None


def changed_normalizations(sources, submitted, patch):
    """A changed comparison establishes the spelling and its actual normalizer."""
    changes = _changed_lines(patch)
    targets = set()
    visited = set()
    for src in sources.values():
        path = src["path"]
        lines = changes.get(path.removeprefix("/app/"))
        if (
            not lines
            or path in visited
            or not path.endswith(SUFFIXES)
            or test_path(path)
            or submitted.get(path) != src["sha256"]
        ):
            continue
        visited.add(path)
        if not any(k in src["text"] for k in TRANSFORMS):
            continue
        changed = {line for line, op in lines if op == "added"}
        root = _parser(_grammar(path)).parse(src["text"].encode()).root_node
        for n in _nodes(root):
            if n.type != "binary_expression" or n.child_by_field_name(
                "operator"
            ).type not in {"==", "==="}:
                continue
            if not any(
                i in changed for i in range(n.start_point.row, n.end_point.row + 1)
            ):
                continue
            left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
            for call, lit in ((left, right), (right, left)):
                value = _literal(lit)
                if (
                    not value
                    or not WORDS.fullmatch(value)
                    or call.type != "call_expression"
                ):
                    continue
                fn = call.child_by_field_name("function")
                if (
                    fn.type != "member_expression"
                    or call.child_by_field_name("arguments").named_children
                ):
                    continue
                op = _name(fn.child_by_field_name("property"))
                if op in TRANSFORMS and TRANSFORMS[op](value) == value:
                    targets.add((op, value))
    return targets


def _settings(obj):
    result = {}
    for pair in obj.named_children:
        if pair.type == "pair":
            key, value = (
                pair.child_by_field_name("key"),
                pair.child_by_field_name("value"),
            )
            if key.type != "property_identifier":
                return None
            v = _literal(value)
            if v is None:
                return None
            result[_name(key)] = v
        else:
            return None
    return result


def _interface(program, root, idx, bindings, imports):
    """Resolve the retained two-argument wrapper, including its bound settings."""
    decls = []
    for a, b in program["ranges"]:
        top = root.descendant_for_byte_range(a, b - 1)
        for n in _nodes(top):
            if (
                n.type == "variable_declarator"
                and a <= n.start_byte
                and n.end_byte <= b
            ):
                decls.append(n)
    values = defaultdict(set)
    aliases = defaultdict(set)
    for n in decls:
        key, val = n.child_by_field_name("name"), n.child_by_field_name("value")
        if key.type == "identifier" and val is not None:
            values[bindings.key(_name(key), key, declaration=True)].add(_literal(val))
    constants = {
        k: next(iter(v)) for k, v in values.items() if len(v) == 1 and None not in v
    }
    for n in decls:
        wrapper, fn = n.child_by_field_name("name"), n.child_by_field_name("value")
        if wrapper.type != "identifier" or fn is None or fn.type != "arrow_function":
            continue
        call, params = (
            fn.child_by_field_name("body"),
            fn.child_by_field_name("parameters"),
        )
        if (
            call.type != "call_expression"
            or params is None
            or len(params.named_children) != 2
        ):
            continue
        params = [p.child_by_field_name("pattern") or p for p in params.named_children]
        args = call.child_by_field_name("arguments").named_children
        imp = imports.get(_name(call.child_by_field_name("function")))
        if (
            not imp
            or len(args) != 2
            or _name(args[0]) != _name(params[0])
            or args[1].type != "object"
        ):
            continue
        entries = args[1].named_children
        if (
            not entries
            or entries[0].type != "spread_element"
            or _name(entries[0].named_children[0]) != _name(params[1])
        ):
            continue
        fixed = {}
        for e in entries[1:]:
            key = e.child_by_field_name("key") if e.type == "pair" else e
            value = e.child_by_field_name("value") if e.type == "pair" else e
            if key.type not in {"property_identifier", "shorthand_property_identifier"}:
                break
            v = (
                _literal(value)
                if value.type not in {"identifier", "shorthand_property_identifier"}
                else constants.get(bindings.key(_name(value), value))
            )
            if v is None:
                break
            fixed[_name(key)] = v
        else:
            path = idx.module(program["path"], imp[0])
            if path:
                aliases[bindings.key(_name(wrapper), wrapper, declaration=True)].add(
                    (path, tuple(imp[1]), tuple(sorted(fixed.items())))
                )
    return {k: next(iter(v)) for k, v in aliases.items() if len(v) == 1}


def _observed_output(call):
    """Recognize a direct Jest-style equality on this exact call result."""
    args = call.parent
    assertion = args.parent
    if (
        args.type != "arguments"
        or len(args.named_children) != 1
        or assertion.type != "call_expression"
        or _name(assertion.child_by_field_name("function")) != "expect"
    ):
        return None
    member = assertion.parent
    if member.type != "member_expression" or _name(
        member.child_by_field_name("property")
    ) not in {"toBe", "toEqual"}:
        return None
    check = member.parent
    if check.type != "call_expression":
        return None
    values = check.child_by_field_name("arguments").named_children
    if len(values) != 1:
        return None
    expected = values[0]
    if expected.type == "call_expression":
        # A tagged template can change whitespace. Require identical lexical
        # word order below and only use observed spelling changes.
        expected = expected.child_by_field_name("arguments")
    return _literal(expected)


def literal_transfer_pairs(agents, repo, sources, submitted, targets):
    """Join on an imported operation, fixed wrapper settings and an explicit option."""
    if not targets:
        return []
    idx = ModuleIndex(sources, submitted, [])
    roots = {}
    programs = {p["id"]: p for p in [*repo, *agents]}
    authored = {p["id"] for p in agents}
    probes = defaultdict(list)
    policies = defaultdict(list)
    for p in programs.values():
        if not p["path"].endswith(SUFFIXES) or "{" not in p["text"]:
            continue
        sid = p["source"]
        if sid not in roots:
            raw = sources[sid]["text"].encode()
            root = _parser(_grammar(p["path"])).parse(raw).root_node
            roots[sid] = root, JavaScriptBindings(raw, root), _imports(raw, root)
        root, bindings, imports = roots[sid]
        aliases = _interface(p, root, idx, bindings, imports)
        if not aliases:
            continue
        a, b = p["body_range"]
        region = root.descendant_for_byte_range(a, b - 1)
        for call in _nodes(region):
            if call.type != "call_expression" or not (
                a <= call.start_byte and call.end_byte <= b
            ):
                continue
            fn = call.child_by_field_name("function")
            if fn.type != "identifier":
                continue
            interface = aliases.get(bindings.key(_name(fn), fn))
            args = call.child_by_field_name("arguments").named_children
            if interface is None or len(args) != 2 or args[1].type != "object":
                continue
            inp = _literal(args[0])
            opts = _settings(args[1])
            if inp is None or not opts:
                continue
            tokens = WORDS.findall(inp)
            expected = _observed_output(call)
            output = WORDS.findall(expected) if expected is not None else []
            for op, literal in sorted(targets):
                transform = TRANSFORMS[op]
                for key, val in opts.items():
                    if key in dict(interface[2]):
                        continue
                    group = (
                        interface,
                        tuple(sorted((k, v) for k, v in opts.items() if k != key)),
                        key,
                        op,
                    )
                    if p["id"] in authored and any(
                        t != literal and transform(t) == literal for t in tokens
                    ):
                        probes[group].append((p["id"], val, literal))
                    if (
                        len(tokens) == len(output)
                        and any(u != v for u, v in zip(tokens, output))
                        and all(v in (u, transform(u)) for u, v in zip(tokens, output))
                    ):
                        policies[group].append((p["id"], val))
    return sorted(
        {
            (aid, bid, key[-2], av, bv, literal, key[-1])
            for key, rows in probes.items()
            for aid, av, literal in rows
            for bid, bv in policies[key]
            if aid != bid and av != bv
        }
    )
