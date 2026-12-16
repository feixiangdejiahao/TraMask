"""Complete a selected use with a source-backed alternative, within the pair budget."""

import os
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from pathlib import PurePosixPath

from .anchors import STRINGS, SUFFIXES, _call_name, _parser, changed_lines
from .cited_examples import citations, example
from .condition_sources import PROJECTION_BYTES
from .directed_index import CALLS, _aliases
from .program_ranking import WORDS, _terms
from .usage_variants import attachment_sites, proposals
from .validation_sessions import fragment

_WORD = re.compile(r"\b[A-Za-z_]\w{2,}\b")
_TEST = re.compile(r"(?:^|[/_.-])(?:tests?|specs?|fixtures?|testdata)(?:[/_.-]|$)")
usage_test_path = _TEST.search
_ENUM = re.compile(r"""[\[{]((?:[\s'"]*[\w-]+[\s'"]*,)+[\s'"]*[\w-]*[\s'"]*)[\]}]""")
_LITERAL = re.compile(r"""["']([\w-]+)["']""")
_SLOT = re.compile(r"\b([\w-]+)\s*([({\[])")
_VALIDATIONS = {"formal_test", "direct_script", "validation_invocation"}
TEXT_EXTENSIONS = SUFFIXES | {
    ".md",
    ".rst",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".txt",
    ".sql",
    ".xml",
    ".proto",
}


@dataclass
class UsageContext:
    """Submitted repository text, original modified sources and optional frozen references."""

    files: dict[str, str]
    initial: dict[str, str]
    papers: dict[str, str] | None = None


def _source_sites(part, pattern, *, declaration):
    """Prefer calls to mentions. Import-only evidence remains an unverified lead."""
    suffix = PurePosixPath(part["path"]).suffix
    raw = part["text"].encode()
    root = _parser(suffix).parse(raw).root_node if suffix in SUFFIXES else None
    aliases = {}
    imports = []

    def priority(node, name, line):
        if not node.is_named:
            # A keyword such as "from" can share its spelling with an API.
            return None
        rank = 1
        while node:
            if node.type in {"comment", "line_comment", "block_comment"}:
                return None
            if node.type in {
                "import_statement",
                "import_from_statement",
                "import_spec",
                "use_declaration",
            }:
                imports.append((line, name))
                for local, source in _aliases([node.text.decode()]).items():
                    exported = source.rsplit(".", 1)[-1]
                    if exported == "default":
                        exported = PurePosixPath(source.removesuffix(".default")).stem
                    if exported == name and local != name:
                        aliases[local] = name
                return None
            if node.type in STRINGS:
                rank = 2
            if node.type in CALLS and _call_name(raw, node) == name:
                rank = 0
            node = node.parent
        return 1 if declaration else rank

    def sites(words):
        for line, code in enumerate(part["text"].split("\n"), 1):
            previous = end = 0
            for match in words.finditer(code):
                name = match[0]
                if root is None:
                    yield 1, line, name
                    continue
                start = end + len(code[previous : match.start()].encode())
                end = start + len(name.encode())
                previous = match.end()
                node = root.descendant_for_point_range(
                    (line - 1, start), (line - 1, end)
                )
                rank = priority(node, name, line)
                if rank is not None:
                    yield rank, line, name

    matches = list(sites(pattern))
    if aliases:
        local = re.compile(
            r"(?<!\w)(?:" + "|".join(map(re.escape, aliases)) + r")(?!\w)"
        )
        matches.extend((rank, line, aliases[name]) for rank, line, name in sites(local))
    return [(line, term) for _, line, term in sorted(matches)] or imports


def usage_sites(a, b, relation):
    """One-based fragment lines for a use, without inferring runtime data flow."""
    if "usage_sites" in relation:
        return relation["usage_sites"]
    basis = relation["usage_basis"]
    anchors = relation["anchors"]
    if basis == "alternate form":
        return attachment_sites(a["text"], b["text"], anchors)

    left = right = anchors
    if basis == "co-usage":
        # Last two anchors are the alternative and the file enumerating it.
        left, right = anchors[:-2], anchors[-2:-1]
    elif basis in {"input", "fixture reader"}:
        left, right = [a["name"]], anchors[1:]
    elif basis == "interface":
        right = anchors + relation["members_outside_validation"]

    def positions(part, names):
        if basis == "citation":
            # The documentation link stores stems. Resolve them to concrete
            # spellings before deciding whether a mention is a call or an import.
            cues = set(names)
            names = sorted(
                word for word in set(WORDS.findall(part["text"])) if _terms(word) & cues
            )
        if not names:
            return []
        pattern = re.compile(
            r"(?<!\w)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)",
            re.IGNORECASE if basis == "co-usage" else 0,
        )
        matches = _source_sites(
            part, pattern, declaration=basis == "interface" and part is b
        )
        first = {}
        for line, term in matches:
            first.setdefault(term, line)
        return list(dict.fromkeys(first.values()))

    return {"A": positions(a, left), "B": positions(b, right)}


def _excerpt(path, text, position):
    """Keep the matched line intact if possible, even near the byte limit."""
    raw = text.encode()
    first = raw.rfind(b"\n", 0, position) + 1
    last = raw.find(b"\n", position + 1)
    if last < 0:
        last = len(raw)
    start = max(0, min(position - PROJECTION_BYTES // 2, len(raw) - PROJECTION_BYTES))
    if last - first > PROJECTION_BYTES:
        # Clip one long line at UTF-8 character boundaries.
        start = max(first, min(start, last - PROJECTION_BYTES))
        while raw[start] & 0xC0 == 0x80:
            start += 1
        end = min(last, start + PROJECTION_BYTES)
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        return path, [[start, end]]
    start = min(first, max(start, last - PROJECTION_BYTES))
    if start:
        start = raw.find(b"\n", start - 1, first) + 1
    end = min(len(raw), start + PROJECTION_BYTES)
    if end < len(raw):
        end = raw.rfind(b"\n", start, end + 1)
    if start <= position < end:
        return path, [[start, end]]


def _source_endpoint(context, path, spans, *, cited=False):
    text = context.papers[path] if cited else context.files[path]
    digest = sha256(text.encode()).hexdigest()
    sid = "citation:" + digest if cited else "usage:" + digest + ":" + path
    kind = "cited_example" if cited else "usage_example"
    src = {
        "path": path,
        "text": text,
        "sha256": digest,
        "origin": kind,
        "execution_refs": [],
    }
    p = fragment(sid, src, path if cited else PurePosixPath(path).name, kind, spans)
    return p, src


def _samples(program):
    """A target language sample in a string differs from the enclosing harness syntax."""
    suffix = PurePosixPath(program["path"]).suffix
    if suffix not in SUFFIXES:
        return
    raw = program["text"].encode()
    stack = [_parser(suffix).parse(raw).root_node]
    while stack:
        node = stack.pop()
        if node.type in STRINGS:
            yield raw[node.start_byte : node.end_byte].decode()
        else:
            stack.extend(node.named_children)


def _siblings(hosts, changed, tests):
    """Use co-enumerated alternatives only with a concrete example in a test or fixture."""
    labels = {i: set(_LITERAL.findall(p["text"])) for i, p in hosts.items()}
    seen = set.union(*labels.values())
    examples = defaultdict(list)
    for path in tests:
        f = PurePosixPath(path)
        if f.suffix in SUFFIXES:
            examples[f.name.split(".")[0]].append(path)

    extensions = {PurePosixPath(f).suffix for f in changed if f in tests} - SUFFIXES
    samples = (
        {
            i: {
                (w.lower(), op) for body in _samples(p) for w, op in _SLOT.findall(body)
            }
            for i, p in hosts.items()
        }
        if extensions
        else {}
    )
    fixtures = defaultdict(list)
    for path, s in tests.items():
        if PurePosixPath(path).suffix in extensions and path not in changed:
            for match in _SLOT.finditer(s):
                fixtures[match[1].lower(), match[2]].append((path, match.start()))

    for f, body in changed.items():
        code = PurePosixPath(f).suffix in SUFFIXES
        for m in _ENUM.finditer(body):
            fields = set(
                _LITERAL.findall(m[1]) if code else re.findall(r"[\w-]+", m[1])
            )
            if len(fields) < 2:
                continue
            # A configuration alias used in a validation and a sibling's named test.
            for alt in sorted((fields - seen) & examples.keys()):
                for i, values in labels.items():
                    known = values & fields
                    if known:
                        for path in examples[alt]:
                            peer = {
                                x
                                for x in known
                                if any(
                                    PurePosixPath(q).parent
                                    == PurePosixPath(path).parent
                                    for q in examples.get(x, ())
                                )
                            }
                            if peer:
                                yield (
                                    len(peer),
                                    i,
                                    path,
                                    0,
                                    sorted(peer) + [alt],
                                    f,
                                )
            # A delimited field in an input string and the same slot in another fixture.
            slots = {
                i: {(w, op) for w, op in pairs if w in fields}
                for i, pairs in samples.items()
            }
            paired = set().union(*slots.values())
            for word, op in sorted(
                {(w, k) for w in fields for _, k in paired} - paired
            ):
                for path, pos in fixtures.get((word, op), ()):
                    for i, uses in slots.items():
                        known = sorted(w for w, k in uses if k == op)
                        if known:
                            yield (
                                len(known),
                                i,
                                path,
                                pos,
                                known + [word],
                                f,
                            )


def _classes(text, suffix):
    """Bind overrides to their enclosing class, excluding unrelated methods in the file."""
    if suffix not in SUFFIXES or "class " not in text:
        return
    raw = text.encode()
    stack = [_parser(suffix).parse(raw).root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type not in {"class_definition", "class_declaration"} or node.has_error:
            continue
        name = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name is None:
            continue
        arguments = node.child_by_field_name("superclasses")
        bases = (
            arguments.named_children
            if arguments is not None
            else [
                clause.child_by_field_name("value")
                for group in node.named_children
                if group.type == "class_heritage"
                for clause in group.named_children
                if clause.type == "extends_clause"
            ]
        )
        methods = set()
        for child in body.named_children:
            if child.type == "decorated_definition":
                child = child.child_by_field_name("definition")
            if child.type in {"function_definition", "method_definition"}:
                member = child.child_by_field_name("name")
                methods.add(raw[member.start_byte : member.end_byte].decode())
        for base in bases:
            if base.type == "subscript":
                base = base.child_by_field_name("value")
            if base.type in {"identifier", "attribute", "member_expression"}:
                qualified = raw[base.start_byte : base.end_byte].decode()
                yield (
                    qualified,
                    raw[name.start_byte : name.end_byte].decode(),
                    methods,
                    node.start_byte,
                )


def _implementations(programs, hosts, seen, tests, changed):
    """Join alternative implementations by their base and jointly overridden members."""
    roots = defaultdict(list)
    for i, p in hosts.items():
        for base, cls, methods, _ in _classes(
            p["text"], PurePosixPath(p["path"]).suffix
        ):
            if len(methods) >= 2:
                roots[base].append((i, cls, methods))
    if not roots:
        return
    anchored = {p["path"] for p in hosts.values()}

    def matches(text, path):
        if not any(base in text for base in roots):
            return
        for base, cls, methods, pos in _classes(text, PurePosixPath(path).suffix):
            for i, other, implemented in roots.get(base, ()):
                shared = methods & implemented
                if cls != other and len(shared) >= 2:
                    # Tests that also read callback names expose the observation explicitly.
                    reads = methods & set(_LITERAL.findall(text))
                    names = shared | reads
                    yield len(names), i, pos, [base, *sorted(names)]

    for j, p in enumerate(programs):
        if p["kind"] == "repository_test" and j not in seen:
            for score, i, _, keys in matches(p["text"], p["path"]):
                yield score, i, j, keys
    for path, text in tests.items():
        if path in anchored:
            continue
        for score, i, pos, keys in matches(text, path):
            depth = max(
                (
                    len(PurePosixPath(os.path.commonpath((f, path))).parts)
                    for f in changed
                ),
                default=0,
            )
            yield score, i, (depth, path, pos), keys


def _readers(programs, path):
    """Follow a literal fixture directory into its test entry and a direct callee."""
    directory = PurePosixPath(path).parent
    for j, p in enumerate(programs):
        parent = PurePosixPath(p["path"]).parent
        if p["kind"] != "repository_test" or parent not in directory.parents:
            continue
        sub = str(directory.relative_to(parent))
        if sub not in _LITERAL.findall(p["text"]):
            continue
        yield j, [sub]
        calls = set(re.findall(r"\b(\w+)\(", p["text"]))
        for k, q in enumerate(programs):
            if k != j and q["kind"] == "repository_test" and q["name"] in calls:
                yield k, [sub, q["name"]]
        return


def _links(programs, pairs, issue, patch, context, excluded):
    seen = {i for pair in pairs for i in pair}
    hosts = {
        i: programs[i]
        for i in sorted(seen)
        if programs[i]["kind"] in _VALIDATIONS or any(i == a for a, _ in pairs)
    }
    changed = {
        "/app/" + p: context.files["/app/" + p]
        for p in sorted(changed_lines(patch))
        if "/app/" + p in context.files
    }
    tests = {p: s for p, s in context.files.items() if usage_test_path(p) and s}
    intent = _terms(issue)
    request = set(_WORD.findall(issue))
    words = {i: set(_WORD.findall(p["text"])) for i, p in hosts.items()}
    terms = {i: _terms(p["text"]) & intent for i, p in hosts.items()}

    @cache
    def inputs(i):
        return {
            w
            for text in _samples(programs[i])
            for w in re.findall(r"\b([A-Za-z_]\w{2,})\s*[:=]", text)
            if w in request and _terms(w)
        }

    # An interface may specify a family of unexercised members or read a common format.
    documents = []
    for j, p in enumerate(programs):
        if p["kind"] != "interface_projection" or j in seen:
            continue
        cue = request & set(p["novelty"])
        terms_b = _terms(p["text"]) & intent
        constants = set(_LITERAL.findall(p["text"])) & request
        for i in hosts:
            names = words[i] & set(p["symbols"])
            literals = inputs(i) & constants if len(constants) >= 2 else set()
            strength = max(len(literals), len(cue) if names else 0)
            if strength >= 2:
                score = (
                    strength,
                    programs[i]["kind"] == "formal_test",
                    len(terms_b & terms[i]),
                )
                documents.append((score, i, j, sorted(names | literals)))
    if documents:
        _, i, j, anchors = max(documents)
        yield i, j, "interface", anchors
    forms = [
        x for x in proposals(programs, pairs, issue, patch) if x[2] not in excluded
    ]
    if forms:
        _, i, j, anchors = max(forms)
        yield i, j, "alternate form", anchors

    sibling = max(_siblings(hosts, changed, tests), default=None)
    if sibling:
        _, i, path, at, anchors, via = sibling
        excerpt = _excerpt(path, tests[path], len(tests[path][:at].encode()))
        if excerpt:
            yield i, excerpt, "co-usage", [*anchors, via]

    for i, p in hosts.items():
        if p["kind"] != "validation_invocation":
            continue
        path = "/app/" + p["name"].removeprefix("/app/")
        if (
            path not in changed
            or path not in tests
            or PurePosixPath(path).suffix in SUFFIXES
        ):
            continue
        excerpt = _excerpt(path, tests[path], 0)
        if excerpt:
            yield i, excerpt, "input", [path]
            for k, names in _readers(programs, path):
                if k not in excluded:
                    yield i, k, "fixture reader", [path, *names]

    def order(match):
        score, i, target, _names = match
        # Prefer an isolated use over a file excerpt at the same score.
        return score, isinstance(target, int), target, i

    alternative = max(
        _implementations(programs, hosts, seen | excluded, tests, changed),
        key=order,
        default=None,
    )
    if alternative:
        _, i, target, names = alternative
        if isinstance(target, int):
            yield i, target, "implementation", names
        else:
            _, path, position = target
            excerpt = _excerpt(path, tests[path], position)
            if excerpt:
                yield i, excerpt, "implementation", names

    if context.papers is not None:
        result = example(issue, context.initial, context.papers)
        if result:
            path, spans = result
            raw = context.papers[path].encode()
            anchors = _terms(" ".join(raw[a:b].decode() for a, b in spans)) & intent
            host = max(hosts, key=lambda i: (len(terms[i] & anchors), i))
            if terms[host] & anchors:
                yield host, result, "citation", sorted(terms[host] & anchors)


def complete(
    programs, pairs, sources, issue, patch, context, *, budget=10, excluded=frozenset()
):
    """Propose against one fixed selection. Never charge the same donor twice."""
    if not pairs:
        return {}
    intent = _terms(issue)

    @cache
    def terms(i):
        return _terms(programs[i]["text"]) & intent

    def damage(n, add):
        retained = set(add) | {x for k, p in enumerate(pairs) if k != n for x in p}
        removed = set(pairs[n]) - retained
        missing = set().union(*(terms(i) for i in removed)) - set().union(
            *(terms(i) for i in retained)
        )
        paths = {programs[i]["path"] for i in retained}
        return (
            pairs[n][0] in removed,
            len(removed) == 2,
            sum(programs[i]["kind"] in _VALIDATIONS for i in removed),
            len(missing),
            sum(programs[i]["path"] not in paths for i in removed),
            -n,
        )

    links = {}
    locked = {j for _, j in pairs if programs[j]["kind"] == "interface_projection"}
    for a, target, basis, anchors in _links(
        programs, list(pairs), issue, patch, context, excluded
    ):
        slots = [k for k, (_, donor) in enumerate(pairs) if donor not in locked]
        if len(pairs) >= budget and not slots:
            break
        if isinstance(target, int):
            b = target
            if any(b in pair for pair in pairs):
                continue
        else:
            path, spans = target
            cited = basis == "citation"
            # A file can serve several roles. One excerpt still consumes just one slot.
            candidate, source = _source_endpoint(context, path, spans, cited=cited)
            if any(
                programs[j]["path"] == path
                and programs[j]["sha256"] == candidate["sha256"]
                and programs[j]["ranges"] == candidate["ranges"]
                for pair in pairs
                for j in pair
            ):
                continue
            b = len(programs)
            programs.append(candidate)
            sources[candidate["source"]] = source
            if cited:
                programs[b]["cited_by"] = citations(issue, context.initial)[path]
        if len(pairs) < budget:
            pairs.append((a, b))
        else:
            n = min(slots, key=lambda n: damage(n, (a, b)))
            pairs[n] = a, b
        locked.add(b)
        links[a, b] = {"a": a, "b": b, "anchors": anchors, "common": [], "basis": basis}
    return links
