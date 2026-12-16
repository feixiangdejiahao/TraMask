"""Expose surrounding consumers of conditions in a delivered change."""

import re
from collections import Counter, defaultdict
from math import sqrt
from pathlib import PurePosixPath

from eviweave.program_ranking import COMMON, WORDS


def _symbols(text):
    return {w for w in WORDS.findall(text) if len(w) > 2 and w.lower() not in COMMON}


def consumers(workspace, programs, issue, store, budget=12000):
    """Use delivered interface source identities already resolved by validation_candidates.

    A vocabulary overlap proposes an inspection window, not an executable link.
    Select unchanged lines near repeated names outside the diff, preferring
    unfamiliar uses of the names that occur in both the request and callers.
    """
    n = len(workspace["indices"]) + len(workspace["neighbors"])
    edits = workspace["uses"][n:]
    files = {p["path"] for p in edits}
    names = _symbols(issue)
    clients = "\n".join(p["text"] for p in workspace["uses"][:n])
    uses = _symbols(clients)
    changed = _symbols("\n".join(p["text"] for p in edits))
    # Explicit settings can bypass unchanged guards outside the patch.
    settings = set(
        re.findall(
            r"\b([A-Za-z_$][\w$]*)\s*(?:=|:)\s*(?:[Tt]rue|[Ff]alse|[Nn]one|null)\b",
            clients,
        )
    )
    terms = uses & (changed | names | settings)
    seen = {line.strip() for p in edits for line in p["text"].splitlines()}
    locations = defaultdict(list)
    freq = Counter()
    visited = set()
    for p in programs:
        if p["kind"] != "interface_projection":
            continue
        path = PurePosixPath(p["path"])
        if path in visited:
            continue
        visited.add(path)
        if path.name.endswith(".d.ts") or {
            "dist",
            "build",
            "node_modules",
            "vendor",
        } & set(path.parts):
            continue
        lines = store.read(p["sha256"]).decode().splitlines()
        for i, line in enumerate(lines):
            if (
                line.strip() in seen
                or len(line) > 240
                or line.strip().startswith(("//", "*", "#", "import "))
            ):
                continue
            keys = terms & _symbols(line)
            if keys:
                locations[path].append((i, keys, lines))
                freq.update(keys)

    weights = {k: (1 + (k in names) + (k in settings)) / sqrt(freq[k]) for k in freq}
    candidates = []
    for path, entries in locations.items():
        for i, keys, lines in entries:
            score = sum(weights[k] for k in sorted(keys))
            if any(path.match(f) for f in files):
                score *= 2
            if re.search(
                r"\b(?:if|unless|while|elif|case)\b|==|!=|&&|\|\||\?\?", lines[i]
            ):
                score *= 2
            candidates.append((-score, str(path), i, keys, lines))
    found = set()
    used = defaultdict(set)
    selected = []
    for _, name, i, keys, lines in sorted(candidates, key=lambda c: c[:3]):
        if not keys - found or i in used[name]:
            continue
        lo, hi = max(0, i - 7), min(len(lines), i + 8)
        if any(len(line) > 350 for line in lines[lo:hi]):
            continue
        block = f"{name} L{lo + 1}–{hi}\n" + "\n".join(lines[lo:hi])
        if len(block) > budget:
            continue
        selected.append(block)
        found.update(keys)
        used[name].update(range(lo, hi))
        budget -= len(block) + 2
    return "\n\n".join(selected)


BOUNDARY = """Select the last five comparisons of a ten-comparison acceptance plan. The first five have already been chosen. Rely on the public request, the delivered implementation and the actual validation operations below. The author may have written tests confirming an incorrect implementation. You are trying to expose a plausible fault an independent user would actually observe. Prioritize explicit public requirements.

Find two behaviors that have been exercised separately. Identify where the state or output of one can affect the other. For each alternative trace, carry the same subject across that point and read the first visible consequence. Use the static client lines, alternative arguments, proposed joins and surrounding source windows to locate it. They are leads only. Independently check the actual execution path. An especially valuable comparison makes a hidden assumption shared by the tests and code false.

Concentrate on changes of context. When a value is produced in one environment, consume it in a different ordinary environment that appears elsewhere in the evidence. Preserve the original value, instance or source text. Respect the consumer's own name bindings and public defaults. Look for a setup step which samples a setting earlier than its actual use. Change only that setting between the two events. Check what happens on the very first use, before rebuilding, retrying or resetting can hide a difference.

When two conditions belong in one operation, transfer the whole operand to the correct level of the enclosing call. Include legal cases where the roles overlap, an ordinary input can be interpreted in two ways, or both a failure and a usable result can coexist. Prefer a small distinguishing input. Check whether old validations hard-code a setting, auxiliary input or explicit override that suppresses the interaction under normal use. Remove that mask. Leave room for the effect to be seen. Never require an extra unsupplied feature or invent behavior unsupported by the contract.

Use these perspectives only where appropriate. Avoid five variations of a single interaction. Rank by risk of a real discrepancy in an untested promise. Verify that both observations can actually be made. A previous complete example, or changing just its expected answer, is not an interaction. Keep the original public setup working. The changed row must reach the behavior at issue. For timing differences, put an observation between events as well as after.

Combine one runnable U with a distinct U, client X or implementation condition D. Each must supply actual input, action, condition or observation. The writer sees ONLY those two snippets and keep, control, variant and read. Resolve all essential values, object identity, exact location, timing, order and decisive public observation here. Give the SAME measurement for the baseline and changed row. Include any necessary setup from the surroundings in your instructions. One concrete comparison per rank. No menus, assertions, expected answers or test programs.

Return JSON only {"selected":[{"host":"U1","donor":"D1","distinction":"what assumption this breaks and where the two contexts interact","keep":"shared activation and setup","control":"baseline operation","variant":"single precise transfer and its order","read":"sensitive public read and when"}]}. Use actual labels. Return five if supported."""
