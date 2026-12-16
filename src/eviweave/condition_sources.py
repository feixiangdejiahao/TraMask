"""Look up the interface used by a validation in the trajectory's submitted sources."""

import re
from pathlib import PurePosixPath

from .anchors import DECLARATIONS, SUFFIXES, _parser, changed_lines, source_parse_errors
from .validation_sessions import fragment

_IDENTIFIER = re.compile(r"\b[A-Za-z_]\w{2,}\b")


def _units(node, raw):
    """Top-level declarations and methods. A local function belongs to its caller."""
    if node.type in {"export_statement", "decorated_definition"}:
        inner = node.child_by_field_name("declaration") or node.child_by_field_name(
            "definition"
        )
        if inner is not None:
            yield from _units(inner, raw)
            return
    if node.has_error:
        for child in node.named_children:
            yield from _units(child, raw)
        return
    if node.type in DECLARATIONS | {
        "variable_declarator",
        "method_signature",
        "property_signature",
        "public_field_definition",
    }:
        name = node.child_by_field_name("name")
        if name is not None:
            root = (
                node.parent
                if node.parent.type
                in {"export_statement", "decorated_definition", "lexical_declaration"}
                else node
            )
            if root.parent and root.parent.type == "export_statement":
                root = root.parent
            yield (
                raw[name.start_byte : name.end_byte].decode(),
                root.start_byte,
                root.end_byte,
            )
        if node.type not in {
            "class_definition",
            "class_declaration",
            "interface_declaration",
            "trait_item",
        }:
            return
    for child in node.named_children:
        yield from _units(child, raw)


PROJECTION_BYTES = 8192


def _projection(
    raw, entries, stem, relevant, novelty, names, request, edited, edited_file
):
    """Pick a bounded set of nonoverlapping declarations from one submitted file."""
    selected = []
    # A lexical declaration match must survive the projection's byte limit.
    seen = request & names
    candidates = [e for e in entries if e[2] - e[1] <= PROJECTION_BYTES]
    if not candidates:
        return []
    anchors = {(a, b) for n, a, b in candidates if n in relevant}
    deps = set()
    for n, a, b in entries:
        if n in relevant and b - a <= PROJECTION_BYTES:
            deps.update(_IDENTIFIER.findall(raw[a:b].decode()))

    def score(entry):
        n, a, b = entry
        # Rank edited declarations by the untested interface. For other
        # modules also favor identifiers shared by the issue and a test.
        public = 0
        if not edited_file:
            evidence = set(_IDENTIFIER.findall(raw[a:b].decode()))
            public = len(seen & evidence)
        untested = n not in names and (n in edited or n in deps)
        return (public, n in novelty, untested, n in relevant, a - b, -a)

    for n, a, b in sorted(candidates, key=score, reverse=True):
        if any(x <= a and b <= y for x, y in selected):
            continue
        keep = [(x, y) for x, y in selected if y <= a or x >= b]
        spans = keep + [(a, b)]
        size = sum(y - x + 1 for x, y in spans) - 1
        if size > PROJECTION_BYTES:
            continue
        if (
            stem not in relevant
            and not any(x <= i and j <= y for x, y in spans for i, j in anchors)
            and not any(size + j - i + 1 <= PROJECTION_BYTES for i, j in anchors)
        ):
            continue
        selected = spans
    return sorted(selected)


def interfaces(programs, eligible, sources, submitted, issue, patch, issues):
    """One projection per source module, seeded by its declared names in validation code."""
    changed = changed_lines(patch)
    request = set(_IDENTIFIER.findall(issue))
    edited = set(
        _IDENTIFIER.findall(
            "\n".join(line for line in patch.splitlines() if line.startswith("+"))
        )
    )
    names = {
        name for i in eligible for name in _IDENTIFIER.findall(programs[i]["text"])
    }
    used = {
        p["path"]
        for p in programs
        if p["kind"] in {"repository_test", "formal_test", "registration_unknown"}
    }
    index = {}
    for sid, source in sources.items():
        path = source["path"]
        f = PurePosixPath(path)
        if (
            path in used
            or submitted.get(path) != source["sha256"]
            or f.suffix not in SUFFIXES
            or re.search(r"(^|[/_.-])(?:tests?|specs?)(?:[/_.-]|$)", path)
        ):
            continue
        raw = source["text"].encode()
        root = _parser(f.suffix).parse(raw).root_node
        if root.has_error:
            issues.append({"source": sid, "parse_errors": source_parse_errors(root)})
        entries = list(_units(root, raw))
        exposed = {name for name, _, _ in entries if len(name) > 2}
        if f.stem in names:
            exposed.add(f.stem)
        if exposed & names:
            index[sid] = (entries, exposed)
    by_path = {}
    for source in sources.values():
        path = source["path"]
        if path in used or submitted.get(path) != source["sha256"]:
            continue
        if path.removeprefix("/app/") in changed:
            by_path[path] = set(_IDENTIFIER.findall(source["text"]))
    for sid, (entries, exposed) in index.items():
        source = sources[sid]
        raw = source["text"].encode()
        stem = PurePosixPath(source["path"]).stem
        active = exposed & names
        relevant = active & (request | edited)
        if not relevant:
            continue
        peer = set()
        for file in changed:
            if "/app/" + file == source["path"]:
                continue
            peer.update(by_path.get("/app/" + file, ()))
        novelty = (exposed & (request | peer)) - names
        edited_file = source["path"].removeprefix("/app/") in changed
        selected = _projection(
            raw, entries, stem, relevant, novelty, names, request, edited, edited_file
        )
        if not selected:
            continue
        present = {
            n for n, a, b in entries if any(x <= a and b <= y for x, y in selected)
        }
        bindings = (present | {stem}) & relevant
        if not bindings:
            continue
        p = fragment(
            sid, source, ", ".join(sorted(bindings)), "interface_projection", selected
        )
        p["symbols"] = sorted(bindings)
        p["new_members"] = sorted(present - names)
        p["novelty"] = sorted(present & novelty)
        p["changed"] = edited_file
        yield p
