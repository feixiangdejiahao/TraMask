"""Expose concrete uses and observations of the ranked pairs to the constructor."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable
from pathlib import PurePosixPath
from typing import Any

from .anchors import (
    IDENTIFIER,
    JS_REGISTRATION_NAMES,
    SUFFIXES,
    _call_name,
    _parser,
    test_path,
)
from .js_public_identity import _imports
from .probe import JS_EMITTED, is_non_prod_source_path

_JS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
_USAGE_PATH = re.compile(
    r"""\b(?:from|import(?:\s*\()?|require(?:\.resolve)?\s*\()\s*(['"`])"""
    r"(?P<module>(?:\.\.?/|/app/)[\w@.$/-]+)\1"
    r"|(?<![\w@.$/-])(?P<file>(?:/app/)?(?:[\w@-][\w@.$-]*/)*[\w$-][\w$.-]*\.[cm]?[jt]sx?)(?![\w@.$/-])"
)


def sibling_test_paths(slot_dest: str, submitted_patch: str) -> list[str]:
    """Return the post-change paths of tests that share the slot's import directory."""
    slot = PurePosixPath(slot_dest).relative_to("/app")
    if slot.suffix not in SUFFIXES:
        return []
    suffixes = _JS if slot.suffix in _JS else (slot.suffix,)
    test_dir = PurePosixPath(*(p.strip("_") for p in slot.parent.parts))
    paths = re.findall(
        r"(?m)^(?:--- (?:a/.+|/dev/null)\n\+\+\+ b/|rename to |copy to )([^\t\n]+)",
        submitted_patch,
    )
    return sorted(
        path
        for path in set(paths)
        if PurePosixPath(path).parent == slot.parent
        and path.endswith(suffixes)
        and not path.endswith((".d.ts", ".d.cts", ".d.mts"))
        and test_path(str(test_dir / PurePosixPath(path).name))
    )


def sibling_example(sources: dict[str, str], query: str, *, budget: int = 5400) -> str:
    return sibling_examples(sources, [query], budget=budget)[0]


def sibling_examples(sources, queries, *, budget):
    """Find each slot's own best call in one pass over the case's source trees."""

    def words(text):
        return {w.lower() for w in IDENTIFIER.findall(text) if len(w) >= 3}

    wanted = [words(q) for q in queries]
    best = [(0, 0)] * len(queries)
    selected = [None] * len(queries)
    for path, source in sorted(sources.items()):
        raw = source.encode()
        lines = source.splitlines(keepends=True)
        stack = [_parser(PurePosixPath(path).suffix).parse(raw).root_node]
        while stack:
            node = stack.pop()
            stack.extend(reversed(node.named_children))
            if node.type not in {"call", "call_expression", "new_expression"}:
                continue
            name = _call_name(raw, node)
            if not name or name == "require" or name in JS_REGISTRATION_NAMES:
                continue
            nearby = words("\n".join(node.text.decode().splitlines()[:6]))
            name = name.lower()
            for i, terms in enumerate(wanted):
                score = (int(name in terms), len(terms & nearby))
                if score > best[i]:
                    best[i] = score
                    selected[i] = path, lines, node.start_point.row
    return [
        _call_excerpt(sources, match, budget) if match else "" for match in selected
    ]


def _call_excerpt(sources, match, budget):
    path, lines, row = match
    title = f"--- {path}\n"
    room = budget - len(title)
    if len(sources[path]) <= room:
        return title + sources[path]
    marker = "[... excerpt omitted ...]\n"
    room -= len(marker) + len(lines[row])
    if room < 0:
        return ""
    # Reserve the call before retaining the opening third of the excerpt.
    # Expand from the call in both directions, never skipping intervening lines.
    head, opening = 0, room // 3
    while head < row and opening > 0 and len(lines[head]) <= room:
        opening -= len(lines[head])
        room -= len(lines[head])
        head += 1
    start, stop = row, row + 1
    while start > head or stop < len(lines):
        if start > head and len(lines[start - 1]) <= room:
            start -= 1
            room -= len(lines[start])
        if stop < len(lines) and len(lines[stop]) <= room:
            room -= len(lines[stop])
            stop += 1
        elif start == head or len(lines[start - 1]) > room:
            break
    gap = marker if start > head else ""
    return title + "".join(lines[:head]) + gap + "".join(lines[start:stop])


def project_imports(
    slot_dest: str, base_paths: Iterable[str], usage: str, *, budget: int | None = None
) -> str:
    """Show possible base bindings. Excerpts may have lost their original directory."""
    if not slot_dest.endswith(_JS):
        return ""
    directory = PurePosixPath(slot_dest).relative_to("/app").parent
    refs = {}
    for match in _USAGE_PATH.finditer(usage):
        ref = match["module"] or match["file"]
        path = posixpath.normpath(ref.removeprefix("/app/"))
        refs[ref] = re.sub(r"^(?:\.\./)+", "", path)
    if not refs:
        return ""
    title = "Possible paths (usage -> base source -> relative to test slot)"
    size = len(title)
    rows = []
    for source in sorted(base_paths):
        if not source.endswith(_JS) or source.endswith((".d.ts", ".d.cts", ".d.mts")):
            continue
        if is_non_prod_source_path(source):
            continue
        stem, ext = posixpath.splitext(source)
        # Keep the observed JS spelling for a TS source. Expand directory
        # imports to their index so a sibling module cannot shadow them.
        aliases = {source: source, stem: stem}
        if ext in JS_EMITTED:
            emitted = stem + JS_EMITTED[ext]
            aliases[emitted] = emitted
        if stem.endswith("/index"):
            aliases[posixpath.dirname(stem)] = stem
        for ref, suffix in refs.items():
            relative = ref.startswith(("./", "../"))
            for name, entry in aliases.items():
                if name == suffix or (relative and name.endswith("/" + suffix)):
                    path = posixpath.relpath(entry, directory)
                    if not path.startswith("../"):
                        path = "./" + path
                    row = f"{ref} -> {source} -> {path}"
                    # A partial path can send the writer to a different module.
                    if budget is None or size + 1 + len(row) <= budget:
                        rows.append(row)
                        size += 1 + len(row)
                    break
    if not rows:
        return ""
    return "\n".join([title, *rows])


def _explicit_exports(source: str, suffix: str) -> set[str] | None:
    """A closed ESM export list, or unknown for e.g. wildcard re-exports and CJS."""
    root = _parser(suffix).parse(source.encode()).root_node
    if root.has_error:
        return None
    names = set()
    for stmt in root.named_children:
        if stmt.type != "export_statement":
            continue
        if any(t.type == "default" for t in stmt.children):
            names.add("default")
        elif decl := stmt.child_by_field_name("declaration"):
            items = (decl,)
            if decl.type in {"lexical_declaration", "variable_declaration"}:
                items = decl.named_children
            for item in items:
                name = item.child_by_field_name("name")
                if not name or name.type not in {"identifier", "type_identifier"}:
                    return None
                names.add(name.text.decode())
        else:
            clause = next(
                (n for n in stmt.named_children if n.type == "export_clause"), None
            )
            if clause is None:
                return None
            for spec in clause.named_children:
                if spec.type == "export_specifier":
                    name = spec.child_by_field_name(
                        "alias"
                    ) or spec.child_by_field_name("name")
                    names.add(name.text.decode().strip("\"'"))
    return names or None


def check_module_imports(
    slot_dest: str,
    imports: str,
    read_delivered: Callable[[str], str | None],
    changed: Iterable[str] = (),
) -> str | None:
    """Reject a provably wrong named binding on an unchanged local entry point."""
    if not imports or not slot_dest.endswith(_JS):
        return None
    raw = imports.encode()
    root = _parser(PurePosixPath(slot_dest).suffix).parse(raw).root_node
    by_module: dict[str, set[str]] = {}
    for module, names in _imports(raw, root, values_only=True).values():
        if names and module.startswith(("./", "../", "/app/")) and module.endswith(_JS):
            by_module.setdefault(module, set()).update(names)
    for module, names in by_module.items():
        path = posixpath.normpath(posixpath.join(posixpath.dirname(slot_dest), module))
        if not path.startswith("/app/") or path[5:] in changed:
            # An absent export in a modified file can itself be the target defect.
            continue
        source = read_delivered(path[5:])
        if source is None:
            continue  # Emitted JS paths can resolve to TypeScript at runtime.
        exports = _explicit_exports(source, PurePosixPath(path).suffix)
        if exports is not None and (missing := names - exports):
            hint = f"Available exports: {', '.join(sorted(exports))}."
            if exports == {"default"}:
                hint = f"Only a default export. Use import api from '{module}' and the public API on api, or use a named import from its original module."
            return f"{module} has no named export {', '.join(sorted(missing))}. {hint}"
    return None


def _connections(edges):
    links = {}
    for edge in edges:
        for call in edge.get("calls", ()):
            links[call["name"]] = None
        for use in edge.get("uses", ()):
            links[f"{use['provider']} -> {use['target']}({use['slot']})"] = None
        if "target" in edge:
            links[f"{edge['relation']} {edge['target']}"] = None
    return ", ".join(list(links)[:6])


def _excerpt(code: str, limit: int) -> str:
    if len(code) <= limit:
        return code
    head = code[: limit * 2 // 3]
    tail = code[-(limit // 3) :]
    head = head.rsplit("\n", 1)[0]
    tail = tail.split("\n", 1)[-1]
    return f"{head}\n[... excerpt omitted ...]\n{tail}"


def fragment_text(tag, kind, path, name, code, limit):
    return f"--- {tag} {kind} {path} {name}\n{_excerpt(code, limit)}"


def project_uses(pairs: list[dict[str, Any]], outputs: dict[str, str]) -> str:
    """Share identical source and run excerpts across pairs, retaining the original ranks."""
    fragments = {}
    calls = {}
    rows = []
    for pair in pairs:
        sides = []
        for side in "AB":
            part = pair.get(side, {})
            path, code = part.get("path", ""), part.get("text", "")
            key = (path, code)
            if key not in fragments:
                tag = f"U{len(fragments) + 1}"
                fragments[key] = (tag, part.get("kind", ""), part.get("name", ""))
            refs = list(
                dict.fromkeys(
                    ref.split(":")[0] for ref in part.get("execution_refs", ())
                )
            )
            used = []
            for ref in dict.fromkeys(refs[:1] + refs[-1:]):
                if ref in outputs:
                    calls[ref] = outputs[ref]
                    used.append(ref)
            label = fragments[key][0]
            sides.append(f"{side}={label}" + (f" @{','.join(used)}" if used else ""))
        link = _connections(pair.get("code_connections", ()))
        rows.append(f"[P{pair['rank']} | {' '.join(sides)}] {link}".rstrip())
    for (path, code), (tag, kind, name) in fragments.items():
        rows.append(
            fragment_text(
                tag, kind, path, name, code, 6000 if len(pairs) == 1 else 2600
            )
        )
    if calls:
        rows.append(
            "Historical command outputs (may cover other tests in the same command, may precede later source edits):"
        )
        rows.extend(f"@{ref} {_excerpt(out, 540)}" for ref, out in calls.items())
    return "\n".join(rows)


def project_source_excerpts(pairs):
    """Share one archived source span across uses, keeping its pair and side."""
    spans = {}
    for pair in pairs:
        for side in "AB":
            for file in pair[side]["excerpts"]:
                for span in file["spans"]:
                    start, stop = span["bytes"]
                    key = file["path"], file["sha256"], start, stop
                    text, owners = spans.setdefault(key, (span["text"], {}))
                    if text != span["text"]:
                        raise ValueError(f"Conflicting source excerpts for {key}")
                    owners[f"P{pair['rank']}.{side}"] = None
    return "\n".join(
        f"--- {', '.join(owners)} {path} {version[:12]} bytes [{start},{stop})\n{text}"
        for (path, version, start, stop), (text, owners) in spans.items()
    )
