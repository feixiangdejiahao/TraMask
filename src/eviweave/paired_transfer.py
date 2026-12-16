"""R13 plans around ranked pairs. Their identities survive local projection."""

import json
import re

from .agentic_construct import split_prod_patch_by_file
from .usage_projection import project_uses


def pair_input(task, evidence):
    issue = task["issue"]
    return f"""REQUEST
{issue}

CHECKS FROM THE AUTHOR
{evidence["checks"]}

PAIRED USES
{project_uses(evidence["pairs"], {})}

REQUEST
{issue}"""


def pair_suggestions(reply, evidence):
    ranks = {p["rank"] for p in evidence["pairs"]}
    steps = set(
        map(int, re.findall(r"^\[step (\d+),", evidence["checks"], re.MULTILINE))
    )
    rows = []
    for item in reply["uses"]:
        pair = item.get("pair")
        step = item.get("step")
        pair = pair if type(pair) is int and pair in ranks else 0
        step = step if type(step) is int and step in steps else 0
        row = {"pair": pair, "step": step, "use": item["use"]}
        if not pair and not step:
            row["origin"] = "hypothesis"
        rows.append(row)
    return rows


def decision_input(task, factors, uses, *, gates=None):
    """Expose only the R row number for selection. Keep P in the source table."""
    displayed = ({k: v for k, v in row.items() if k != "pair"} for row in uses)
    table = "\n".join(
        f"R{i}. {json.dumps(row, ensure_ascii=False)}"
        for i, row in enumerate(displayed, 1)
    )
    request = "PUBLIC REQUEST\n" + task["issue"]
    sections = [request]
    if gates is None:
        prod = "\n".join(
            diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
        )
        sections.append("SUBMITTED PRODUCTION CHANGE\n" + prod)
    sections.extend(
        ("USAGE EVIDENCE\n" + table, "CONTRACT DIMENSIONS\n" + "\n".join(factors))
    )
    if gates is not None:
        sections.append("ACTIVATION PREDICATES\n" + "\n".join(gates))
    return "\n\n".join([*sections, request])
