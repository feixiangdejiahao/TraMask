"""Bind a planned change to its concrete use and first observable effect."""

import re
from collections import Counter
from itertools import pairwise
from math import log
from os.path import commonprefix

from .contrast_design import evidence_relevance, related_evidence
from .transfer import render_fragments
from .usage_projection import _excerpt, project_imports, sibling_examples

PROGRAM = """Submit ONE compact zero-assertion experiment with run_probe_test. All reading is done. The submitted implementation, historical opinions and plan are fallible. The public request defines the problem. Record actual behavior without choosing a verdict.

Adapt a working example's public call, imports and activation. Execute ONE experiment. Complete the matched table at its consumer, including decisive inputs from the SOURCE USES even if the plan lost one. Apply the relevant activation conditions to THIS operation. Discard unrelated ones. Cross two factors. Run BOTH sides of a change on the simplest conventional use AND the richer example. Make the change matter. A simple control removes all incidental complexity, e.g. primitive values alone, partial or omitted options, ordinary caller bindings. Keep the effect activated. If comparing contexts, carry the ORIGINAL handle over the change and compare with a freshly made one. For state changes, set up observation first, read a live baseline and read again immediately after one change. Record the first actual effect as well as the result. Isolate each row from errors in the others.

Write a short direct program. Prefer one helper and a small input table, about 35 lines. Avoid unrelated diagnostics. Catch exceptions separately per input. Return a plain JSON object with a rows array. For each row record input, phase (setup, operation, read or observed), and actual value or error. phase is observed on success and the failing stage on exception. Never import a test or imitate the implementation. Use public APIs available in base or named in the request. Adjust relative imports to the given file. Top-level imports in imports, unindented function statements in body, ending with return of an object. JS/TS body is async. No test declarations, assertions, unbounded waits or placeholder submissions. Submit once."""


ROW_FORMAT = """
Use exactly one terminal row per input. For example {"rows":[{"input":"control","phase":"observed","value":{"callback":1,"out":3}},{"input":"variant","phase":"operation","error":"TypeError ..."}]}. Keep intermediate readings inside value. Use the literal keys shown."""
PROGRAM += ROW_FORMAT


def align_conditions(selection, conditions):
    """Project each source condition once, onto its nearest selected operation."""

    def terms(text):
        return set(re.findall(r"[a-z_][a-z0-9_]{2,}", text.lower()))

    by_slot = {
        item["rank"]: terms(" ".join(item[k] for k in ("contrast", "change", "read")))
        for item in selection
        if "invalid" not in item
    }
    support = {rank: [] for rank in by_slot}
    freq = Counter(t for doc in by_slot.values() for t in doc)
    for condition in conditions:
        words = terms(condition)

        scores = {
            rank: sum(log(len(by_slot) / freq[t]) for t in sorted(doc & words))
            for rank, doc in by_slot.items()
        }
        if scores:
            rank = max(scores, key=scores.__getitem__)
            if scores[rank] > 0:
                support[rank].append(condition)
    return support


def writer_evidence(issue, evidence):
    checks = (
        re.split(r"\n\n(?=\[step \d+,)", evidence["checks"])
        if evidence["checks"]
        else []
    )
    return {
        "checks": checks,
        "fragments": evidence["fragments"],
        "setup": common_setup(issue, checks),
    }


def common_setup(issue, checks):
    """Choose an intact process-associated example before any slot is proposed."""
    runners = [
        block
        for block in checks
        if block.splitlines()[0].endswith(", runner]")
        and ", edit " not in block.splitlines()[0]
        and "\n…\n" not in block
    ]
    return max(runners, key=evidence_relevance(issue, runners), default="")


def _matching_steps(steps, ranked):
    grouped = {}
    for block in ranked:
        step = int(block.partition(",")[0].removeprefix("[step "))
        if step in steps:
            grouped.setdefault(step, block)
    return grouped


def cited_history(steps, checks, score, budget=1800):
    """Give each cited step its own header and a share of the excerpt budget."""
    grouped = _matching_steps(steps, sorted(checks, key=score, reverse=True))
    if not grouped:
        return _excerpt(max(checks, key=score, default=""), budget)
    limit = budget // len(grouped)
    return "\n\n".join(_excerpt(block, limit) for block in grouped.values())


def pair_writer_evidence(evidence):
    """Keep the U numbering that the complete R13 pair table showed to Uses."""
    ids = {}
    for p in evidence["pairs"]:
        for side in "AB":
            part = p[side]
            ids.setdefault((part["path"], part["text"]), len(ids) + 1)
    return dict(evidence, ids=ids)


def cited_blocks(blocks, cited):
    """Pass on the complete block seen during discovery, including its middle."""
    history = []
    for i in cited:
        header, _, body = blocks[i - 1].partition("\n")
        history.append(f"{header[:-1]}, C{i}]\n{body}")
    return "\n\n".join(history)


def _bound_sources(item, question, evidence):
    blocks = evidence["check_blocks"]
    pairs = evidence["pairs"]
    rows = item["basis"]
    ranks = dict.fromkeys(r["pair"] for r in rows if r["pair"])
    if ranks:
        by_rank = {p["rank"]: p for p in pairs}
        chosen = [by_rank[i] for i in ranks]
        score = evidence_relevance(question, blocks)
    else:
        bodies = [p["A"]["text"] + "\n" + p["B"]["text"] for p in pairs]
        score = evidence_relevance(question, blocks + bodies)
        chosen = [pairs[max(range(len(pairs)), key=lambda i: score(bodies[i]))]]

    cited = dict.fromkeys(r["check"] for r in rows if r["check"])
    nearby = sorted(
        (block for i, block in enumerate(blocks, 1) if i not in cited),
        key=score,
        reverse=True,
    )
    history = cited_blocks(blocks, cited) if cited else next(iter(nearby), "")
    return chosen, history, nearby


def _ranked_sources(item, question, evidence):
    pairs, nearby = related_evidence(
        dict(item, contrast=question), evidence["pairs"], evidence["checks"]
    )
    if "fixed_pairs" in evidence:
        rank = evidence["fixed_pairs"][item["rank"] - 1]
        pair = next(p for p in pairs if p["rank"] == rank)
    else:
        pair = pairs[0]
    if item["steps"]:
        grouped = _matching_steps(item["steps"], nearby)
        limit = 1800 // len(item["steps"])
        history = "\n\n".join(
            _excerpt(grouped[n], limit)
            if n in grouped
            else f"Step {n} unavailable in this history."
            for n in item["steps"]
        )
    else:
        history = nearby[0]
    return [pair], history, nearby


def pair_context(item, question, evidence):
    if "cross" in evidence:
        if evidence["cross"] in {
            "grounded",
            "grounded_minimal",
            "grounded_reuse",
            "grounded_challenge",
            "grounded_transfer",
        }:
            from .grounded import writer_context
        else:
            from .cross_context import writer_context

        return writer_context(item, evidence)
    sources = _bound_sources if "check_blocks" in evidence else _ranked_sources
    pairs, history, nearby = sources(item, question, evidence)
    selected = {}
    links = []
    for pair in pairs:
        labels = []
        for side in "AB":
            part = pair[side]
            uid = evidence["ids"][part["path"], part["text"]]
            selected.setdefault(uid, dict(part, uid=uid))
            labels.append(f"{side}=U{uid}")
        links.append(f"[P{pair['rank']} | {' '.join(labels)}]")
    examples = "\n".join([*links, render_fragments(selected.values(), 1550)])
    mentioned = {
        int(n) for row in item["basis"] for n in re.findall(r"\bU(\d+)\b", row["use"])
    }
    unseen = sorted(mentioned - selected.keys())
    if unseen:
        examples += "\nNot shown here: " + ", ".join(f"U{n}" for n in unseen)
    setup = next(
        (
            block
            for block in nearby
            if block not in history
            and block.splitlines()[0].endswith(", runner]")
            and ", edit " not in block.splitlines()[0]
            and "\n…\n" not in block
        ),
        "",
    )
    label = "RANKED USES"
    if "check_blocks" in evidence and not item["pair_ranks"]:
        label = "RELATED EXAMPLE (retrieved for setup, no cited pair)"
    return label, examples, history, setup


def fragment_context(item, question, evidence):
    """Only a question's U citations and content direct retrieval. No edges here."""
    checks = evidence["checks"]
    fragments = evidence["fragments"]
    score = evidence_relevance(question, checks + [part["text"] for part in fragments])
    cited = set(item["source_ids"])
    chosen = sorted(
        fragments,
        key=lambda part: (part["uid"] in cited, score(part["text"])),
        reverse=True,
    )[:2]
    examples = render_fragments(chosen, 1550)
    history = cited_history(item["steps"], checks, score)
    return (
        "DEVELOPER FRAGMENTS (possibly outdated)",
        examples,
        history,
        evidence["setup"],
    )


def experiment_input(
    item, slot, evidence, sources, paths, conditions=(), *, by_pair=False
):
    (prompt,) = _writer_inputs(
        [item], slot, evidence, sources, paths, [conditions], by_pair=by_pair
    )
    return prompt


def reuse_inputs(
    items, slot, evidence, sources, paths, activation, *, shared_prefix=True
):
    """Prepare a single submission's prompts before dispatching its parallel writers."""
    valid = [item for item in items if "invalid" not in item]
    if not valid:
        return {}
    prompts = _writer_inputs(
        valid,
        slot,
        evidence,
        sources,
        paths,
        [activation[item["rank"]] for item in valid],
        by_pair=True,
        shared_prefix=shared_prefix,
    )
    return {item["rank"]: text for item, text in zip(valid, prompts, strict=True)}


def _writer_inputs(
    items, slot, evidence, sources, paths, conditions, *, by_pair, shared_prefix=True
):
    queries = [
        "\n".join(item[k] for k in ("contrast", "change", "read")) for item in items
    ]
    local, existing, code = sources
    here = sibling_examples(local, queries, budget=3600)
    base = sibling_examples(existing, queries, budget=2400)
    implementations = sibling_examples(code, queries, budget=3400)
    context = pair_context if by_pair else fragment_context
    sections = []
    for item, cond, query, nearby, original, impl in zip(
        items, conditions, queries, here, base, implementations, strict=True
    ):
        cited = context(item, query, evidence)
        usage = "\n".join((*cited[1:], nearby, original))
        imports = project_imports(slot, paths, usage, budget=1350)
        sections.append(
            _writer_sections(item, cond, cited, nearby, original, impl, imports)
        )
    return order_context(sections, shared_prefix=shared_prefix)


def order_context(sections, *, shared_prefix=True):
    """Move one source section first if it increases shared prefix bytes.

    A sorted prompt shares its longest already seen prefix with its immediate
    predecessor. Only the order changes. Slot-specific material stays local.
    """

    def render(first):
        prompts = []
        for context, assignment in sections:
            ordered = [context[first], *context[:first], *context[first + 1 :]]
            prompts.append("\n\n".join(s for s in (*ordered, *assignment) if s))
        return prompts

    if not shared_prefix or len(sections) == 1:
        return render(0)

    def reuse(prompts):
        texts = sorted(p.encode() for p in prompts)
        return sum(len(commonprefix((x, y))) for x, y in pairwise(texts))

    # Original order wins ties. The assignment stays last in every layout.
    return max((render(i) for i in range(len(sections[0][0]))), key=reuse)


def _writer_sections(item, conditions, cited, here, base, implementation, imports):
    label, examples, history, setup = cited
    sections = [
        (label, examples),
        ("HISTORICAL EXAMPLE (possibly outdated)", history if history != setup else ""),
        ("IMPLEMENTATION EXCERPT", implementation),
        ("RELATED SETUP FROM A RUNNER (ignore assertions)", setup),
        ("BASE CALL SITE", base),
        ("IMPORT PATHS", imports),
        ("EXAMPLE IN THIS TEST DIRECTORY (prefer its imports)", here),
    ]
    assignment = [
        (
            "POSSIBLE ACTIVATION CONDITIONS (only use those for this operation)",
            "\n".join(conditions),
        ),
        ("SOURCE USES (untrusted)", "\n".join(row["use"] for row in item["basis"])),
        ("OPERATION AND LIVE SETUP", item["contrast"]),
        ("MATCHED INPUTS", item["change"]),
        ("DIRECT OBSERVATION", item["read"]),
    ]
    return (
        [f"{label}\n{text}" if text else "" for label, text in sections],
        [f"{label}\n{text}" for label, text in assignment if text],
    )
