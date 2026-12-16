"""Carry observation-preserving changes from static matches through test selection."""

from . import witness
from .experiment_input import ROW_FORMAT
from .static_variations import _observations, concrete_edits
from .validation_use import context_differences

PROGRAM = (
    """Submit one zero-assertion run_probe_test now. Use the real public API. Historical expectations, the submitted implementation and the plan are fallible. Keep the most discriminating source input intact. If a fixed change is supplied, execute it exactly on the working example. Transfer only the changed stimulus. Preserve how the observed object is created, activated and read. Do not reimplement, rewrite, replace or bypass the behavior under test.

Execute the smallest ordinary case and its matched change. Include a richer example as well when it could mask the effect. Keep deliberate omissions absent. Use actual working calls, including any ordinary alternate entry point specified. On transitions retain the original handle, establish the baseline, make one change, record the immediate state before cleanup and the eventual result. Keep the observation live even after a caught exception. Record concrete intermediate values and original public output, not your interpretation or a comparison to a prediction.

Use the destination file's real imports and setup. Never import test files. No test declarations, assertions, unbounded waits or placeholder submissions. Keep top-level imports in imports. The unindented body runs inside a function (async in JS/TS), ending with return of a plain JSON object. Isolate each input from failures of other inputs. Submit once."""
    + ROW_FORMAT
)

GUIDE = """
A combination gap is a relationship left undecided by checks that exercise its parts separately. Start at an actual read. Preserve the object and conditions making it informative. Transfer the smallest change of value, omission or order from another use. A shared operation or differing slot only tells you where to look. Do not treat it as an edit. If the read needs one more enabling condition, look at the same operation across the other pairs. Retain an ordinary unmodified example. Prefer an unresolved discrepancy in the author's checks over a speculative new feature."""

CHOOSE = (
    witness.CHOOSE
    + """
Start with the most direct evidence of a discrepancy. Each FIXED CHANGE already identifies a concrete comparison. Include it once, citing its R number, and preserve its exact operands. For remaining questions keep the observations on the live example, even when borrowing a condition from another example. An ordinary failing case is worth retaining even when a complex case seems stronger. Include the earliest probe of a missing side effect. Ensure distinct effects and minor requirements have room."""
)


def fixed_change(pair, matches):
    """Only materialize changes with a known operation, operands and read."""
    edits = list(dict.fromkeys(concrete_edits(pair["A"], matches)))
    for m in matches:
        rel = m["relation"]
        kind = m["origin"]
        if kind == "spelling_contrast":
            edits.append(
                f"Keep the original expression with {rel['token']} in its non-normalized spelling. Change only {rel['option']} from {rel['before']} to {rel['after']}. Read the full formatted result."
            )
        elif kind == "receiver_return":
            plan = rel["plan"]
            side = "A" if rel["A"] == plan["normal"] else "B"
            normal, failed = plan["normal_use"], plan["exceptional_use"]
            slots = ", ".join(normal["constructor_slots"][1])
            (instruction,) = _observations([m])
            edits.append(
                f"On both inputs use {side}'s original live constructor with {slots}. Change only the payload to the failing example's payload, keeping the delivery mechanism. {instruction} Confirm {failed['guard']} occurs during actual consumption."
            )
        elif kind == "state" and rel["kind"] == "retained_completed":
            left, right = rel["left"], rel["right"]
            edits.append(
                f"Retain the first {left['store']} separately. Wait for completion, confirm applied {right['read']} and idle. Trigger a fresh uncached operation as in {right['next']}, record that the next call starts and read the saved {left['read']} before teardown. Compare a pending operation."
            )
        elif kind == "default_contrast" or (
            kind == "operand" and rel["kind"] == "callback_contrast"
        ):
            edits.extend(_observations([m]))
            if kind == "operand":
                edits.append(
                    "Read actual callback invocations and the returned results."
                )
        elif kind == "observation_scope" and rel["host"]["scope"] == "sibling_fields":
            a, b = rel["host"], rel["donor"]
            edits.append(
                f"Cross the outer selection on {a['types']} with {b['hop']}.{b['field']} on an independently selected nested value. Use the same enabled processing, vary which type matches in BOTH directions, inspect both levels' messages and {a['field']} separately."
            )
    return " ".join(dict.fromkeys(edits))


def project(records):
    """Preserve static contrasts and separate them from symmetric search coordinates."""
    changes = {}
    locations = {}
    for rank, doc, pick, supports, matches in records:
        if "input_scope" in doc:
            continue
        change = fixed_change(doc, matches)
        if change and change not in changes.values():
            changes[rank] = change
        operations = {pick[k]: set() for k in "AB"}
        for s in supports:
            for p in s["source_profiles"]:
                operations[p["program"]].update(r["api"] for r in p["rows"])
        both = operations[pick["A"]] & operations[pick["B"]]
        links = [
            f"{r['operation']} ({', '.join(r['varies'])})"
            for r in context_differences(supports)
            if r["operation"] in both
        ]
        if not change:
            links = list(_observations(matches)) + links
        if links:
            locations[rank] = list(dict.fromkeys(links))[:3]
    return {"changes": changes, "locations": locations}


def viewpoints(task, evidence, paths):
    views = witness.viewpoints(task, evidence, paths)
    system, body = views["trace"]
    pointers = "\n".join(
        f"P{k}: {', '.join(v)}" for k, v in evidence["locations"].items()
    )
    fixed = "\n".join(f"P{k}: {v}" for k, v in evidence["changes"].items())
    views["trace"] = (
        system + GUIDE,
        body
        + "\n\nSHARED OPERATIONS OR LOCATIONS (no direction implied)\n"
        + pointers
        + "\n\nCONCRETE CHANGES\n"
        + fixed,
    )
    sys, body = views["decisions"]
    views["decisions"] = (
        sys
        + "\nPrioritize actual deviations in common calls. Check each independent requested clause. Give concise findings, one per consumer or independent effect.",
        body,
    )
    return views


def candidates(answers, evidence):
    rows = [
        {"pair": rank, "step": 0, "use": "FIXED CHANGE: " + change}
        for rank, change in evidence["changes"].items()
    ]
    return rows + witness.candidates(answers, evidence)


def choose_input(task, table):
    _, body = witness.choose_input(task, table)
    return CHOOSE, body


def experiments(reply, evidence, table):
    selection = witness.experiments(reply, evidence, table)
    # Bind each precomputed change to one experiment. Never increase the budget.
    assigned = set()
    for i, change in enumerate(list(evidence["changes"].values())[:10], 1):
        match = next(
            (
                s
                for s in selection
                if s["rank"] not in assigned
                and "invalid" not in s
                and i in s["row_ids"]
            ),
            None,
        )
        if match is None:
            # A short planner reply can leave fewer slots than distinct changes.
            if len(assigned) == len(selection):
                selection.append({"rank": len(selection) + 1})
            slot = next(s for s in reversed(selection) if s["rank"] not in assigned)
            row = {
                "operation": "Use the public call in the cited pair.",
                "basis": [i],
                "rows": [change],
                "read": "Compare actual observations at the indicated point.",
            }
            (match,) = witness.experiments({"selected": [row]}, evidence, table)
            match["rank"] = slot["rank"]
            selection[slot["rank"] - 1] = match
        else:
            match["change"] = "FIXED CHANGE: " + change + "\n" + match["change"]
        assigned.add(match["rank"])
    return selection
