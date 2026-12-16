"""Preserve the witness for a missing interaction from discovery to execution."""

from .agentic_construct import split_prod_patch_by_file
from .contrast_design import axis_input
from .experiment_input import PROGRAM as WRITE
from .paired_transfer import pair_input, pair_suggestions
from .transfer import DESIGN, catalog, selection

TRACE = """Recover distinctions missing from the developer's usage examples. Each ranked pair relates a use to another use or piece of implementation. Find the public consumer where the two matter together. Preserve the real working call from one side. Change one relationship using concrete material from the other side and give the earliest public observation where this matters.

Examine the verification trajectory for counterexamples quietly removed, accommodations after a failure, assertions that became prints or conditions kept accidentally identical. Recover BOTH versions. A check or comment does not define correctness. Preserve the simplest ordinary call. Give the exact input needed to make the variation affect this particular read. An effect may be transient or visible only in side effects.

Return JSON only {"uses":[{"pair":1,"step":0,"use":"actual public use and inputs | relationship never independently exercised | precise variation and read"}]}. Give one entry per original P number plus distinct lost checks and ordinary missing interactions, 16-20 short entries of about 55 words each. Use the supplied P and step numbers or integer 0 when absent. No scores, verdicts or programs."""


DECISION = """Which ordinary combinations could a partial implementation get wrong despite passing the developer's own checks? Read the change as a maintainer. Trace concrete values for each independent clause of the request to the public effect. Look for a plausible discrepancy between natural usage and the code as written. Do not assume a bug.

Identify the relation that would hide the discrepancy in a conventional working example. Give a minimal pair of calls breaking just that relation. State which prerequisites must still hold, any argument that must be ABSENT and the earliest public read or side effect revealing the distinction. Follow the actual decision, including paths where it is skipped. Check whether some other condition would decide the result regardless. Preserve the most telling concrete case, even for a minor clause.

Return JSON only {"gates":["actual code decision and possible masking | concrete separating input and control | exact read and timing"]}. Give 12-16 independent decisions of about 60 words. No rankings, programs or verdicts."""


CHOOSE = (
    DESIGN
    + """
R rows come from the developer trajectory, an independent caller or an implementation decision. Cite ALL relevant R rows in basis, including those giving a necessary precondition, a decisive omission or a read. When ideas disagree, retain the concrete input on which they disagree and observe the difference directly. For each effect keep a runnable use of the actual API. Check that a partial implementation which passes the working example could be told apart with your exact contrasting inputs and read."""
)


PROGRAM = (
    WRITE
    + """
Keep each distinguishing input and its observation together. Verify the executable arguments against the source uses. A missing argument can be decisive: keep it absent in that row. Do not add a workaround that bypasses the condition being tested. Use the project's actual entry point and working setup. Return the whole small result when practical, including the direct effect as well as any final projection."""
)


def viewpoints(task, evidence, paths):
    """Independent views of the same problem, before any experiment is chosen."""
    change = "\n".join(
        diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
    )
    return {
        "trace": (TRACE, pair_input(task, evidence)),
        "factors": axis_input(task, paths),
        "decisions": (
            DECISION,
            f"REQUEST\n{task['issue']}\n\nSUBMITTED PRODUCTION CHANGE\n{change}\n\nREQUEST\n{task['issue']}",
        ),
    }


def candidates(replies, evidence):
    """Share one numbering across views. Only retrieved uses have P and step IDs."""
    table = pair_suggestions(replies["trace"], evidence)
    table.extend(
        {"pair": 0, "step": 0, "use": "Caller: " + row["contrast"]}
        for row in replies["factors"]["selected"]
    )
    table.extend(
        {"pair": 0, "step": 0, "use": "Implementation: " + text}
        for text in replies["decisions"]["gates"]
    )
    return table


def choose_input(task, table):
    request = "PUBLIC REQUEST\n" + task["issue"]
    return CHOOSE, "\n\n".join((request, catalog(table, []), request))


def experiments(reply, evidence, table):
    return selection(reply, evidence, table, by_pair=True)
