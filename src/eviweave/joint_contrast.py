"""Design matched interventions from a trajectory and an independent caller."""

from .agentic_construct import split_prod_patch_by_file
from .paired_transfer import pair_input
from .transfer import selection


TRACE = """Reconstruct ordinary uses where a library change may silently fail to compose. For each suggested pair, identify the public consumer, take its working setup from one side and find the implicit condition exposed by the other side. Follow the submitted decision. What accidental equivalence could survive the developer's checks? Find the smallest concrete variation that makes two interpretations observably disagree.

Preserve the real prerequisites, a specific change of relationship and the exact read that would separate the interpretations. Identify conditions always varied together and ones never active together. Look for defaults, values or operations that quietly disappeared from validation, reads replaced by prints, and disagreement between examples and implementation. Recover the two versions. Keep existing callers and ordinary legal inputs. The history and assertions may be mistaken. No verdict or code.

Output JSON only. Use one key "uses" containing an array. Each element has "pair" (integer from the P label, never a U number), "step" (integer check step) and "use" (string: working use | suspected implementation shortcut and what masks it | separating input and read). Use 0 for absent citations. One contrast per P, plus other independent decisions and lost checks, about 20 entries of 60 words each."""


DESIGN = """Construct ten independent public experiments for this library change. Start from the developer's actual uses. Use the user's request to decide which combinations matter. A working example is consistent with several explanations. Find the two INDEPENDENT decisions whose effect the examples cannot distinguish. Prefer an ordinary conflict with a specific implementation choice, even if only one source raises it. Cover distinct effects, including minor obligations, instead of repeatedly varying a popular example.

Choose the public operation and ONE decisive observation first. Work backwards from that observation. Keep the exact setup that reaches the decision. Drop incidental assumptions. Use two independent factors A and B on the SAME subject:
- A is the smallest change that could invalidate the shortcut used in the code. Include an existing ordinary caller, with incidental settings OMITTED. When relevant compare an omission with an explicit value, a primitive with a structured value, or a before with an after.
- B is the circumstance that would expose or conceal A's effect. For example an independent constraint can be satisfied or violated, two roles can refer to the same or different subject, or an earlier operation can leave the original object in a different state.
- Each level is a concrete argument, step, or absence. All FOUR combinations must make sense on the same public operation. Keep competing triggers off. Include a legal positive control. Recalculate actual example values and check whether a mistake would be visible at the specified read. For state, compare the SAME original instance, read before changing it, immediately afterwards and at completion.

The two levels for each factor will be crossed mechanically. Do not handwrite the four combinations or make one factor's value depend on which level of the other was chosen. Give your programmer the numbered source rows for the real setup and all relevant complementary inputs for that effect.

Return JSON only with exactly ten objects under "selected". Each has fields "basis" (array of integer row numbers of related evidence), "operation" (string, public call and fixed prerequisites), "a0", "a1", "b0", "b1" (four strings, each naming the input and exact value or step for that level), "read" (string, what to record and when to separate the behaviors). About 75 words each. No verdicts, predictions or programs. Focus your analysis on actual values and feasibility, under 1200 tokens."""


PROGRAM = """Submit ONE compact zero-assertion experiment with run_probe_test. All reading is done. The request defines the problem. History, code and plans are fallible. Observe actual behavior. Do not infer a verdict.

Implement the FOUR supplied rows with one common public call and one read. Use a short helper taking two independent inputs. Keep the same real entry point, imports, fixture and other necessary setup throughout. Preserve each omission and each explicit setting, especially the ordinary default. Ensure an incidental option, invalid argument or extra event cannot mask the difference. Correct mistaken setup using the real examples. Include a routine successful input. For transitions carry the original subject across the change, read a live baseline, immediately after the change and at completion. Protect other readings when a field is absent. Keep intermediate readings within the corresponding row. Preserve small public results as a whole.

The function MUST return an object with a single key "rows". Its value must be an ARRAY of four objects, not a mapping. Each object's input is its string row label, in order: "00", "01", "10", "11". Example shape for two of the four entries: {"rows":[{"input":"00","phase":"observed","value":3},{"input":"01","phase":"operation","error":"TypeError: bad argument"}]}. Include all four. For each, give input, phase and value or error. Use phase observed on success and setup, operation or read on failure. Catch errors per input. Bound waits. No assertions, suite definitions, imports of tests, reimplementation or placeholders. Use APIs in base or named in the request. Use correct relative paths to the given file. Top-level imports in imports, unindented statements ending in return of an object in body. JS/TS body is async. Check the four calls and observation, then submit."""


def trace_input(task, evidence):
    change = "\n".join(
        diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
    )
    return f"SUBMITTED PRODUCTION CHANGE\n{change}\n\n{pair_input(task, evidence)}"


def hypotheses(kind, scenarios):
    return [{"pair": 0, "step": 0, "use": f"{kind}: {text}"} for text in scenarios]


def design_input(task, uses):
    table = "\n".join(f"{i}. {row['use']}" for i, row in enumerate(uses, 1))
    request = task["issue"]
    return f"""PUBLIC REQUEST
{request}

CANDIDATES (use only row numbers 1 to {len(uses)})
{table}

PUBLIC REQUEST
{request}"""


def experiments(reply, evidence, uses):
    """Expand two independently chosen inputs without another planning pass."""
    proposed = []
    for q in reply["selected"]:
        levels = (q.get("a0"), q.get("a1"), q.get("b0"), q.get("b1"))
        rows = []
        if (
            all(isinstance(value, str) and value.strip() for value in levels)
            and levels[0] != levels[1]
            and levels[2] != levels[3]
        ):
            rows = [
                f"{a}{b}: {levels[a]} | {levels[2 + b]}"
                for a in range(2)
                for b in range(2)
            ]
        proposed.append(dict(q, rows=rows))
    return selection({"selected": proposed}, evidence, uses, by_pair=True)
