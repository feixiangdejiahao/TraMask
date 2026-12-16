"""Display actual uses around the call sites selected by the upstream comparison."""

import re
from collections import defaultdict, deque

from .anchors import IDENTIFIER

_SITE = re.compile(r"\b(P\d+\.[AB]) L(\d+)\b")
_END = re.compile(r" <- donor | / P\d+\.[AB] L| \| (?!also reads )")
_CALL = re.compile(r"([\w$]+)\s*\(")
_HELPER = re.compile(r"^\s*(?:async\s+)?(?:func|def|function|fn)\s+([\w$]+)\b")
_BINDING = re.compile(
    r"^\s*(?:(?:export|public|private|async|static|def|function|let|const|var)\s+)*"
    r"([\w$]+)\s*(?:=(?!=|>)|\()"
)


def _excerpt(code, kind, locations, other_calls):
    # Source selections have already been bounded at collection time.
    # A second window here would discard the very members selected for transfer.
    if kind in {"interface_projection", "usage_example", "cited_example"}:
        return code
    # Execution scripts encode the sequence of actions. Give them more space
    # than declarations, which only need to explain the invoked members.
    limit = (
        14000
        if kind in {"direct_script", "validation_invocation"}
        else 3200
        if "declaration" in kind
        else 6000
    )
    if len(code) <= limit:
        return code

    lines = code.split("\n")
    anchors = set(locations)
    for pos, hints in locations.items():
        for read in hints - {""}:
            for i in range(pos, len(lines)):
                if read in lines[i]:
                    anchors.add(i)
                    break
    bindings = {}
    # A local helper may be defined below its caller. Resolve its declaration
    # from calls around the selected sites before growing either excerpt.
    local = {
        m[1]
        for pos in locations
        for line in lines[pos : pos + 5]
        for m in _CALL.finditer(line)
    }
    for i, line in enumerate(lines):
        helper = _HELPER.match(line)
        if helper and helper[1] in local:
            anchors.add(i)
        m = _BINDING.match(line)
        if m:
            name = m[1]
            if "declaration" in kind and name in other_calls:
                anchors.add(i)
            if not m[0].endswith("(") or "def " in line or "function " in line:
                bindings[name] = i
        if i in locations:
            # Include nearby lines as a call can span several argument lines.
            for word in IDENTIFIER.findall("\n".join(lines[i : i + 5])):
                if word in bindings:
                    anchors.add(bindings[word])

    # Keep the original ordering. Mark separate runs so adjacent unrelated
    # statements cannot appear to form a single trace.
    queue = deque(sorted(anchors) + [0, len(lines) - 1])
    chosen = set()
    remaining = limit
    while queue:
        i = queue.popleft()
        if i in chosen or i < 0 or i >= len(lines):
            continue
        size = len(lines[i]) + 1
        if size > remaining and i not in locations:
            continue
        chosen.add(i)
        remaining -= size
        queue.extend((i + 1, i - 1))

    out = []
    previous = -2
    for i in sorted(chosen):
        if previous + 1 < i:
            out.append(f"[excerpt from L{i + 1}]")
        out.append(lines[i])
        previous = i
    return "\n".join(out)


def uses(pairs, relations, *, cited=None, inline_links=False):
    """Merge identical fragments and keep the sites named under any of their aliases."""
    sites = defaultdict(list)
    for link in relations.values():
        for row in link.splitlines():
            for match in _SITE.finditer(row):
                fragment = _END.split(row[match.end() :], maxsplit=1)[0]
                reads = fragment.partition(" may feed ")[2].split(" | also reads ")
                for read in reads:
                    sites[match[1]].append((int(match[2]) - 1, read.split(" … ")[0]))
    pieces = {}
    for pair in pairs:
        for side, other in (("A", "B"), ("B", "A")):
            part = pair[side]
            key = part["path"], part["name"], part["kind"], part["text"]
            tags, locations, calls = pieces.setdefault(
                key, ([], defaultdict(set), set())
            )
            tag = f"P{pair['rank']}.{side}"
            tags.append(tag)
            for pos, read in sites[tag]:
                locations[pos].add(read)
            if "declaration" in part["kind"]:
                calls.update(_CALL.findall(pair[other]["text"]))
    sections = defaultdict(list)
    for (path, name, kind, code), (tags, locations, calls) in pieces.items():
        if cited is not None and not any(tag in cited for tag in tags):
            continue
        owner = tags[0].partition(".")[0]
        sections[owner].append(
            f"--- {' = '.join(tags)} {kind} {path} {name}\n"
            + _excerpt(code, kind, locations, calls)
        )
    result = []
    for pair in pairs:
        key = str(pair["rank"])
        if inline_links and key in relations:
            result.append(f"P{key} {relations[key]}")
        result.extend(sections[f"P{key}"])
    return "\n".join(result)
