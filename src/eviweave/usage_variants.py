"""Find a missing attachment of a repeated argument or line prefix."""

import re
from collections import Counter, defaultdict

_TOKEN = re.compile(r"\w+(?:-\w+)*|\S")
_BOUNDARY = re.compile(r"""\\n|[\r\n'"\x60]""")
_OPEN = ("(", "[", "{")
_CLOSE = (")", "]", "}")


def _uses(text):
    """Keep the names and delimiter fixed. Inspect only the operand at the open edge.

    In take(link) and take(link(x)), link gains a right operand. A prefix inside
    a sample can similarly gain a left operand when placed after an expression.
    """
    for line in _BOUNDARY.split(text):
        tokens = ["", *_TOKEN.findall(line), ""]
        windows = zip(tokens, tokens[1:], tokens[2:], tokens[3:], tokens[4:])
        for left, x, y, z, right in windows:
            if not z[0].isidentifier():
                continue
            if x.isidentifier() and y in _OPEN:
                attached = right in _OPEN
                if not attached and right not in (*_CLOSE, ","):
                    continue
            elif (
                not x[0].isalnum()
                and not x.startswith("_")
                and x not in _OPEN + _CLOSE
                and y[0].isidentifier()
            ):
                attached = left[:1].isalnum() or left in _CLOSE
                if not attached and left:
                    continue
            else:
                continue
            yield (x, y, z), attached


def attachment_sites(a, b, anchors):
    """Locate opposite operands of the nominated pattern in the delivered text."""

    def occurrences(text):
        positions = defaultdict(list)
        for line, code in enumerate(text.split("\n"), 1):
            for key, bound in _uses(code):
                if all(w in anchors for w in key if w[0].isidentifier()):
                    positions[key, bound].append(line)
        return positions

    left, right = occurrences(a), occurrences(b)
    sites = {"A": [], "B": []}
    for (key, bound), lines in left.items():
        other = key, not bound
        if len(lines) > 1 and other not in left and other in right:
            sites["A"].append(lines[0])
            sites["B"].append(right[other][0])
    return sites


def proposals(programs, selected, issue, patch):
    """Seek a test with the opposite binding of a repeatedly exercised pattern."""
    postimage = "\n".join(
        line[1:]
        for line in patch.splitlines()
        if line.startswith((" ", "+")) and not line.startswith("+++ ")
    )
    public = set(_uses(issue)) | set(_uses(postimage))
    seen = {i for pair in selected for i in pair}
    uses = {i: Counter(_uses(programs[i]["text"])) for i in seen}
    missing = public.difference(*uses.values())
    wanted = defaultdict(set)
    for a in sorted({a for a, _ in selected}):
        for (key, bound), count in uses[a].items():
            other = key, not bound
            if count > 1 and (key, bound) in public and other in missing:
                wanted[other].add(a)
    if not wanted:
        return []

    options = []
    for b, sample in enumerate(programs):
        if b in seen or sample["kind"] not in {"formal_test", "repository_test"}:
            continue
        matches = defaultdict(set)
        for form in wanted.keys() & set(_uses(sample["text"])):
            for a in wanted[form]:
                matches[a].add(form[0])
        for a, patterns in sorted(matches.items()):
            anchors = sorted(
                {w for key in patterns for w in key if w[0].isidentifier()}
            )
            options.append((len(patterns), a, b, anchors))
    return options
