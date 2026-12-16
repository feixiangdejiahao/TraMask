"""Alternative sources of the same named input at one operation.

All ranges are half-open UTF-8 offsets in a validation fragment. An enclosing
field is evidence of a *possible* source, never proof of inheritance. Omission
requires another call with the rest of the input intact. We only attach a
declared default to the formal that consumes this field's source range.
"""

import ast
import posixpath
from collections import Counter, defaultdict
from functools import cache
from pathlib import PurePosixPath

from .anchors import JSX_ELEMENTS, _parser, jsx_element_parts
from .directed_index import _grammar
from .js_public_identity import _imports
from .program_bindings import JavaScriptBindings
from .program_source_facts import SourceFacts
from .python_source_links import _bound_names, _called_imports, _import_bindings
from .reference_observations import _span_fn
from .source_parameter_relations import _nodes


def _span(n):
    return [n.start_byte, n.end_byte]


def _tokens(node):
    """Drop layout between tokens but preserve e.g. spaces inside strings."""
    if node.type in {"string", "template_string"} or not node.child_count:
        return (node.text,)
    return tuple(
        token for c in node.children if c.type != "comment" for token in _tokens(c)
    )


def _record(raw, owner):
    """Return a closed schema, children and members, rejecting unknown writes."""
    tag, children = owner.type, []
    if owner.type in JSX_ELEMENTS:
        name, attrs, children = jsx_element_parts(raw, owner)
        if name is None or any(k.startswith("spread:") for k, _ in attrs):
            return
        tag = name.text
        keys = [k.split(":", 2)[2] for k, _ in attrs]
        opening = owner.child_by_field_name("open_tag") or owner
        fields = opening.children_by_field_name("attribute")
    elif owner.type in ("object", "dictionary"):
        keys, fields = [], []
        for item in owner.named_children:
            if item.type == "comment":
                continue
            key = item.child_by_field_name("key")
            if item.type == "shorthand_property_identifier":
                key = item
            elif item.type != "pair":
                return
            if key.type in ("property_identifier", "shorthand_property_identifier"):
                keys.append(key.text.decode())
            elif key.type == "string" and b"\\" not in key.text:
                keys.append(key.text[1:-1].decode())
            else:
                return
            fields.append(item)
    else:
        return
    if len(keys) != len(set(keys)):
        return
    roles = set()
    for child in children:
        if child.text.strip():
            name = child.child_by_field_name("name")
            if child.type == "jsx_element":
                name = child.child_by_field_name("open_tag").child_by_field_name("name")
            roles.add(name.text if name else child.type)
    return (tag, frozenset(keys), frozenset(roles)), fields, children


def _value(field):
    if field.type == "jsx_attribute":
        values = [n for n in field.named_children if n.type != "comment"][1:]
        if not values:
            return "true"
        return SourceFacts._unwrap(values[0]).text.decode()
    return field.child_by_field_name("value").text.decode()


def _python_origins(program, tree, scope_names):
    """Resolve imports at each call, including aliases and shadowed names."""

    def imports(node):
        if isinstance(node, ast.ImportFrom) and node.level:
            package = PurePosixPath(program["path"]).parent
            for _ in range(node.level - 1):
                package = package.parent
            target = package.joinpath(*(node.module or "").split("."))
            return _import_bindings(node, (str(target),))
        return _import_bindings(node)

    span = _span_fn(program["text"])
    found = {}
    for call, path in _called_imports(tree, imports, scope_names=scope_names):
        if "*" in path:
            continue
        found[tuple(span(call))] = (path[-1], None, path[:-1])
    return found


def _module_writes(root, bindings):
    for node in _nodes(root):
        if node.type in (
            "assignment_expression",
            "augmented_assignment_expression",
            "update_expression",
        ):
            target = node.child_by_field_name("left") or node.child_by_field_name(
                "argument"
            )
            for *scope, name in bindings.written_keys(target):
                if tuple(scope) == bindings.file:
                    yield name


def _js_targets(path, raw, root, calls):
    """Resolve an identifier call or a single unmodified fixture argument."""
    imports = _imports(raw, root, values_only=True)
    if not imports or root.has_error:
        return None
    bindings = JavaScriptBindings(raw, root)
    rebound = set(_module_writes(root, bindings))
    defs = defaultdict(list)
    aliases = Counter()
    for fn in root.named_children:
        if fn.type == "function_declaration" and not fn.has_error:
            defs[fn.child_by_field_name("name").text.decode()].append(fn)
        if fn.type == "import_statement":
            for m in _nodes(fn):
                if m.type == "import_specifier":
                    alias = m.child_by_field_name("alias") or m.child_by_field_name(
                        "name"
                    )
                    if alias:
                        aliases[alias.text.decode()] += 1

    def resolve(j, slot, forward=True):
        node = root.named_descendant_for_byte_range(*calls[j]["range"])
        callee = node.child_by_field_name("function")
        if not callee or callee.type != "identifier":
            return
        name = callee.text.decode()
        if name in rebound or bindings.key(name, callee)[:-1] != bindings.file:
            return
        if name in imports:
            module, symbols = imports[name]
            if (
                aliases[name] != 1
                or len(symbols) != 1
                or not module.startswith((".", "/"))
                or bindings.bound(name, callee)
            ):
                return
            origin = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
            return (symbols[0], slot, origin), ()
        if not forward or len(defs[name]) != 1:
            return
        return passthrough(defs[name][0], slot)

    @cache
    def passthrough(fn, slot):
        params = [
            n
            for n in fn.child_by_field_name("parameters").named_children
            if n.type != "comment"
        ]
        i = int(slot[3:])
        if i >= len(params):
            return
        param = params[i].child_by_field_name("pattern")
        if param is None or param.type != "identifier":
            return
        # A second reference can write through the parameter or escape to
        # another mutator. Neither kind is a transparent forwarding edge.
        refs = []
        for n in _nodes(fn):
            if n.type in {"identifier", "shorthand_property_identifier"}:
                if n.text == b"arguments":
                    return
                if n.text == param.text and n != param:
                    refs.append(n)
        if len(refs) != 1 or bindings.key(param.text.decode(), refs[0]) != bindings.key(
            param.text.decode(), param
        ):
            return
        for k, call in calls.items():
            if tuple(call["scope"][1:]) != tuple(_span(fn)):
                continue
            for arg in call["inputs"]:
                if arg["slot"].startswith("arg") and list(arg["range"]) == _span(
                    refs[0]
                ):
                    consumer = resolve(k, arg["slot"], False)
                    if consumer:
                        # Two wrappers with the same name can bind different
                        # arguments alongside the object under comparison.
                        others = tuple(
                            raw[slice(*a["range"])] for a in call["inputs"] if a != arg
                        )
                        return consumer[0], others

    return resolve


def _collect(index, label, forms, direct, targets):
    """Use the upstream provider slices for forwarded arguments and table rows."""
    program = index.programs[index.ids[label]]
    root = index.roots[label]
    raw = index.raw[label]
    calls = {at[1]: index.calls[at] for at in index.by_label[label]}
    language = _grammar(program["path"])

    @cache
    def record(owner):
        if not owner.has_error:
            return _record(raw, owner)

    py = {}
    if language == ".py" and b"import" in raw and (tree := index.python_tree(label)):
        py = _python_origins(program, tree, index.python_scope_names)

    @cache
    def javascript():
        return _js_targets(program["path"], raw, root, calls)

    for j, call in calls.items():
        api = call["api"]
        binding = py.get(tuple(call["range"]))
        if binding:
            name, _, module = binding
            api = ".".join((*module, name))
            targets[label, j, None] = binding, ()
        args = call["inputs"]
        operands = [root.named_descendant_for_byte_range(*a["range"]) for a in args]
        if any(
            n.type in {"dictionary_splat", "list_splat", "spread_element"}
            or n.has_error
            for n in operands
        ):
            continue
        actuals = tuple(n.text for n in operands)
        if language == ".py":
            forms[language, api, actuals].append((label, j, call["range"]))
        for k, (arg, src) in enumerate(zip(args, call["providers"], strict=True)):
            slot = arg["slot"]
            if not slot.startswith("arg"):
                continue
            subject = language, api, slot
            operand = operands[k]
            other = actuals[:k] + actuals[k + 1 :]
            context = subject, other
            data = record(operand)
            if data:
                if language in (".ts", ".tsx") and (resolve := javascript()):
                    targets[label, j, slot] = resolve(j, slot)
                role, members, children = data
                context = context, role[0], tuple(c.text for c in children)
                form = tuple(_tokens(n) for n in members)
                forms[context, form].append((label, j, _span(operand)))

            entries = {}
            for fact, lo, hi in src["input_relations"]:
                if fact[0] != "field_choice" or not index.live_range(label, (lo, hi)):
                    continue
                field = root.named_descendant_for_byte_range(lo, hi)
                if field.type not in {"jsx_attribute", "pair", "keyword_argument"}:
                    continue
                owner = field.parent
                if owner.type == "jsx_opening_element":
                    owner = owner.parent
                kw = field == operand and field.type == "keyword_argument"
                top = owner == operand or kw
                name = fact[1]
                if not kw and (
                    src["operation_ranges"] and not top or not record(owner)
                ):
                    continue
                row = {
                    "host": label,
                    "call": j,
                    "api": api,
                    "slot": slot,
                    "field": name,
                    "explicit": _value(field),
                    "field_range": [lo, hi],
                    "owner_range": list(call["range"]) if kw else _span(owner),
                }
                if kw:
                    yield row, (language, api, other), None
                    continue
                entries[owner, name] = row, fact[2][0]
                if top:
                    direct[subject, role, name, fact[2][0]].append(
                        (row, _tokens(owner))
                    )
                    idx = members.index(field)
                    yield row, (context, form[:idx] + form[idx + 1 :]), None

            for (owner, name), (row, kind) in entries.items():
                parent = owner.parent
                if parent.type == "pair":
                    parent = parent.parent
                # Omitting a sole member leaves no payload to transplant.
                (_, keys, children), _, _ = record(owner)
                if (parent, name) in entries:
                    row["payload"] = bool(keys - {name} or children)
                    outer = entries[parent, name][0]
                    row["outer"] = {
                        "value": outer["explicit"],
                        "field_range": outer["field_range"],
                        "owner_range": outer["owner_range"],
                    }
                    yield row, None, (subject, record(owner)[0], name, kind)


def _python_defaults(index, path, raw):
    if not (tree := index.python_source(path, raw, index.issues)):
        return
    if any(isinstance(node, ast.alias) and node.name == "*" for node in ast.walk(tree)):
        return
    declared = Counter(name for node in tree.body for name in _bound_names(node))
    lines = raw.splitlines()
    for fn in tree.body:
        if (
            not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            or fn.decorator_list
            or declared[fn.name] != 1
        ):
            continue
        args = fn.args
        named = (*args.args, *args.kwonlyargs)
        positional = [None] * (
            len(args.args) + len(args.posonlyargs) - len(args.defaults)
        ) + args.defaults
        values = positional[len(args.posonlyargs) :] + args.kw_defaults
        for key, value in zip(named, values, strict=True):
            if isinstance(value, ast.Constant) and value.lineno == value.end_lineno:
                text = lines[value.lineno - 1][
                    value.col_offset : value.end_col_offset
                ].decode()
                yield fn.name, None, key.arg, text, key.lineno


def _formal_fields(parameters):
    args = [n for n in parameters.named_children if n.type != "comment"]
    for i, arg in enumerate(args):
        pattern = arg.child_by_field_name("pattern")
        if pattern is None or pattern.type != "object_pattern":
            continue
        for field in pattern.named_children:
            if field.type == "object_assignment_pattern":
                yield (
                    f"arg{i}",
                    field.child_by_field_name("left"),
                    field.child_by_field_name("right"),
                )
            if field.type == "pair_pattern":
                value = field.child_by_field_name("value")
                if value.type == "assignment_pattern":
                    yield (
                        f"arg{i}",
                        field.child_by_field_name("key"),
                        value.child_by_field_name("right"),
                    )


def _matches(path, origin):
    stem = PurePosixPath(path).with_suffix("")
    if isinstance(origin, tuple):
        if _grammar(path) != ".py":
            return False
        if stem.name == "__init__":
            stem = stem.parent
        if origin[0].startswith("/"):
            return stem == PurePosixPath(*origin)
        return stem.parts[-len(origin) :] == origin
    if _grammar(path) not in (".ts", ".tsx"):
        return False
    module = PurePosixPath(origin)
    if _grammar(origin) in (".ts", ".tsx"):
        module = module.with_suffix("")
    return stem == module


def _js_defaults(path, raw):
    root = _parser(_grammar(path)).parse(raw).root_node
    if root.has_error:
        return
    facts = SourceFacts(raw, path)
    rebound = set(_module_writes(root, JavaScriptBindings(raw, root)))
    exports = defaultdict(list)
    for export in root.named_children:
        if export.type != "export_statement" or any(
            c.type == "default" for c in export.children
        ):
            continue
        fn = export.child_by_field_name("declaration")
        if fn and fn.type == "function_declaration":
            exports[fn.child_by_field_name("name").text.decode()].append(fn)
    for name, functions in exports.items():
        if name in rebound or len(functions) != 1:
            continue
        for slot, key, value in _formal_fields(
            functions[0].child_by_field_name("parameters")
        ):
            if facts._scalar(value) is not None:
                yield (
                    name,
                    slot,
                    key.text.decode(),
                    value.text.decode(),
                    key.start_point.row + 1,
                )


def _declarations(index, sources, wanted):
    """Match one module before resolving one declaration and formal inside it."""
    modules = {k[2] for k in wanted}
    paths = Counter()
    definitions = defaultdict(list)
    for path, raw in sources:
        origins = [origin for origin in modules if _matches(path, origin)]
        if not origins:
            continue
        paths.update(origins)
        fields = (
            _python_defaults(index, path, raw)
            if path.endswith(".py")
            else _js_defaults(path, raw)
        )
        for name, slot, key, value, line in fields:
            for origin in origins:
                item = name, slot, origin, key
                if item in wanted:
                    definitions[item].append(
                        {
                            "api": name,
                            "slot": slot,
                            "value": value,
                            "path": path,
                            "line": line,
                        }
                    )
    return {k: v[0] for k, v in definitions.items() if len(v) == 1 and paths[k[2]] == 1}


def input_bindings(index, sources):
    """Find candidate sources, without rewriting instructions or judging priority."""
    forms, direct, targets = defaultdict(list), defaultdict(list), {}
    entries = []
    for label in index.by_label:
        entries.extend(_collect(index, label, forms, direct, targets))
    output, pending = [], []
    for row, form, role in entries:
        if form is not None:
            slot = None if len(form) == 3 else row["slot"]
            target = targets.get((row["host"], row["call"], slot))
            witness = next(
                (
                    v
                    for v in forms[form]
                    if v[0] != row["host"] and targets.get((v[0], v[1], slot)) == target
                ),
                None,
            )
            if witness is None:
                continue
            label, j, owner = witness
            row["witness"] = {
                "label": label,
                "call": j,
                "value": None,
                "field_range": None,
                "owner_range": list(owner),
            }
            if target is not None:
                pending.append((row, (*target[0], row["field"])))
        else:
            # Among equivalent shapes, prefer a small independently usable operand.
            def size(item):
                row, tokens = item
                return (
                    not row["host"].startswith("U"),
                    len(tokens),
                    sum(map(len, tokens)),
                    tokens,
                )

            match = min(
                (
                    (v, tokens)
                    for v, tokens in direct[role]
                    if v["host"] != row["host"] and v["explicit"] != row["explicit"]
                ),
                key=size,
                default=None,
            )
            if match:
                match = match[0]
                row["witness"] = {
                    "label": match["host"],
                    "call": match["call"],
                    "value": match["explicit"],
                    "field_range": match["field_range"],
                    "owner_range": match["owner_range"],
                }
        output.append(row)
    if pending:
        defaults = _declarations(index, sources, {key for _, key in pending})
        for row, key in pending:
            if key in defaults:
                row["default"] = defaults[key]
    return output
