"""Prove an equal-magnitude raw-order contrast from recorded Go material."""

import re
from collections import defaultdict
from fractions import Fraction
from pathlib import PurePosixPath
from eviweave.anchors import _parser
from eviweave.go_fixture_bindings import _children, _nodes, _span, _unwrap
from eviweave.program_bindings import GoBindings
from eviweave.regions import _decode_literal


TERM = re.compile(r"([0-9]+)([a-z]+)")


STRING = {"interpreted_string_literal", "raw_string_literal"}


REQUIRE = "github.com/stretchr/testify/require"


TICKS = {
    "Nanosecond": 1,
    "Microsecond": 10**3,
    "Millisecond": 10**6,
    "Second": 10**9,
    "Minute": 60 * 10**9,
    "Hour": 60 * 60 * 10**9,
}


def field(node, name):
    return node.child_by_field_name(name)


def spelling(node):
    return node.text.decode()


class Source:
    def __init__(self, sid, record):
        self.sid = sid
        self.record = record
        self.path = record["path"]
        self.raw = record["text"].encode()
        self.root = _parser(".go").parse(self.raw).root_node
        self.nodes = tuple(_nodes(self.root))
        self.bindings = GoBindings(self.raw, self.root)
        self.package = next(
            spelling(node.named_children[0])
            for node in self.root.named_children
            if node.type == "package_clause"
        )
        self.imports = {}
        self.functions = {}
        self.variables = {}
        for node in self.nodes:
            if node.type == "import_spec":
                path = self.string(field(node, "path"))
                name = field(node, "name")
                self.imports[
                    spelling(name) if name is not None else PurePosixPath(path).name
                ] = path
            elif node.type == "function_declaration":
                self.functions[spelling(field(node, "name"))] = node
            elif node.type == "var_spec" and node.parent.parent == self.root:
                for name in node.children_by_field_name("name"):
                    self.variables[spelling(name)] = node

    def string(self, node):
        if node.type in STRING:
            value, _, _, reason = _decode_literal(self.raw, node, ".go")
            return None if reason else value.decode()
        return None

    def source_scope(self, node):
        name = spelling(node)
        return self.bindings.key(name, node) == (*self.bindings.file, name)

    def receipt(self, node):
        return {
            "source": self.sid,
            "path": self.path,
            "sha256": self.record["sha256"],
            "range": _span(node),
            "quote": spelling(node),
        }


def unpack_call(node):
    if node.type != "call_expression":
        return None, ()
    return field(node, "function"), _children(field(node, "arguments"))


def direct_call(source, node):
    name, arguments = unpack_call(node)
    if name is not None and name.type == "identifier" and source.source_scope(name):
        return spelling(name), arguments
    return None, ()


def assertion(source, node):
    name, arguments = unpack_call(node)
    if name is None or name.type != "selector_expression":
        return None, ()
    receiver = field(name, "operand")
    if (
        receiver.type != "identifier"
        or not source.source_scope(receiver)
        or source.imports.get(spelling(receiver)) != REQUIRE
    ):
        return None, ()
    return spelling(field(name, "field")), arguments


def struct_range(loop):
    if loop.type != "for_statement":
        return None
    clause = next(
        (node for node in loop.named_children if node.type == "range_clause"), None
    )
    if clause is None:
        return None
    rows = field(clause, "right")
    if rows.type != "composite_literal":
        return None
    kind = field(rows, "type")
    element = field(kind, "element") if kind.type == "slice_type" else None
    if element is None or element.type != "struct_type":
        return None
    receivers = _children(field(clause, "left"))
    if len(receivers) != 2 or receivers[1].type != "identifier":
        return None
    fields = [
        spelling(name)
        for declaration in _children(element.named_children[0])
        for name in declaration.children_by_field_name("name")
    ]
    records = []
    for wrapped in _children(field(rows, "body")):
        values = [_unwrap(node) for node in _children(_unwrap(wrapped))]
        if len(values) != len(fields) or any(
            node.type == "keyed_element" for node in values
        ):
            return None
        records.append(dict(zip(fields, values, strict=True)))
    return receivers[1], records


def slot(source, node, receiver):
    if node.type != "selector_expression":
        return None
    owner = field(node, "operand")
    if owner.type != "identifier" or spelling(owner) != spelling(receiver):
        return None
    owner_key = source.bindings.key(spelling(owner), owner)
    return (
        spelling(field(node, "field"))
        if owner_key
        == source.bindings.key(spelling(receiver), receiver, declaration=True)
        else None
    )


def bound_calls(loop):
    body = field(loop, "body")
    if not body.named_children:
        return ()
    statements = _children(body.named_children[0])
    if any(
        stmt.type != "expression_statement"
        or stmt.named_children[0].type != "call_expression"
        for stmt in statements
    ):
        return ()
    return [stmt.named_children[0] for stmt in statements]


def test_profiles(source, function):
    """Support straight-line equality or classification assertions in literal rows."""
    for loop in _nodes(field(function, "body")):
        table = struct_range(loop)
        if table is None:
            continue
        receiver, rows = table
        comparisons, zero, classifications = {}, {}, []
        for node in bound_calls(loop):
            kind, args = assertion(source, node)
            if kind in {"Zero", "Zerof"} and len(args) > 1:
                method, inputs = unpack_call(args[1])
                if (
                    method is None
                    or method.type != "selector_expression"
                    or len(inputs) != 1
                ):
                    continue
                normalizer, left = direct_call(source, field(method, "operand"))
                right_normalizer, right = direct_call(source, inputs[0])
                if (
                    normalizer
                    and normalizer == right_normalizer
                    and len(left) == len(right) == 1
                ):
                    fields = tuple(
                        slot(source, value, receiver) for value in (left[0], right[0])
                    )
                    if all(fields) and fields[0] != fields[1]:
                        zero[fields] = (
                            normalizer,
                            spelling(field(method, "field")),
                            node,
                        )
            if kind not in {"Equal", "Equalf"} or len(args) < 3:
                continue
            assert_left, assert_right = args[1:3]
            expected, left = direct_call(source, assert_left)
            observed, right = direct_call(source, assert_right)
            if (
                expected
                and observed
                and expected != observed
                and len(left) == len(right) == 2
            ):
                fields = tuple(slot(source, value, receiver) for value in left)
                if all(fields) and fields == tuple(
                    slot(source, value, receiver) for value in right
                ):
                    comparisons[fields] = expected, observed, node
            if assert_right.type == "selector_expression":
                normalize, actual = direct_call(source, field(assert_right, "operand"))
                wanted_field = slot(source, assert_left, receiver)
                if normalize and len(actual) == 1 and wanted_field:
                    input_field = slot(source, actual[0], receiver)
                    if input_field:
                        for row in rows:
                            value = source.string(row[input_field])
                            tag = row[wanted_field]
                            if (
                                value
                                and tag.type == "identifier"
                                and source.source_scope(tag)
                            ):
                                classifications.append(
                                    (
                                        normalize,
                                        spelling(field(assert_right, "field")),
                                        value,
                                        spelling(tag),
                                        row[input_field],
                                        tag,
                                        node,
                                    )
                                )
        for fields in sorted(comparisons.keys() & zero.keys()):
            expected, observed, check = comparisons[fields]
            normalize, compare, equal = zero[fields]
            reverse = comparisons.get(fields[::-1])
            if (
                reverse
                and reverse[:2] == (expected, observed)
                and equal.start_byte < check.start_byte
            ):
                yield (
                    "tie",
                    (
                        expected,
                        observed,
                        normalize,
                        compare,
                        fields,
                        rows,
                        [equal, check, reverse[2]],
                    ),
                )
        for classification in classifications:
            yield "classification", classification


def ordered_inputs(source, function, comparator):
    """Resolve the original string slice cloned before an asserted sort."""
    body = list(_nodes(field(function, "body")))
    for call in body:
        target, operands = unpack_call(call)
        if target is None or target.type != "selector_expression" or len(operands) != 2:
            continue
        owner = field(target, "operand")
        if (
            spelling(field(target, "field")) != "SortFunc"
            or source.imports.get(spelling(owner)) != "slices"
            or not source.source_scope(owner)
            or spelling(operands[1]) != comparator
            or not source.source_scope(operands[1])
        ):
            continue
        selected = operands[0]
        if selected.type != "identifier":
            continue
        selected_key = source.bindings.key(spelling(selected), selected)
        for stmt in body:
            if (
                stmt.type != "short_var_declaration"
                or stmt.start_byte >= call.start_byte
            ):
                continue
            lhs, rhs = (_children(field(stmt, key)) for key in ("left", "right"))
            if (
                len(lhs) != 1
                or len(rhs) != 1
                or lhs[0].type != "identifier"
                or source.bindings.key(spelling(lhs[0]), lhs[0], declaration=True)
                != selected_key
            ):
                continue
            clone, args = unpack_call(rhs[0])
            if (
                clone is None
                or clone.type != "selector_expression"
                or spelling(field(clone, "field")) != "Clone"
                or len(args) != 1
            ):
                continue
            alias, key = field(clone, "operand"), args[0]
            if (
                source.imports.get(spelling(alias)) != "slices"
                or not source.source_scope(alias)
                or key.type != "identifier"
            ):
                continue
            name = spelling(key)
            key_scope = source.bindings.key(name, key)
            definition = (
                source.variables.get(name) if source.source_scope(key) else None
            )
            if definition is None:
                for candidate in body:
                    if (
                        candidate.start_byte >= stmt.start_byte
                        or candidate.type != "short_var_declaration"
                    ):
                        continue
                    left = _children(field(candidate, "left"))
                    if (
                        len(left) == 1
                        and left[0].type == "identifier"
                        and source.bindings.key(
                            spelling(left[0]), left[0], declaration=True
                        )
                        == key_scope
                    ):
                        definition = candidate
                        break
            if definition is None:
                continue
            for assertion_node in body:
                if assertion_node.start_byte <= call.start_byte:
                    continue
                kind, args = assertion(source, assertion_node)
                if (
                    kind != "Equal"
                    or len(args) != 3
                    or args[1].type != "identifier"
                    or source.bindings.key(spelling(args[1]), args[1]) != key_scope
                    or args[2].type != "identifier"
                    or source.bindings.key(spelling(args[2]), args[2]) != selected_key
                ):
                    continue
                value = _unwrap(
                    field(definition, "value") or field(definition, "right")
                )
                if (
                    value.type != "composite_literal"
                    or spelling(field(value, "type")) != "[]string"
                ):
                    continue
                for element in _children(field(value, "body")):
                    text_node = _unwrap(element)
                    text = source.string(text_node)
                    if text is not None:
                        yield text, text_node, definition, stmt, call, assertion_node


def exact_multiplier(source, node):
    node = _unwrap(node)
    if node.type in {"int_literal", "float_literal"}:
        return Fraction(spelling(node).replace("_", ""))
    if node.type == "selector_expression":
        package = field(node, "operand")
        if source.imports.get(spelling(package)) == "time" and source.source_scope(
            package
        ):
            return TICKS.get(spelling(field(node, "field")))
    if node.type == "binary_expression" and spelling(field(node, "operator")) == "*":
        left, right = (
            exact_multiplier(source, field(node, operand))
            for operand in ("left", "right")
        )
        return None if left is None or right is None else left * right
    name, args = unpack_call(node)
    if name is not None and len(args) == 1:
        if (
            name.type == "identifier"
            and spelling(name) in {"int64", "uint64"}
            and source.source_scope(name)
            and spelling(name) not in source.functions
            and spelling(name) not in source.variables
        ):
            return exact_multiplier(source, args[0])
        if name.type == "selector_expression":
            owner = field(name, "operand")
            if (
                source.imports.get(spelling(owner)) == "math/big"
                and source.source_scope(owner)
                and spelling(field(name, "field")) == "NewFloat"
            ):
                value = exact_multiplier(source, args[0])
                if value is not None and Fraction(float(value)) == value:
                    return value
    return None


def unit_maps(source):
    for name, definition in source.variables.items():
        value = (
            _unwrap(field(definition, "value"))
            if field(definition, "value") is not None
            else None
        )
        if (
            value is None
            or value.type != "composite_literal"
            or field(value, "type").type != "map_type"
        ):
            continue
        if spelling(field(field(value, "type"), "key")) != "string":
            continue
        units, positions = {}, {}
        for item in _children(field(value, "body")):
            key = source.string(_unwrap(field(item, "key")))
            size = _unwrap(field(item, "value"))
            if size.type == "literal_value" and len(size.named_children) == 2:
                position, size = (_unwrap(node) for node in size.named_children)
                if position.type != "int_literal":
                    break
                positions[key] = int(spelling(position))
            amount = exact_multiplier(source, size)
            if not key or amount is None or amount <= 0 or amount.denominator != 1:
                break
            units[key] = int(amount)
        else:
            if len(units) > 1:
                yield name, definition, units, positions


def normalized(value, units, positions):
    """Evaluate the decreasing sequence of ASCII unsigned integer terms."""
    terms, previous, cursor, total = [], 0, 0, 0
    for match in TERM.finditer(value):
        magnitude, unit = match.groups()
        if (
            match.start() != cursor
            or unit not in units
            or unit not in positions
            or positions[unit] <= previous
        ):
            return None
        coefficient = int(magnitude)
        total += coefficient * units[unit]
        if total > 2**63 - 1:
            return None
        terms.append((coefficient, unit, units[unit]))
        previous, cursor = positions[unit], match.end()
    return (total, terms) if cursor == len(value) and terms else None


def compact(source, node, *, packages=()):
    """Normalize whitespace and mark requested package selectors by resolved import."""
    spans = []
    for child in _nodes(node):
        if child.type == "comment":
            spans.append((child.start_byte, child.end_byte, b""))
        elif packages and child.type == "selector_expression":
            owner = field(child, "operand")
            if owner.type == "identifier" and source.source_scope(owner):
                package = source.imports.get(spelling(owner))
                if package in packages:
                    spans.append((owner.start_byte, owner.end_byte, b"@" + package.encode()))
    start = node.start_byte
    parts = []
    for lo, hi, replacement in sorted(spans):
        parts.extend((source.raw[start:lo], replacement))
        start = hi
    parts.append(source.raw[start:node.end_byte])
    return re.sub(r"\s+", "", b"".join(parts).decode())


def decimal_digit(source, name):
    declaration = source.functions.get(name)
    if declaration is None:
        return None
    body = compact(source, field(declaration, "body"))
    return declaration if re.fullmatch(r"\{return(\w+)>='0'&&\1<='9'\}", body) else None


def integer_duration_model(source):
    """Recognize the ordered-term loop and the exact table it reads."""
    if "strconv" not in source.imports.values():
        return None
    names = r"([A-Za-z_]\w*)"
    for name, table, units, positions in unit_maps(source):
        if len(positions) != len(units) or len(set(positions.values())) != len(
            positions
        ):
            continue
        for declaration in source.functions.values():
            body = compact(source, field(declaration, "body"), packages={"strconv"})
            read = re.search(
                r"(?P<u>\w+),\w+:=" + re.escape(name) + r"\[(?P<key>\w+)\]", body
            )
            parse = re.search(
                names
                + r",\w+:=@strconv\.ParseUint\((\w+)\[:(\w+)\],10,0\)",
                body,
            )
            if read is None or parse is None:
                continue
            coeff, raw, index = parse.groups()
            unit, key = read.groups()
            loop = re.search(r"for" + raw + r'!=""\{', body)
            addition = re.search(
                names + r"\+=" + coeff + r"\*" + unit + r"\.(\w+?)(?=if\w+>)", body
            )
            pos = re.search(r"if" + unit + r"\.(\w+)<=([A-Za-z_]\w*)\{return0,", body)
            if loop is None or addition is None or pos is None:
                continue
            total, factor = addition.groups()
            position, previous = pos.groups()
            scan = re.search(
                r"for;"
                + index
                + r"<len\("
                + raw
                + r"\)&&([A-Za-z_]\w*)\("
                + raw
                + r"\["
                + index
                + r"\]\);"
                + index
                + r"\+\+\{\}",
                body,
            )
            digit = None if scan is None else decimal_digit(source, scan[1])
            if digit is None or not re.search(
                r"for"
                + index
                + r"=0;"
                + index
                + r"<len\("
                + raw
                + r"\)&&!"
                + scan[1]
                + r"\("
                + raw
                + r"\["
                + index
                + r"\]\);"
                + index
                + r"\+\+\{\}",
                body,
            ):
                continue
            checks = [
                f"{raw}={raw}[{index}:]",
                f"{key}:={raw}[:{index}]",
                f"{previous}={unit}.{position}",
                f"if{total}>1<<63-1{{return0,",
            ]
            if (
                loop.start()
                < parse.start()
                < read.start()
                < pos.start()
                < addition.start()
                and all(check in body for check in checks)
                and re.search(r"return[A-Za-z_]\w*\(" + total + r"\),nil\}$", body)
                and f"if{coeff}>1<<63/{unit}.{factor}{{return0," in body
                and f"var{total}uint64" in body
                and re.search(r"\b" + previous + r" := 0\b", spelling(declaration))
            ):
                return {
                    "source": source,
                    "unit_table": table,
                    "parser": declaration,
                    "digit": digit,
                    "units": units,
                    "positions": positions,
                }
    return None


def module_pins(sid, row):
    """Index require directives, excluding versions replaced or excluded by this module."""
    pins, omitted = {}, set()
    section = None
    for line in re.finditer(rb"(?m)^[^\r\n]+", row["text"].encode()):
        content = line[0].partition(b"//")[0].rstrip()
        words = content.decode().split()
        if not words:
            continue
        if words == [")"]:
            section = None
            continue
        if section is None and words[-1] == "(":
            section = words[0]
            continue
        directive, spec = (section, words) if section else (words[0], words[1:])
        if directive == "require" and len(spec) == 2:
            module, version = spec
            pins[module] = (version, {
                "source": sid, "path": row["path"], "sha256": row["sha256"],
                "range": (line.start(), line.start() + len(content)), "quote": content.decode(),
            })
        elif directive == "exclude" and len(spec) == 2:
            omitted.add(tuple(spec))
        elif directive == "replace" and "=>" in spec:
            original = spec[:spec.index("=>")]
            omitted.add((original[0], original[1] if len(original) == 2 else None))
    for module, (version, _) in pins.copy().items():
        if (module, None) in omitted or (module, version) in omitted:
            pins[module] = None
    return pins


def imported_model_packages(inputs, folders):
    """Index exact pinned cache directories for packages imported by submitted Go files."""
    def cache_name(name):
        return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), name)

    submitted = {
        row["path"]: (sid, row) for sid, row in inputs["sources"].items()
        if inputs["submitted"].get(row["path"]) == row["sha256"]
    }
    packages = defaultdict(dict)
    for folder in sorted(folders):
        owner = next((submitted[str(parent / "go.mod")] for parent in (folder, *folder.parents)
                      if str(parent / "go.mod") in submitted), None)
        if owner is None:
            continue
        pins = module_pins(*owner)
        # Keep the first source receipt per imported package in stable path order.
        for path, (sid, row) in sorted(submitted.items()):
            if not path.endswith(".go") or PurePosixPath(path).parent != folder:
                continue
            raw = row["text"].encode()
            root = _parser(".go").parse(raw).root_node
            for declaration in root.named_children:
                if declaration.type != "import_declaration":
                    continue
                for spec in _nodes(declaration):
                    if spec.type != "import_spec":
                        continue
                    literal = field(spec, "path")
                    value, _, _, reason = _decode_literal(raw, literal, ".go")
                    if reason:
                        continue
                    package = PurePosixPath(value.decode())
                    module = next((str(p) for p in (package, *package.parents) if str(p) in pins), None)
                    if pins.get(module) is None:
                        continue
                    version, pin = pins[module]
                    # Go escapes uppercase module and version letters in the module cache.
                    suffix = cache_name(version) + str(package)[len(module):]
                    packages[suffix].setdefault(cache_name(module), (pin, {
                        "source": sid, "path": path, "sha256": row["sha256"],
                        "range": _span(spec), "quote": spelling(spec),
                    }))
    return packages


def pin_models(manifest, source_versions, inputs, folders):
    from eviweave.blobs import BlobStore

    sources, found = {}, []
    packages = imported_model_packages(inputs, folders)
    if not packages:
        return found, sources
    store = BlobStore(manifest.parent / "blobs")
    for i, item in enumerate(source_versions):
        path = item["path"]
        if not path.endswith(".go") or path.endswith("_test.go"):
            continue
        base, _, suffix = path.rsplit("/", 1)[0].rpartition("@")
        receipt = next((receipt for module, receipt in packages.get(suffix, {}).items()
                        if base.endswith("/" + module)), None)
        if receipt is None:
            continue
        raw = store.read(item["sha256"])
        if b"ParseUint" not in raw or b"+=" not in raw:
            continue
        sid = f"{manifest}#/source_versions/{i}"
        row = {**item, "text": raw.decode()}
        source = Source(sid, row)
        model = integer_duration_model(source)
        if model is not None:
            found.append({**model, "pin": receipt[0], "package_import": receipt[1]})
            sources[sid] = row
    return found, sources


def payload(offer):
    """Close the donor with the exact source ranges supplying the substitution."""
    a, b = (dict(offer[role]) for role in ("A", "B"))
    for program in (a, b):
        program.update(agent_eligible=True, agent_carrier_ids=program["carrier_ids"])
    evidence = offer["proof"]["evidence"]
    parts = defaultdict(set)
    for role in offer.get(
        "support_roles",
        (
            "single",
            "ordered_capture",
            "ordered_fixture",
            "implementation",
            "normalization",
        ),
    ):
        receipts = evidence[role]
        if isinstance(receipts, dict):
            receipts = [receipts]
        for row in receipts:
            parts[row["source"]].add(tuple(row["range"]))
    original_parts = b["parts"]
    for part in original_parts:
        parts[part["source"]].update(tuple(span) for span in part["ranges"])
    b["parts"] = [
        {"source": sid, "ranges": sorted(spans)} for sid, spans in sorted(parts.items())
    ]
    b["support_sources"] = sorted(set(b["support_sources"]) | parts.keys())
    return a, b
