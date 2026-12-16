"""Transfer an observed producer/reader contrast between factory-built callables."""
import re
from collections import defaultdict

from .anchors import _parser
from .directed_index import _grammar
from .js_public_identity import SUFFIXES, _imports
from .local_edits import apply_edits
from .program_bindings import JavaScriptBindings
from .source_parameter_relations import _nodes


def _field(node, name):
    return node.child_by_field_name(name)


def _name(node):
    return node.text.decode()


def _args(call):
    return [n for n in _field(call, "arguments").named_children if n.type != "comment"]


def _unwrap(n):
    while n is not None and n.type in {"await_expression", "parenthesized_expression"}:
        n = n.named_children[0]
    return n


def _record(obj):
    if obj.type != "object":
        return None
    fields = []
    for pair in obj.named_children:
        if pair.type == "comment":
            continue
        if pair.type != "pair" or _field(pair, "key").type != "property_identifier":
            return None
        value = _field(pair, "value")
        if value.type not in {"string", "number", "true", "false", "null"}:
            return None
        raw = _name(value)
        if value.type == "string" and "\\" in raw:
            return None
        fields.append((_name(_field(pair, "key")), value.type, raw[1:-1] if value.type == "string" else raw))
    return tuple(sorted(fields)) if fields and len({key for key, _, _ in fields}) == len(fields) else None


def _callable_traces(p, host):
    raw = p["text"].encode()
    if not p["path"].endswith(SUFFIXES) or not re.search(rb'\bnew\b', raw):
        return []
    root = _parser(_grammar(p["path"])).parse(raw).root_node
    if root.has_error:
        return []
    imports = _imports(raw, root)
    binding = JavaScriptBindings(raw, root)
    nodes = list(_nodes(root))
    definitions = defaultdict(list)
    assigned = set()
    for n in nodes:
        if n.type in {"assignment_expression", "augmented_assignment_expression", "update_expression"}:
            left = _field(n, "left") or _field(n, "argument")
            assigned.update(binding.written_keys(left))
        if n.type != "variable_declarator" or (rhs := _field(n, "value")) is None:
            continue
        target = _field(n, "name")
        names = target.named_children if target.type == "object_pattern" else [target]
        for item in names:
            if item.type in {"identifier", "shorthand_property_identifier_pattern"}:
                definitions[binding.key(_name(item), n, declaration=True)].append((rhs, item))

    def definition(ident):
        key = binding.key(_name(ident), ident)
        options = definitions.get(key, ())
        if key not in assigned and len(options) == 1 and options[0][0].end_byte <= ident.start_byte:
            return _unwrap(options[0][0])

    def import_of(ident):
        if ident.type == "identifier" and not binding.bound(_name(ident), ident):
            return imports.get(_name(ident))

    def reachable(start):
        todo, seen = [start], set()
        while todo:
            node = todo.pop()
            if node.id in seen:
                continue
            seen.add(node.id)
            yield node
            todo.extend(reversed(node.named_children))
            if node.type == "identifier" and (value := definition(node)) is not None:
                todo.append(value)

    result = []
    for n in nodes:
        if n.type != "call_expression":
            continue
        method = _field(n, "function")
        if method.type != "member_expression" or _args(n):
            continue
        returned = _field(method, "object")
        if returned.type != "identifier" or (invoke := definition(returned)) is None or invoke.type != "call_expression":
            continue
        fn = _field(invoke, "function")
        supplied = _args(invoke)
        if fn.type != "identifier" or len(supplied) != 1 or supplied[0].type != "new_expression":
            continue
        ctor = _field(supplied[0], "constructor")
        if ctor.type != "identifier" or binding.bound(_name(ctor), ctor):
            continue
        ctor_module, ctor_path = import_of(ctor) or ("", [_name(ctor)])
        make = definition(fn)
        if make is None or make.type != "call_expression":
            continue
        factory = _field(make, "function")
        if factory.type != "member_expression" or not (owner := import_of(_field(factory, "object"))):
            continue
        port = (owner[0], _name(_field(factory, "property")), ctor_module, tuple(ctor_path))
        reader = _name(_field(method, "property"))
        actual = n
        while actual.parent and actual.parent.type in {"await_expression", "parenthesized_expression"}:
            actual = actual.parent
        if actual.parent.type != "arguments":
            continue
        check_args = actual.parent
        upstream = list(reachable(make))
        if host:
            # A single constructed response can be returned directly in place
            # of its wrapper. Its source must reach this factory's arguments.
            for ret in upstream:
                if ret.type != "return_statement" or not ret.named_children:
                    continue
                wrapper = _unwrap(ret.named_children[0])
                if wrapper.type != "call_expression":
                    continue
                args = _args(wrapper)
                if len(args) == 1 and args[0].type == "new_expression":
                    site = {
                        name: [node.start_byte, node.end_byte]
                        for name, node in (("wrapper", wrapper), ("value", args[0]), ("read", n))
                    }
                    site["receiver"] = _name(returned)
                    result.append((port, reader, (_name(args[0]), _name(n)), site))
        else:
            # The donor constructs a representation and reads the same record
            # back from the result. Both literal values are inside this material.
            checked = {value for arg in check_args.named_children if (value := _record(arg))}
            for call in upstream:
                if call.type != "call_expression":
                    continue
                fun = _field(call, "function")
                if (fun.type == "member_expression" and _name(_field(fun, "property")) == reader
                        and (source := import_of(_field(fun, "object"))) and source[0] == owner[0]):
                    for arg in _args(call):
                        if _record(arg) in checked:
                            result.append((port, reader, (_name(arg), _name(check_args)), None))
    return result


def callable_reader_pairs(agents, repository):
    hosts = defaultdict(list)
    for p in agents:
        for port, reader, proof, site in _callable_traces(p, True):
            hosts[port].append((p, reader, proof, site))
    if not hosts:
        return []
    offers = {}
    for p in repository:
        if not any(port[0] in p["text"] and port[1] in p["text"] for port in hosts):
            continue
        for port, reader, proof, _ in _callable_traces(p, False):
            for a, earlier, host_proof, site in hosts.get(port, ()):
                if earlier == reader or p["id"] == a["id"]:
                    continue
                offers[a["id"], p["id"]] = dict(A=a["id"], B=p["id"], port=port,
                    source_read=earlier, donor_read=reader, host_evidence=host_proof,
                    donor_evidence=proof, host_site=site,
                    size=len(a["text"].encode()) + len(p["text"].encode()))
    return sorted(offers.values(), key=lambda r: (r["size"], r["A"], r["B"]))


def callable_reader_probe(material, relation):
    """Use the donor's JSON reader on the same request after unwrapping its return value."""
    if material["kind"] != "direct_script" or relation["donor_read"] != "json":
        return None
    raw = material["text"].encode()
    grammar = _grammar(material["path"])
    tree = _parser(grammar).parse(raw).root_node
    site = relation["host_site"]
    lo, hi = site["read"]
    statement = next(n for n in tree.named_children if n.start_byte <= lo < hi <= n.end_byte)
    log = statement.named_children[0]
    if statement.type != "expression_statement" or log.type != "call_expression" or _name(_field(log, "function")) != "console.log":
        return None

    receiver = site["receiver"]
    observe = f'''let ewBody = null;
let ewDecodeError = null;
try {{
  ewBody = await {receiver}.json();
}} catch (error) {{
  if (!(error instanceof SyntaxError)) throw error;
  ewDecodeError = error.name;
}}
emit("combined", "witness", ewReturnedValues.length === 1);
emit("combined", "operands", ewReturnedValues);
emit("combined", "result", {{status: {receiver}.status,
  contentType: {receiver}.headers.get("content-type"), body: ewBody, error: ewDecodeError}});'''
    typed = grammar in {".ts", ".tsx"}
    signature = "<T>(value: T)" if typed else "(value)"
    helper = ("const ewReturnedValues = []" + (" as unknown[]" if typed else "") + ";\n"
              + f"function ewReturned{signature} {{ ewReturnedValues.push(value); return value; }}")
    captured = f'ewReturned({relation["host_evidence"][0]})'
    edited = {}
    for variant, target in (("original", site["value"]), ("transferred", site["wrapper"])):
        code = apply_edits(raw, [
            {"range": target, "before": raw[slice(*target)].decode(), "replacement": captured},
            {"range": [statement.start_byte, statement.end_byte], "before": _name(statement), "replacement": observe},
        ])
        root = _parser(grammar).parse(code).root_node
        if root.has_error:
            return None
        preamble, body = [], [helper]
        for node in root.named_children:
            (preamble if node.type == "import_statement" else body).append(_name(node))
        edited[variant] = "\n".join(preamble), "\n".join(body)
    return edited
