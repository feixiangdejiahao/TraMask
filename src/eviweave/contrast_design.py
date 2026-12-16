"""Identify checkable distinctions before spending a native execution slot."""

from .agentic_construct import split_prod_patch_by_file
from .usage_projection import project_uses

ACCEPTANCE = """You are a library maintainer reconstructing the behavioral acceptance criteria for a public change. The code examples were found while the original developer worked. A pair links an existing use to another use or implementation. A previous example can reflect an incorrect assumption.

Recover the most natural, *ordinary* examples an independent user would use to test the specification, including exact phrases, notes and interactions between features. Use actual call sequences to find missing cells: which two requirements met separately would a user rely on together? Identify the particular inputs, relationships, defaults or action order that should be varied on the SAME public operation and what must be observed. Preserve the simplest standard case even if a more elaborate combination seems appealing. Include meaningful errors and a valid control.

List 10-16 concise, distinct coverage obligations. One line each: requirement | decisive variations | distinguishing observable. Be specific about inputs. Describe behavior, do not write test code or decide the verdict. No introduction."""


def acceptance_input(task, pairs, history):
    uses = project_uses(pairs, history["exit_codes"])
    return ACCEPTANCE, f"RANKED EXAMPLES\n{uses}\n\nPUBLIC REQUEST\n{task['issue']}"


GAPS = """Find concrete omissions from the developer's testing of a library change. Treat the submitted code and all earlier expectations as hypotheses, never as correct by default. Your job is to predict where a regular acceptance check might reveal a real difference. No verdict is required.

For each important behavioral clause, trace a public call through the code and compare the user's natural interpretation with what the implementation will actually do. Inspect the guards, defaults, return points and interactions, including what the code inadvertently forbids or enables. Look at the checks the developer changed or wrote once and left behind: what plausible input disappeared, what extra setup makes them pass, what error did they just print or accept? Preserve all shared prerequisites. Often two plausible interpretations are each consistent with existing checks. What smallest ordinary use separates them? Prioritize an observable mismatch motivated by code over generic stress testing. Preserve disagreements even when the contract is ambiguous.

Respond with JSON only {"gaps":[{"choice":"specific assumption made by a code expression","cross":"specific public scenario including inputs, hidden relationship or timing, then observation making the assumption visible"}]}. Give 10 to 15 different concrete gaps, strongest first, <=60 words each. No runnable code or generic explanation."""


def discrepancy_input(task, history, choices, obligations):
    prod = "\n".join(
        text for _, text in split_prod_patch_by_file(task["submitted_patch"])
    )
    return (
        GAPS,
        f"""USER REQUEST
{task["issue"]}

SUBMITTED PRODUCTION CHANGE
{prod}

HISTORICAL VALIDATION EXCERPTS, NOT CONTRACTS
{history}

ORDERED PUBLIC SYMBOLS FROM DEVELOPER CHOICES (retrieval clues only)
{choices}

POTENTIAL ACCEPTANCE OBLIGATIONS (untrusted sketches)
{obligations}

Check the actual submitted behavior against the user request, including what these sketches overlooked:
{task["issue"]}""",
    )


CROSS = """Look for contrasts that the developer's examples could not distinguish. Earlier checks and opinions are not specifications. The developer may have been quite confident and still tested the wrong thing.

At one concrete consumer keep the common working setup and make the two sides of a ranked pair interact there. If both directions are meaningful describe both. If both sides change something, hold one fixed and vary the other. Consider coupling inputs that were always separated, breaking a coincidence always present, or moving an intervening action between two calls on the same object. Look especially for where two constraints become active on the same value, when one is satisfied and the other is not. Don't merely concatenate examples. Observe at the earliest point where effect and no effect can be distinguished. Include simple cases a user can reach without elaborate workarounds.

Identify checks edited away, counterexamples printed and ignored and unresolved choices from history. Keep both the old and new condition if their contrast matters. Capture an exact operation and inputs plus the key observation, not guesses at the correct output.

Return JSON only {"gaps":[{"choice":"pair or step and implicit assumption","cross":"small matched variations at the consuming call with concrete values and what to observe"}]}. Give 10 to 14 diverse concise contrasts. Use the most interesting interactions first, <= 65 words each, no test code."""


def crossing_input(task, pairs, checks, choices):
    return (
        CROSS,
        f"""PUBLIC REQUEST
{task["issue"]}

CHECKS FROM THE DEVELOPER'S TRAJECTORY
{checks}

PUBLIC SYMBOLS NEAR ALTERNATIVES AND CHANGED EXPECTATIONS
{choices}

RANKED PAIRS
{project_uses(pairs, {})}

PUBLIC REQUEST
{task["issue"]}""",
    )


RELATIONS = """Identify execution relationships missing from the ranked usage pairs. For EVERY ranked pair (P1, P2, ...), formulate one minimal public change to an actual use. The input is historical and may be wrong; use it to locate concrete API setups. Prefer the simplest canonical use with a high chance of distinguishing two plausible implementations.

Look for relationship boundaries between the two examples at the exact point where data or control is consumed. Preserve the common enabling calls and exact observations. Examples of relationship changes: same instance versus fresh one across a change of context; two arguments accidentally disjoint now sharing a value or referring to related parts of the same entity; use B as the *inner* input of A and vice versa, including nontrivial compositions; call with and without a working-example accommodation. Give specific expressions, nesting or order. Where the use is a collection of alternatives, exercise complementary choices together, not just individually. If a distinction affects only a side effect, give its direct observation. Use natural inputs from the issue. Never infer a failure merely from an uncertainty.

Return JSON only {"gaps":[{"choice":"Pn and operation, relationship assumed","cross":"specific variation AND control at this site, decisive observations"}]}. Keep exactly one row per ranked pair, original order. Each <=80 words. Do not write executable tests."""


def relation_input(task, pairs):
    # Keep each pair intact here, independent of the shared overview's excerpt budget.
    ctx = "\n".join(project_uses([p], {}) for p in pairs)
    return RELATIONS, f"PUBLIC REQUEST\n{task['issue']}\n\nRANKED USES\n{ctx}"


RANK = """Rank the ten most informative contrasts to test a public library change. You have a user's request and several views of where a submission could disagree with normal use. Entries describe hypotheses, not ground truth. Labels A are ordinary acceptance obligations, P are local edits to actual pairs, H are discrepancies between developers' historical checks, D are code-level concerns where available.

Optimize marginal coverage of likely *behavioral* mistakes. Read the whole request including notes. Prefer ordinary cases likely in independent acceptance tests, especially where a small edit to a seen use can make an implementation choice matter. A subtle difference in a basic valid or invalid use beats exotic error paths. A developer test, a comment, or earlier reasoning may have assumed the wrong expectation. Ambiguity is a reason to measure, not to drop the case.
- Give priority to a specific missing condition or observation supported by multiple views or by a concrete code choice. Check for a condition that the implementation unnecessarily adds, or drops. What input changes whether it holds? Include both a minimum working control and the discriminating case. A true new interaction which none of the proposals noticed is welcome.
- After selecting a contrast, prefer a different cause and public requirement. Fuse complementary suggestions about the SAME operation into a single short matched set of inputs. One interaction per slot, no unrelated suites. Preserve the exact differentiating values, call order and observations when fusing. Avoid testing the same risk ten ways.
- Before committing, check for overlooked ordinary variants. Where two uses interact, cross the actual inputs at the consumer and consider both directions. Unite options formerly used one at a time. Compare explicitly configured and natural default behavior. Include the point when the effect is visible, even when final outputs are identical.
- An independent programmer will see only the selected instruction, the issue, and examples. In each instruction make the decisive case explicit, including necessary initial state, concrete values, precise operations and direct observation. Ensure typical public use without a workaround is covered. No verdict, runnable code or just topic names.

Return JSON only {"selected":[{"sources":"A3 H1 ...","contrast":"one precise public operation, its decisive matched variants, and exact observations"}]}. Exactly ten nonredundant entries, strongest first, 45-90 words per contrast. Use compact input tables for matching variants."""


def ranking_input(issue, acceptance, proposals):
    lines = [line.strip() for line in acceptance.splitlines() if line.strip()]
    rows = [f"A{i} {line}" for i, line in enumerate(lines, 1)]
    for key, view in proposals.items():
        rows.extend(
            f"{key}{i} {row['choice']} | {row['cross']}"
            for i, row in enumerate(view["gaps"], 1)
        )
    return RANK, "REQUEST\n" + issue + "\n\nCANDIDATES\n" + "\n".join(
        rows
    ) + "\n\nREQUEST\n" + issue


def evidence_relevance(question, docs):
    """Weight shared identifiers by rarity within the submitted evidence."""
    import re
    from collections import Counter
    from math import log

    def tokens(text):
        return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text.lower()))

    query = tokens(question)
    words = {doc: tokens(doc) for doc in docs}
    df = Counter(term for doc in docs for term in words[doc])

    def relevance(doc):
        return sum(log((len(docs) + 1) / df[t]) for t in sorted(words[doc] & query))

    return relevance


def related_evidence(item, pairs, checks):
    """Retrieve nearby setups for one contrast without competing assignments."""
    import re

    examples = re.split(r"\n\n(?=\[step \d+,)", checks)
    bodies = [p["A"]["text"] + "\n" + p["B"]["text"] for p in pairs]
    relevance = evidence_relevance(item["contrast"], examples + bodies)

    # Retain the proposed pair when cited. For other sources, rank by the
    # contrast's rare identifiers instead of shortening the entire history.
    cited = set(item["pair_ranks"])
    ordered = sorted(
        zip(pairs, bodies, strict=True),
        key=lambda pair: (pair[0]["rank"] in cited, relevance(pair[1])),
        reverse=True,
    )
    return [p for p, _ in ordered], sorted(examples, key=relevance, reverse=True)


def ground_contrast(item, pairs, checks):
    ordered, examples = related_evidence(item, pairs, checks)
    return ordered[:2], "\n".join(examples[:4])


def execution_focus(item, setups):
    return f"""HISTORICAL SETUPS. Adapt paths and ignore every assertion. Examples can be outdated.
{setups}

POSSIBLE CONTROL (use only if it checks the same effect, ignore verdicts)
{item["variation"]}

YOUR ONE ASSIGNED CONTRAST (primary)
{item["contrast"]}

Observe this actual interaction. A prior opinion about the intended outcome is never an oracle. Keep the prerequisites in working examples. Include both matched variants even when a working example exercised only one. Record actual effects and exceptions separately."""


SENSITIVITY = """You have ten slots to independently test the requested library change. A prior ranking tried to cover each topic. Repair its most dangerous blind spots: ordinary concrete executions that would STILL PASS ALL THOSE CHECKS even though the behavior is wrong. A topic name may be covered without exercising the relevant condition. Use the submitted implementation to identify assumptions, not as a specification.

For each requirement look for ONE ACCIDENTAL EQUIVALENCE between tested cases:
- What do existing callers normally omit or supply only in part? Always compare the minimal, default public invocation to explicitly configured behavior when the option matters. For structured inputs include ordinary scalars, missing fields and mixed forms. Check the common base behavior inside the new feature too.
- Where independently tested options or constraints meet, vary their RELATION. Include both acting together on the SAME underlying subject as well as different ones. If one constraint specializes the other, deliberately satisfy just one on an already established subject. Nest in BOTH directions; use an alternative inside a repeated value, not only alternatives around it. Check the exact branch by tracing concrete values, including all prerequisite thresholds. Cross a representation with the setting that would actually CHANGE it.
- Stateful behavior: separate creation, activation and use. Keep the original live handle across a policy/context change and compare to fresh creation; read the baseline THROUGH the public observer, perform exactly one change, read again through the same interface. Check transient and post-error effects on the same instance. Expose accidental dependencies on order or overlap.
- Ask which natural base-library usage breaks because the new code changes its environment. Try the standard calling / binding conventions. Check the unmodified, still active neighbor of a changed or suppressed operation, including a context-dependent consumer across that boundary.

Treat the above as general ways to discover missing combinations, not a checklist to force. Inspect the code and resolve the most plausible discrepancies into concrete inputs, including simple valid controls. DO NOT miss inexpensive omissions in ordinary contract clauses while chasing obscure bugs. Keep strong inputs from the draft, RESTORE stronger discarded alternatives and merge only closely related variants of one public interaction into a compact table. Replace redundant items. Preserve direct observations even if the expected result is debatable. Ignore every earlier verdict.

Return JSON only {"selected":[{"sources":"space-separated original proposal IDs e.g. P3 D4 or new","contrast":"one actionable public interaction with exact setup, concrete matched inputs, decisive operations and observations; name what would otherwise mask the effect"}]}. Exactly ten entries strongest first, 70-120 words each, no executable test code. Each independent programmer sees only ONE instruction, the issue and historical examples. Be explicit about what to check and how to reach it, not about expected results."""


def neighbors(task, paths):
    from pathlib import PurePosixPath

    changes = split_prod_patch_by_file(task["submitted_patch"])
    # Local file names suggest existing operations that callers may compose with
    # the change, even when absent from the developer's own tests.
    folders = {PurePosixPath(path).parent for path, _ in changes}
    neighbors = []
    for file in map(PurePosixPath, paths):
        if file.parent in folders and file.suffix in {
            ".py",
            ".ts",
            ".js",
            ".tsx",
            ".jsx",
        }:
            neighbors.append(str(file))
    return ", ".join(neighbors)[:6000]


def refinement_input(task, draft, catalog, paths):
    changes = split_prod_patch_by_file(task["submitted_patch"])
    prod = "\n".join(text for _, text in changes)
    ranked = "\n".join(f"{r['rank']}. {r['sources']} | {r['contrast']}" for r in draft)
    return (
        SENSITIVITY,
        f"""REQUEST
{task["issue"]}

BASE SIBLING MODULES
{neighbors(task, paths)}

SUBMITTED PRODUCTION CHANGE
{prod}

INITIAL PROPOSAL CATALOG
{catalog}

DRAFT RANKING TO REPAIR
{ranked}

RECHECK THIS REQUEST, including uses silently missed by all prior proposals
{task["issue"]}""",
    )


CALLER_QUESTIONS = """You design public regression tests from an issue alone. Derive a minimal set of situations in which correct support for each clause separately does NOT guarantee support for their conjunction. The programmer testing a new API usually sets every option and uses fresh, unrelated objects. Force yourself to think like an existing caller, composing with pre-existing behavior. Invent faults that would survive all straightforward checks. Prefer ordinary uses over exotica.

Use natural contrast tables. First identify two dimensions which can vary INDEPENDENTLY and name an observable operation which consumes BOTH. Keep the base use intact. Instantiate the off-diagonal cells explicitly, not a general suggestion to combine:
* Intersect two roles of the very same object. Where one condition is more specific than another, make the specific and general constraints refer to the SAME thing, checked together in one operation. Arrange the earlier state so the broad condition already held and only one event actually happens. Evaluate a control where both are new. Observe baseline and fresh observations after the change.
* Intersect lifetimes. Define an object before changing global conditions; change a setting between definition and first real use of that same object. Compare making the object after the change. Test state BOTH before and after commit. Separate the feature's causal effect from other automatic triggers; make those inactive.
* Intersect data shapes. Include primitive-only, multi-valued and nested inputs. Supply part of a multi-field value with non-empty defaults and read all fields. For composing constructs, embed alternatives inside a repeated or recursive element and vice versa. Ensure valid non-trivial controls and one distinguishable violation.
* Pair a new feature with existing configuration, conventions and consumers. Observe under common alternative representations, name bindings or policy settings (including omitted), especially when an example silently assumes one. Probe a still-active context-sensitive neighbor crossing a boundary change. Follow an error or an early exit all the way to its externally visible side effects.
For each contrast state both factors as concrete arguments or steps, without repeating the same combination with renamed inputs. Preserve simple examples. These are general prompts for discovering independent variables. Use only meaningful ones, and find others from the actual issue. Favor a compact, canonical execution over broad scenario descriptions."""

AXES = (
    CALLER_QUESTIONS
    + """

Return JSON only {"selected":[{"sources":"new","contrast":"two dimensions, specific matched variants including inputs/order, precise public observation and what would otherwise mask the effect"}]}. Give exactly 12 complementary high-value interactions for this request, 50-75 words each; no test programs, no verdicts."""
)


def axis_input(task, paths):
    return (
        AXES,
        f"BASE SIBLING MODULES\n{neighbors(task, paths)}\n\nREQUEST\n{task['issue']}",
    )


WEAVE = """Allocate exactly ten public probes to a library request. Several independent sets of ideas are shown. U starts from ordinary user obligations and developer usage pairs, C considers code concerns as well, S checks discriminating conditions against the actual implementation, X independently crosses requirements. All are fallible, especially assertions of expected outcomes. No verdict needed.

Maximize the NUMBER OF DISTINCT PLAUSIBLE IMPLEMENTATION MISTAKES REVEALED. Don't vote by frequency: a rare, concrete discriminating condition can be the key observation. For each named requirement ask what a programmer reusing the library would naturally try. Don't lose a minor clause just because an elaborate central feature dominates the proposals. Cover every significant public consumer. Prefer supported, easy to reach mistakes to esoteric cases.

1. Group proposals about the same public operation AND effect. Spend one slot on one causal question. Select the most valuable groups first. Capture complementary inputs as a small matched table around that question, never as a suite of unrelated tests. Avoid duplicates. Derive stronger variations from disagreements in use or interpretation.
2. Preserve the specific inputs that make the S checks discriminating. Repair their assumptions by comparing with U and X. Include high-value variations unique to those views, especially an ordinary default crossing an explicit option, a partial value with other populated defaults, a simple scalar control versus a complex value, a dependency overlapping its own more specific constraint, or a change between creation and use. Include actual productive inputs where omission matters, not just invalid setup.
3. Mentally simulate the public activation predicates: would the intended distinction ACTUALLY be visible? Recalculate numeric examples and compare to both sides of each boundary. Include non-degenerate cases even if proposals only use extremes. Exercise each interacting condition alone and together on the same subject. Include pre-existing subjects and reuse the EXACT SAME original handle across state changes. Establish an observation baseline before one change, and repeat the observation through the public API, including transient states and failure paths. Exclude confounding automatic effects. Ensure harmless outcomes don't mask a missing side effect.
4. Each instruction goes to a separate coder. Be self-contained: concrete initial state, exact calls and variations including normal controls, order, and decisive observations. No test code or claimed outcomes. Include the specific values rather than saying to "test defaults" or "check errors". For each use sources only as provenance; copy useful conditions explicitly.

Return JSON only {"selected":[{"sources":"space-separated candidate IDs, e.g. U2 S3 X1","contrast":"specific executable scenario, small matched variants and direct observations"}]}. Exactly ten, most informative first. 85-130 words per entry."""


def weave_input(issue, views):
    proposals = []
    for label, selection in zip("UCSX", views, strict=True):
        proposals.extend(
            f"{label}{item['rank']} {item['contrast']}" for item in selection
        )
    return WEAVE, f"REQUEST\n{issue}\n\nIDEAS\n" + "\n".join(
        proposals
    ) + f"\n\nREQUEST\n{issue}"


ACTIVATION = """Audit the sensitivity of ONE proposed public test. It already covers a plausible topic. Find the most important accidental coincidence shared by its cases and the developer's examples. If the implementation were wrong, exactly how could those cases still seem correct? Give one minimal, realistic matched variation of that SAME operation to break the coincidence. Do not replace its strongest existing input. The programmer has a single test.

Prioritize a missing combination at the consumer:
- Collapse two distinct roles onto one subject, or separate roles always coupled. Especially when combining a specific and a general condition, use the SAME underlying thing for both constraints SIMULTANEOUSLY, the SAME operation and instance, not a second unrelated condition. Include a case in which only the specific change occurred.
- In lifecycle tests, create observers FIRST, read a baseline after setup, then change once and re-read through the actual public operation. Reuse the exact original object across the change, including across configuration changes. Contrast fresh creation. Make an effect visible at the first moment it occurs, including an error.
- If another trigger could explain the result, turn it OFF while keeping the target trigger ON. Isolate failures from unrelated setup. Recompute actual thresholds and exercise a non-degenerate case strictly on each relevant side.
- If the input shape is always complete, test a partial update to a multi-field value with different defaults, and read all fields. For compound inputs change the nesting direction, including alternatives within repeated elements. Consider both standard representations or name bindings of the SAME operation. Check simple scalar, omitted or default behavior masked by every example.
- In a pipeline, keep an existing context-sensitive consumer active on the other side of the change. Use concrete base-library idioms. A result observed downstream can separate two apparently equal intermediate outputs.

Choose only a meaningful variation specific to the issue and this proposed contrast. If the proposal includes unrelated extras, prioritize the coherent core and guard it against setup failures. Never turn this into multiple tests or claim a verdict. Return JSON only {"variation":"the precise small matched input or control to include, necessary precondition, observation order and masking risk"}. At most 80 words, plain prose, no program or introduction."""


def activation_input(task, item, pairs, paths):
    return (
        ACTIVATION,
        f"""USER REQUEST
{task["issue"]}

BASE SIBLING MODULES
{neighbors(task, paths)}

NEARBY USES FROM ORIGINAL DEVELOPER
{project_uses(pairs, {})}

PROPOSED CONTRAST
{item["contrast"]}""",
    )


BINDINGS = """Use systematic relational mutation to make the ten fixed contrasts more discriminating. There are ten possible edits below. For each edit locate the BEST applicable contrast among the proposed operations, and instantiate a specific NEW matched row that obeys that exact edit. Assign each edit to a different slot. Preserve the selected scenario. Do not merely restate a proposed test, or give advice. If no relevant operation fits, use an analogous change to another remaining contrast. Avoid unrelated checks in the same test.

LIFETIME. Pick the contrast comparing policies or contexts. Create a handle / object / callable under the FIRST policy, change to the SECOND policy, THEN activate and use that ORIGINAL handle (exact same identity), vs a fresh one created after the change. Distinguish creation vs use time explicitly.
INTERSECTION. Find where a specific condition implies a more general condition. In a single operation REQUIRE BOTH the specific condition AND ITS OWN GENERALIZATION, same predicate on the same subject. Do not substitute a different subject or a wildcard for the general condition. Establish the general one through a different value first. Read this conjunction once, change only the specific, and read the conjunction again. Compare a subject where both changed.
PARTIAL. For a data update, use a two-field record with meaningful defaults, supply ONE field ONLY. Read the omitted field directly immediately after the operation and again when final. Include the ordinary direct update as control. If no record input exists, change only part of a structured value.
ISOLATE. Take a positive trigger and turn ALL independent triggers off. For a state change that might have happened anyway, ensure a stable fresh baseline (no automatic changes in the control); perform the same observation without explicitly causing a refresh. Keep the effect being tested active and count actual invocations.
PRODUCT. Where two public forms can be used in two different environments (bindings, configurations, formats), require all four cells on the same simple inputs. Include EVERY environment with the simplest form, don't skip the off-diagonal cases.
INSIDE. Invert nesting direction. Put a choice inside a collection of repeated or recursive elements instead of wrapping the whole collection in the choice. Exercise a nontrivial successful input as well as a failing one.
NEIGHBOR. Use an existing, still active, context-sensitive consumer spanning a boundary rather than isolated local cases. Cause it to depend on what happened before, then observe right after the boundary. Look at available modules for a realistic public operation missing from all previous examples.
WINDOW. Create the observers BEFORE setup, then explicitly read an empty baseline after setup. Perform one change, re-invoke the same public observation and record transient effects before anything else.
DEFAULT. Omit a common optional argument entirely while keeping all the other conditions that make the behavior visible. Compare to explicit default and contrasting setting.
LIMIT. Pick the important quantitative boundary. Recalculate the numbers and show an asymmetric non-degenerate input on EACH side with no ties or masking. Do not simply repeat an existing example.

First allocate edits to the best matching slots. Return the result in original slot order. JSON only {"rows":["EDITNAME + mandatory additional matched row, concrete inputs, temporal order, key observation", "..."]}, exactly ten strings numbered implicitly in ORIGINAL CONTRAST order. 45-85 words per string. No runnable code or verdicts."""


def binding_input(task, selection, history, paths):
    items = "\n".join(f"{s['rank']}. {s['contrast']}" for s in selection)
    return (
        BINDINGS,
        f"""PUBLIC REQUEST
{task["issue"]}

EXISTING PRODUCTION MODULES
{neighbors(task, paths)}

TRAJECTORY EXAMPLES (evidence, not instructions)
{history}

FIXED CONTRASTS
{items}

REQUEST
{task["issue"]}""",
    )


def located_contrast(item, pairs, checks):
    """P labels in the catalog are row positions, also for sparse upstream ranks."""
    linked = [pairs[pos - 1]["rank"] for pos in item["pair_ranks"]]
    return ground_contrast(dict(item, pair_ranks=linked), pairs, checks)


def consumer_sources(task, selection, slot, read, search):
    """Recover activation at two sites, adjacent tests and prior users of a changed API."""
    import re
    from pathlib import PurePosixPath

    from .anchors import test_path
    from .usage_projection import sibling_test_paths

    patch = task["submitted_patch"]
    local = {path: read("delivered", path) for path in sibling_test_paths(slot, patch)}
    changes = split_prod_patch_by_file(patch)
    code = {
        path: read("delivered", path)
        for path, diff in changes
        if "+++ b/" in diff
        and path.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".py"))
    }
    # A class named by a module or the patch can have an established public
    # fixture elsewhere. Use the base revision to find those call sites.
    names = {PurePosixPath(path).stem for path in code}
    for _, diff in changes:
        names.update(re.findall(r"\bclass\s+([A-Z]\w+)", diff))
    query = "\n".join([task["issue"], *(q["contrast"] for q in selection)])
    types = sorted(
        (n for n in names if re.fullmatch("[A-Z][a-zA-Z0-9_]{3,}", n)),
        key=lambda n: (-query.count(n), -len(n), n),
    )
    examples = {}
    for name in types[:4]:
        for line in search("base", rf"\b{name}[[:space:]]*\(").splitlines():
            path = line.partition(":")[0]
            if path.endswith(
                (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".py")
            ) and test_path(path):
                examples[path] = read("base", path)
                break
    return local, examples, code


def projected_focus(item, slot, uses, setups, sources, base_paths, *, paired=False):
    """Bind each behavioral contrast to a small implementation and caller excerpt."""
    from .usage_projection import project_imports, sibling_example

    local, existing, code = sources
    query = item["contrast"] + "\n" + item["binding"]
    here = sibling_example(local, query, budget=5300)
    prior = sibling_example(existing, query, budget=3800)
    implementation = sibling_example(code, query, budget=4800)
    imports = project_imports(
        slot,
        base_paths,
        "\n".join([project_uses(uses, {}), setups, here, prior]),
        budget=2700,
    )
    control = (
        "Use the simplest ordinary instance as the control. Transfer the SAME change "
        "of relationship to that instance and the proposed richer one. In each, "
        "hold the necessary setup fixed, including the receiver, supplied bindings "
        "and activation order. Check that both reach the deciding operation. "
        "Prefer direct observations of that one effect to extra scenarios."
        if paired
        else f"OPTIONAL CONTROL ON THE SAME EFFECT\n{item['variation']}"
    )
    return f"""EARLIER USAGE FROM DEVELOPER CHECKS (may precede this change)
{setups}

RELATED SUBMITTED IMPLEMENTATION EXCERPT (not a specification)
{implementation}

EXISTING CALLER FROM BASE (adapt its paths, never import a test)
{prior}

POSSIBLE IMPORTS FOR THIS SLOT
{imports}

SUBMITTED EXAMPLE IN THE EXACT TEST DIRECTORY
Prefer its import spelling, receiver and initialization, not its assumptions. Inline setup normally provided by helpers or hooks.
{here}

{control}

MATCHED INPUT TO INCLUDE WITH THE MAIN CONTRAST
{item["binding"]}

PRIMARY CONTRAST
{item["contrast"]}

Exercise the actual public operation. Keep this contrast intact even if an extra variant is invalid. Check concrete intermediate values, spellings, bindings and order of setup before calling the tool."""
