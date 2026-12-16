"""Keep the smallest separating example intact from proposal through assignment."""

from itertools import zip_longest

from . import linked_trace
from .agentic_construct import split_prod_patch_by_file
from .contrast_design import CALLER_QUESTIONS, neighbors
from .experiment_input import PROGRAM as BASE_PROGRAM
from .transfer import catalog, malformed_uses, selection
from .usage_projection import project_uses

VIEWS = ("decisions", "trace", "factors")

FORMAT = """

Give a ranked table of independent experiments. Each row is a single public operation with its indispensable setup, the MINIMAL distinguishing input and one close control. Preserve exact arguments, omissions and order. State what to record, not the expected result. Make each usable on its own. No programs.
Return JSON only {"uses":[{"pair":0,"check":0,"use":"condition left undecided","operation":"public call and live setup","rows":["simplest separating use","matched control"],"read":"earliest distinguishing read and timing"}]}. Use integer P and C numbers if available, zero otherwise. About 55 words per experiment."""

GAP_DEFINITION = """A combination gap exists when A and B each provide evidence about behavior, yet their checks leave an interaction undecided. Two plausible implementations could agree on everything observed in A and B and disagree when the conditions meet, are separated, or occur in a different order. Identify the common consumer, the smallest untested relationship and the public read that would tell those implementations apart. Merely running A followed by B does not close the gap. If no credible interaction exists, do not force one.

"""

TRACE = (
    """A and B are two fragments from the same development history. For each useful pair, keep a concrete call from one and vary ONE thing supplied by the other. With the same API transfer a different input or read. With different APIs follow the value, callback or state from producer to consumer. Shared names and nearby arguments alone are weak evidence. If a static suggestion gives a complete example, preserve its exact inputs unless a snippet rules it out.

Which ordinary behavior remains indistinguishable in the recorded executions? A guard can stay accidentally true, two roles may always coincide, a read may be missing on another exit, or an action may never happen between creation and use. Vary the relationship with the other prerequisites fixed. Keep the same handle where identity matters. Check the edits for lost counterexamples, simplified inputs and ignored errors. Reuse a working activation. Cite the C block, never its step number. Give 12-15 distinct experiments, starting with the clearest gaps."""
    + FORMAT
)

DECISIONS = (
    """Design branch coverage examples for ordinary callers of this change. Map each public effect to the first small decision that can change it. Stop tracing each path there. Choose one straightforward call that reaches that decision and a second call varying just the condition. Preserve anything that must be absent. Include ordinary cases which bypass the new code, partial inputs and a downstream read when the effect happens later.

The job is to exercise both interpretations of a requirement, even where the code looks correct. No bug verdict, code review, exhaustive search or predictions. Pick 10 independent, easy-to-execute distinctions."""
    + FORMAT
)

CALLER = CALLER_QUESTIONS + "\nGive 12 complementary contrasts." + FORMAT

CHOOSE = """Choose ten distinct public experiments to detect plausible mistakes. Each R entry contains a concrete testable distinction. Implementation, verification history and an independent user can each be wrong. Treat predictions as untrusted. A good experiment exposes a behavioral difference even if both implementations fit all existing examples.

Group by consumer and observable outcome. Preserve the strongest, simplest discriminating input first. Prefer a demonstrated difference in effect to merely inspecting a related field. Keep rare independent obligations. Two inputs to the same API can exercise different decisions. Do not let exotic variants crowd out ordinary, omitted or partial inputs. When suggestions disagree, keep the call that would decide between them.

Check reachability before choosing. A useful input can falsify a plausible rule while still satisfying the other prerequisites. If two conditions always held together, keep a row where only one holds. If a behavior depends on a transition, choose a live baseline followed by the change and its consequence on the same subject. Prefer variations that exercise an assumption from actual usage or the implementation over guesses from topic similarity.

Each experiment gets one to three R numbers for the same public operation and measurable effect. ALL their distinguishing uses must fit a single short input table. Use an ordinary use together with a complementary activation or timing, e.g. a simple example before adding any extra setting or combining options. Omit redundant or unrelated variants. Do not move conditions from one row into another.
Return JSON only {"selected":[{"basis":[2,8]},{"basis":[4]}]}. Exactly ten in priority order. Use integer R numbers, different first numbers."""

PROGRAM = (
    BASE_PROGRAM
    + """
Each numbered entry supplies required rows of ONE experiment. Implement the simplest distinguishing input from EVERY entry and a matched control. Keep all their concrete values, omissions, order and reads. Combine duplicate controls only. A label like R5 refers to its own setup, inputs and observation. Use a shared helper when useful. The example code settles spelling, imports and initialization. Preserve the original object across a transition, keep an unmasked control and read the effect at the indicated time. Do not substitute the example's easier observation."""
)


def viewpoints(task, evidence, paths):
    request = "PUBLIC REQUEST\n" + task["issue"]
    history = "\n\n".join(
        f"C{i} {block}" for i, block in enumerate(evidence["check_blocks"], 1)
    )
    pairs = project_uses(evidence["pairs"], {})
    _, trace = linked_trace.discovery_input(
        request,
        f"CHECKS FROM THE AUTHOR\n{history}\n\nPAIRED USES\n{pairs}",
        request,
        evidence["hints"],
    )
    change = "\n".join(
        diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
    )
    return {
        "decisions": (
            DECISIONS,
            f"{request}\n\nSUBMITTED PRODUCTION CHANGE\n{change}\n\n{request}",
        ),
        "trace": (TRACE, trace),
        "factors": (
            CALLER,
            f"BASE SIBLING MODULES\n{neighbors(task, paths)}\n\n{request}",
        ),
    }


def malformed(reply):
    error = malformed_uses(reply)
    if error:
        return error
    for i, row in enumerate(reply["uses"], 1):
        inputs = row.get("rows")
        if (
            not isinstance(inputs, list)
            or len(inputs) < 2
            or not all(
                isinstance(text, str) and text.strip()
                for text in (row.get("operation"), row.get("read"), *inputs)
            )
        ):
            return f"incomplete contrast at row {i}"
    return None


def candidates(replies, evidence):
    """Round-robin is also the preregistered order without a separate selector."""
    groups = []
    for view in VIEWS:
        if view not in replies:
            continue
        raw = replies[view]["uses"]
        if view == "trace":
            sources = linked_trace.suggestions(replies[view], evidence)
        else:
            sources = [
                {"pair": 0, "check": 0, "step": 0, "use": row["use"]} for row in raw
            ]
        groups.append(
            [
                dict(
                    source,
                    view=view,
                    operation=row["operation"],
                    rows=row["rows"],
                    read=row["read"],
                )
                for source, row in zip(sources, raw, strict=True)
            ]
        )
    return [row for group in zip_longest(*groups) for row in group if row is not None]


def choose_input(task, table):
    return CHOOSE, "PUBLIC REQUEST\n" + task["issue"] + "\n\n" + catalog(table, [])


def experiments(table, evidence, groups):
    """Each chosen input is a row of the experiment, even after grouping."""
    selected = []
    primary = set()
    for group in groups[:10]:
        ids = group.get("basis") if isinstance(group, dict) else None
        if (
            not isinstance(ids, list)
            or not ids
            or not all(type(i) is int and 1 <= i <= len(table) for i in ids)
            or ids[0] in primary
        ):
            selected.append({"basis": ids})
            continue
        primary.add(ids[0])
        basis = list(dict.fromkeys(ids))
        entries = [(i, table[i - 1]) for i in basis]
        selected.append(
            {
                "basis": basis,
                "operation": "\n".join(
                    f"R{i} {row['operation']}" for i, row in entries
                ),
                "rows": [f"R{i} {cell}" for i, row in entries for cell in row["rows"]],
                "read": "\n".join(f"R{i} {row['read']}" for i, row in entries),
            }
        )
    return selection({"selected": selected}, evidence, table, by_pair=True)
