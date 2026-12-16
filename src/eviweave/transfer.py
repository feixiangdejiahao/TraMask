"""Turn developer examples into matched observations at a public operation."""

import json
import re

from .agentic_construct import split_prod_patch_by_file
from .usage_projection import fragment_text

USES = """Find distinctions missing from the developer's usage examples. Two behaviors demonstrated separately may never have been exercised on the same subject. Look for conditions which always coincided, or never met. Preserve the real public call and identify the smallest change in relationship that makes two plausible behaviors distinguishable at that consumer. Recover observations weakened or removed in the verification history. A comment, an expectation or a suggested link is not a specification.

Use the supplied fragments, including suggested links where present, and history. Explore the whole set. Each proposal should say what was tried, what remains indistinguishable and the smallest concrete contrast and read. Cite the U numbers as integers in sources, and one step number when pertinent. Use [] and 0 for absent evidence. No source identifiers in the prose.
Return JSON only {"uses":[{"sources":[1,3],"step":0,"use":"actual use | untested relationship | inputs and distinguishing read"}]}. 16-20 distinct short entries of about 55 words each. No verdicts or programs."""

HYPOTHESES = """Infer plausible public uses solely from the request. Consider conditions that might always coincide or never meet. For each, keep a legitimate use and propose a change of relationship that makes two plausible behaviors distinguishable at the same consumer. All examples are hypothetical.
Return JSON only {"uses":[{"sources":[],"step":0,"use":"possible use | untested relationship | inputs and distinguishing read"}]}. Use an empty sources array and zero step for every hypothesis. 16-20 distinct short entries of about 55 words each. No verdicts or programs."""

MERGED = """Allocate exactly ten distinct public experiments, in priority order. Use the request and the submitted code to identify a plausible mistake that ordinary examples could mask. Work at the point where the conditions interact. For each, keep one concrete call that reaches that point. Vary the relationship left undecided by the examples, holding the enabling conditions fixed. Use the simplest ordinary control and a separating variant, preserving decisive values and order. Read the earliest public effect that can actually depend on this change. Check the direction of influence before committing a slot: would the two explanations be distinguishable with these inputs and this read? Group by operation and effect. Cover independent obligations without duplicating a question or combining unrelated tests.

Each experiment goes to a separate programmer. Return JSON only {"selected":[{"basis":[1,3],"operation":"public call and setup, including the exact condition that must stay active","rows":["concrete control","matched variant"],"read":"what to read and when, how this change can affect it"}]}. Give 100-140 words per experiment. basis lists integer R numbers of the suggestions actually used, empty if none. Suggestions are fallible. No verdicts, predictions or code."""

ACTIVATE = """Find the activation predicates of likely behavioral mistakes in a library change. What could be wrong and still pass the developer's ordinary checks? The contract dimensions describe plausible combinations and the usage suggestions describe calls with fallible provenance. Treat both as incomplete, especially expectations of correctness. Use the submitted implementation to locate accidental equivalences.

For each important effect, identify the actual gate on its public path. A condition that EVERY example would satisfy, an implicit input, or an incidental order can make a partial solution look correct. Compare a customary use to a second use varying just that assumption. State the exact input that would exercise this decision AND make its effect observable, with competing triggers held off. Follow concrete values through the code. Keep valid non-degenerate controls. Pay attention to independent side clauses of the request. Prefer contradictions with normal usage over obscure crashes.

Output JSON only {"gates":["operation or code decision | enabling conditions and possible masking | minimal separating values or sequence and distinguishing read", "..."]}. 14-16 distinct decisions, up to 70 words each. No rankings, test programs or verdicts."""

DESIGN = """Allocate exactly ten public experiments maximizing the number of DISTINCT plausible mistakes exposed in this library request. Contract dimensions are independent user requirements, usage suggestions describes historical examples and missing variations, activation predicates are derived from the implementation. These are fallible, especially expectations. Preserve valuable cases seen only once. A popular topic should not crowd out a minor clause.

Group by public operation and observable effect. Choose the most useful, reachable questions first. For each question produce one small matched table which keeps the exact conditions of the implementation check, includes ordinary controls from the usage suggestions and exercises the interaction implied by the public contract. Use concrete values from the sources. Preserve both directions of a composition. Do not drop an ordinary variant when adding a richer one.

Make sure the key observation actually separates the cases. If two roles always coincide, include the partial case. For separate roles, make them coincide on the SAME subject, including a general condition and its specialization. For a transition, reuse the SAME original object across the change; create observers before setup, establish the baseline, then change once and immediately read again. Disable other triggers. Pick productive values on BOTH sides of each relevant boundary. Check simple controls, including default or partial inputs and existing callers. Use only applicable contrasts. No unrelated tests in one slot.

Each slot goes to a separate coder. Return JSON only {"selected":[{"basis":[1,3],"operation":"one precise public consumer and live setup","rows":["concrete matched inputs, including the simplest ordinary use","complementary variants of that interaction"],"read":"exact observation and timing, what could mask it"}]}. Exactly ten in priority order, 110-150 words each. basis lists integer R numbers of usage suggestions contributing inputs to this experiment, empty if none apply. No verdicts, predictions or runnable programs."""


def evidence_table(fragments, edges, checks):
    """Number unique versioned excerpts without using edge order or adjacency."""

    def key(part):
        return part["path"], part["text"]

    ordered = sorted(fragments, key=lambda f: (key(f), f["kind"], f["name"]))
    table = {}
    for part in ordered:
        table[key(part)] = {k: part[k] for k in ("path", "text", "kind", "name")}
    ids = {k: n for n, k in enumerate(table, 1)}
    sources = [dict(part, uid=ids[k]) for k, part in table.items()]
    links = [
        {"rank": p["rank"], "A": ids[key(p["A"])], "B": ids[key(p["B"])]} for p in edges
    ]
    return {"fragments": sources, "links": links, "checks": checks}


def render_fragments(fragments, limit):
    return "\n".join(
        fragment_text(
            f"U{part['uid']}",
            part["kind"],
            part["path"],
            part["name"],
            part["text"],
            limit,
        )
        for part in fragments
    )


def usage_input(task, evidence):
    request = f"REQUEST\n{task['issue']}"
    if not evidence["fragments"] and not evidence["checks"]:
        return HYPOTHESES, request
    links = "\n".join(
        f"[P{p['rank']} | A=U{p['A']} B=U{p['B']}]" for p in evidence["links"]
    )
    return (
        USES,
        f"""{request}

CHECKS FROM THE AUTHOR
{evidence["checks"]}

FRAGMENTS
{render_fragments(evidence["fragments"], 2600)}

SUGGESTED LINKS
{links}

{request}""",
    )


def malformed_uses(reply):
    rows = reply.get("uses")
    if (
        not isinstance(rows, list)
        or not rows
        or any(
            not isinstance(r, dict)
            or not isinstance(r.get("use"), str)
            or not r["use"].strip()
            for r in rows
        )
    ):
        return "expected a list of use objects with nonempty text"
    return None


def grounded_uses(reply, evidence):
    """Only retrieved identities can be cited. Raw model claims remain in parsed.json."""
    steps = {
        int(x) for x in re.findall(r"^\[step (\d+),", evidence["checks"], re.MULTILINE)
    }
    ids = {f["uid"] for f in evidence["fragments"]}
    rows = []
    for r in reply["uses"]:
        sources = r.get("sources", [])
        step = r.get("step", 0)
        valid = (
            [i for i in sources if type(i) is int and i in ids]
            if isinstance(sources, list)
            else []
        )
        at = step if type(step) is int and step in steps else 0
        if valid or at:
            rows.append({"sources": valid, "step": at, "use": r["use"]})
        else:
            rows.append(
                {"sources": [], "step": 0, "use": r["use"], "origin": "hypothesis"}
            )
    return rows


def catalog(uses, factors):
    # The planner chooses R rows. U numbers are resolved only after that choice.
    displayed = ({k: v for k, v in row.items() if k != "sources"} for row in uses)
    table = "\n".join(
        f"R{i}. {json.dumps(row, ensure_ascii=False)}"
        for i, row in enumerate(displayed, 1)
    )
    if factors:
        table += "\n\nCONTRACT DIMENSIONS\n" + "\n".join(factors)
    return "USAGE SUGGESTIONS\n" + table


def implementation_input(task, uses, factors, *, merged):
    prod = "\n".join(
        diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
    )
    return (
        MERGED if merged else ACTIVATE,
        f"""PUBLIC REQUEST
{task["issue"]}

SUBMITTED PRODUCTION CHANGE
{prod}

{catalog(uses, factors)}

PUBLIC REQUEST
{task["issue"]}""",
    )


def design_input(task, uses, factors, gates):
    activation = "\n".join(gates)
    return (
        DESIGN,
        f"""PUBLIC REQUEST
{task["issue"]}

{catalog(uses, factors)}

ACTIVATION PREDICATES
{activation}

PUBLIC REQUEST
{task["issue"]}""",
    )


def selection(proposals, evidence, uses, *, by_pair=False):
    """Resolve local row numbers to original upstream ranks and observation sites."""
    result = []
    for rank, q in enumerate(proposals["selected"][:10], 1):
        if (
            not isinstance(q.get("basis"), list)
            or not all(type(n) is int and 1 <= n <= len(uses) for n in q["basis"])
            or not isinstance(q.get("rows"), list)
            or not q["rows"]
            or not all(
                isinstance(s, str) and s.strip()
                for s in (q.get("operation"), q.get("read"), *q["rows"])
            )
        ):
            result.append(
                {
                    "rank": rank,
                    "invalid": "incomplete planned experiment",
                    "proposal": q,
                }
            )
            continue
        rows = [uses[n - 1] for n in q["basis"]]
        if by_pair:
            origin = {"pair_ranks": sorted({r["pair"] for r in rows if r["pair"]})}
        else:
            cited = {i for row in rows for i in row["sources"]}
            origin = {
                "source_ids": sorted(cited),
                "pair_ranks": [
                    p["rank"] for p in evidence["links"] if {p["A"], p["B"]} <= cited
                ],
            }
        steps = {row["step"] for row in rows if row["step"]}
        result.append(
            {
                "rank": rank,
                "row_ids": q["basis"],
                "basis": rows,
                **origin,
                "steps": sorted(steps),
                "contrast": q["operation"],
                "change": "\n".join(q["rows"]),
                "read": q["read"],
            }
        )
    if not result:
        raise ValueError("planner supplied no questions")
    return result
