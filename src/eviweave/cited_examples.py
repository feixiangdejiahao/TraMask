"""Rank examples from documentation already cited in the original sources."""

import re
from collections import defaultdict
from math import sqrt
from urllib.parse import urlsplit

from .program_ranking import _terms

_URL = re.compile(r"https://[\w./~:+?&=%-]+")
BUDGET = 8192


def citations(issue, initial):
    """Require two distinct citing files and two issue terms in the URL path."""
    intent = _terms(issue)
    files = defaultdict(set)
    for path, text in initial.items():
        for url in _URL.findall(text):
            files[url.rstrip(".:,")].add(path)
    return {
        url: sorted(paths)
        for url, paths in sorted(files.items())
        if len(paths) >= 2 and len(intent & _terms(urlsplit(url).path)) >= 2
    }


def _sections(paper):
    """A heading starts a section. Break very long sections at block boundaries."""
    start = end = 0
    title = ""
    for block in paper.split("\n\n"):
        heading = re.match(r"^#+ (.+)", block)
        a = end + 2 if end else 0
        b = a + len(block.encode())
        if heading or b - start > BUDGET:
            if start < end:
                yield title, start, end
            start = a
        if heading:
            title = heading[1]
        if b - a > BUDGET:
            start = b + 2
        end = b
    if start < end:
        yield title, start, end


def passages(issue, urls, papers):
    """Score the same task vocabulary in the heading, text and example blocks."""
    intent = _terms(issue)
    rows = []
    for url in urls:
        text = papers[url]
        raw = text.encode()
        for title, a, b in _sections(text):
            blocks = raw[a:b].decode().split("\n\n")
            examples = [p for p in blocks if p.startswith("    ")]
            terms = intent & _terms(" ".join(blocks))
            if not terms or all(p.startswith("#") for p in blocks):
                continue
            heading = terms & _terms(title)
            code = terms & _terms(" ".join(examples))
            # Raw overlap favours long introductions. A sublinear size cost
            # keeps a short section competitive without rewarding every label.
            matches = len(terms) + len(heading | code)
            rows.append(
                {
                    "url": url,
                    "title": title,
                    "span": (a, b),
                    "words": sorted(terms),
                    "heading": sorted(heading),
                    "code": sorted(code),
                    "examples": len(examples),
                    "matches": matches,
                    "score": matches / sqrt(b - a),
                }
            )
    return sorted(rows, key=lambda r: (-r["score"], r["url"], r["span"]))


def choose(ranked, budget=BUDGET):
    """Keep the winning page, fitting intact sections into a single excerpt."""
    if not ranked:
        return None
    url = ranked[0]["url"]
    spans = []
    remaining = budget
    for row in ranked:
        a, b = row["span"]
        if row["url"] == url and b - a <= remaining:
            spans.append((a, b))
            remaining -= b - a + 1
    return (url, sorted(spans)) if spans else None


def example(issue, initial, papers):
    """Return one cited URL and ordered half-open UTF-8 spans in its archived text."""
    return choose(passages(issue, citations(issue, initial), papers))
