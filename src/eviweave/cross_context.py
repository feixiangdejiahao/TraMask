"""Complete a missing comparison directly from ranked, source-bound uses."""

from .usage_projection import fragment_text

DESIGN = """Design small public API tests directly from ranked pairs of uses. A combination gap is a behavior left undecided by checks that exercised its conditions separately. An example observes x through r, another observes y through s. What would y expose through r on the first working setup? A condition can be a value, a relationship between operands, or when an operation runs. A consumer or observation may itself be the missing ingredient.

For each P keep a working public use. Name the specific side (Pn.A or Pn.B) and operation. Transfer the smallest meaningful condition, preserving everything needed to make the SAME read informative. Use another P, either side, to supply a missing condition or read. Rebind an input to the actual subject. A static link identifies where to look and may be incidental. A declaration supplies structure only. Use historical checks when available to resolve uncertain setup, ordering or an overlooked discrepancy. Preserve its exact input. Check expectations against the public request. Do not assume the change is wrong.

Could two implementations agree on the old examples but differ at your exact read? Remove other triggers that would hide this distinction. Confirm the action really happens, preserving first use, actual omissions and ordinary values. Observe the live subject at the first distinguishing moment. Keep a simple ordinary control. Cover independent clauses of the request including small exceptions. Verify real public behavior without predicting which outcome is correct.

Return JSON only {"selected":[{"anchor":1,"borrow":[2],"checks":[],"keep":"P1.A concrete working call and enabling conditions","transfer":"specific source condition from P1.B or P2.A to cross into this use","control":"exact ordinary input","variant":"exact simplest discriminating input","read":"proof the operation ran and public read, subject and time"}]}. Use integer P numbers for anchor and borrow, integer C numbers for checks. Lists can be empty. Cite all materials needed by the programmer. At most ONE record per distinct anchor, never more than ten. Borrowing does not spend a slot. Use as many anchors as support distinct, executable comparisons. Skip duplicates and unrelated anchors. Keep each record concise, about 80 words. No code, verdicts or analysis report."""


def uses(pairs):
    """Use the same pair-side addresses in planning and in each writer request."""
    pieces = {}
    for pair in pairs:
        for k in "AB":
            part = pair[k]
            key = (part["path"], part["name"], part["kind"], part["text"])
            pieces.setdefault(key, []).append(f"P{pair['rank']}.{k}")
    return "\n".join(
        fragment_text(" = ".join(tags), kind, path, name, text, 3200)
        for (path, name, kind, text), tags in pieces.items()
    )


def design_input(issue, evidence):
    sections = [
        "PUBLIC REQUEST\n" + issue,
        "RANKED USES\n" + uses(evidence["pairs"]),
    ]
    if evidence["relations"]:
        sections.append(
            "STATIC LINKS (fragment line numbers, possible flows only)\n"
            + "\n".join(f"P{n}\n{link}" for n, link in evidence["relations"].items())
        )
    if evidence["processes"]:
        sections.append(
            "SOURCE VERSION PROCESSES (exit status is not evidence of a particular call)\n"
            + "\n".join(evidence["processes"])
        )
    if evidence["check_blocks"]:
        sections.append(
            "HISTORICAL CHECKS (only cite if needed)\n"
            + "\n\n".join(
                f"C{n} {block}" for n, block in enumerate(evidence["check_blocks"], 1)
            )
        )
    sections.append("PUBLIC REQUEST\n" + issue)
    return DESIGN, "\n\n".join(sections)


def experiments(reply, evidence):
    """Bind concrete plans once. Invalid references consume their assigned slot."""
    ranks = {p["rank"] for p in evidence["pairs"]}
    used, result = set(), []
    blocks = evidence["check_blocks"]
    for i, row in enumerate(reply["selected"][:10], 1):
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k].strip()
            for k in ("keep", "transfer", "control", "variant", "read")
        ):
            result.append({"rank": i, "invalid": "missing experiment text"})
            continue
        anchor, borrow, checks = row.get("anchor"), row.get("borrow"), row.get("checks")
        if type(anchor) is not int or anchor not in ranks or anchor in used:
            result.append({"rank": i, "invalid": "missing or repeated anchor"})
            continue
        used.add(anchor)
        if (
            not isinstance(borrow, list)
            or any(type(k) is not int or k not in ranks for k in borrow)
            or not isinstance(checks, list)
            or any(type(k) is not int or not 1 <= k <= len(blocks) for k in checks)
        ):
            result.append({"rank": i, "invalid": "unbound P or C reference"})
            continue
        ids = list(dict.fromkeys([anchor, *borrow]))
        checks = list(dict.fromkeys(checks))
        steps = [int(blocks[n - 1].split(",", 1)[0].split()[1]) for n in checks]
        basis = [{"pair": k, "step": 0, "check": 0, "use": f"P{k}"} for k in ids]
        basis.extend(
            {"pair": 0, "step": step, "check": n, "use": f"C{n}"}
            for n, step in zip(checks, steps, strict=True)
        )
        result.append(
            {
                "rank": i,
                "anchor": anchor,
                "pair_ranks": ids,
                "checks": checks,
                "steps": steps,
                "basis": basis,
                "contrast": row["keep"],
                "change": f"Transfer {row['transfer']}\nControl {row['control']}\nVariant {row['variant']}",
                "read": row["read"],
            }
        )
    return result


def writer_context(item, evidence):
    """Send only the originally cited uses, links and checks, with no new retrieval."""
    pairs = [p for p in evidence["pairs"] if p["rank"] in item["pair_ranks"]]
    examples = uses(pairs)
    for p in pairs:
        key = str(p["rank"])
        if key in evidence["relations"]:
            examples += (
                f"\nP{key} static links (possible flows only)\n"
                + evidence["relations"][key]
            )
    history = "\n\n".join(
        f"C{n} {evidence['check_blocks'][n - 1]}" for n in item["checks"]
    )
    return "CITED USES", examples, history, ""
