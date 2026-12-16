"""Choose current search output or replay a historical cohort without reading labels."""

from eviweave.artifacts import read_json
from eviweave.context_material import load_grounded_evidence, operation_groups, project
from eviweave.linked_trace import history_blocks
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    RESULTS_BM,
    sources,
)
from experiments.behavioral_masking.construct_transfer_20261212.plan import (
    paired_inputs,
)

ARCHIVE = RESULTS_BM / "20261213_construct_context_r01"


def suite_task(task, base, reader):
    """Give the suite author the same import boundary as each single-program writer."""
    from eviweave.agentic_construct import split_prod_patch_by_file
    from eviweave.probe import extract_patch_added_symbols, private_symbols

    def exists(symbol):
        return reader.symbol_exists_at(
            image_id=base["image_id"], head=base["head"], symbol=symbol
        )

    files = split_prod_patch_by_file(task["submitted_patch"])
    added = extract_patch_added_symbols("\n".join(diff for _, diff in files))
    internal = private_symbols(added, added, task["issue"], exists)
    return dict(task, internal_symbols=internal)


def combination_inputs(
    sid, issue, pairs, checks, combinations, method="grounded_minimal"
):
    """Keep restricted inputs scoped to the original reviewed excerpts."""
    history = read_json(checks / f"{sid}.json")["text"]
    if any("input_scope" in pair for pair in pairs):
        from eviweave.grounded import edits

        return {
            "cross": method,
            "input_scope": {str(p["rank"]): p["input_scope"] for p in pairs},
            "pairs": paired_inputs(pairs, "real"),
            "relations": {},
            "changes": {},
            "check_blocks": edits(history_blocks(history)),
        }
    return load_grounded_evidence(combinations / sid, issue, history, method=method)


def inputs(sid, pairs, method, checks):
    """Replay the original cohort and its archived static analysis."""
    result = {
        "pairs": paired_inputs(pairs, "real"),
        "cross": method,
        "relations": {},
        "processes": [],
        "check_blocks": [],
    }
    if method == "cross_a":
        return result
    case = read_json(ARCHIVE / f"cases/{sid}.json")
    records = list(sources(sid, pairs, align_carriers=True))
    if case["programs"]:
        directed = read_json(ARCHIVE / f"directed/{sid}.json")
        links = project(
            records,
            case,
            directed,
            distinct_reads=method == "grounded",
        )
        result["relations"] = {str(k): v for k, v in links.items()}
    if method in {"grounded", "grounded_transfer"}:
        result["operations"] = operation_groups(records, case)
    if method in {
        "grounded",
        "grounded_minimal",
        "grounded_reuse",
        "grounded_challenge",
        "grounded_transfer",
    }:
        from eviweave.anchored_transfer import project as changes
        from eviweave.grounded import edits

        result["changes"] = {
            str(n): edit for n, edit in changes(records)["changes"].items()
        }
        blocks = history_blocks(read_json(checks / f"{sid}.json")["text"])
        result["check_blocks"] = edits(blocks)
    if method == "cross_c":
        result["check_blocks"] = history_blocks(
            read_json(checks / f"{sid}.json")["text"]
        )
        for rank, doc, pick, _, _ in records:
            if "input_scope" in doc:
                continue
            for k in "AB":
                logs = case["programs"][pick[k]]["processes"]
                if logs:
                    refs = ", ".join(f"{p['ref']} {p['status']}" for p in logs)
                    result["processes"].append(f"P{rank}.{k} {refs}")
    return result
