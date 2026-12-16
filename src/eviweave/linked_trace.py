"""Project tentative static links beside the uses, then ask for joint contrasts."""

import json
import re
from itertools import zip_longest

from .agentic_construct import split_prod_patch_by_file
from .contrast_design import neighbors
from .experiment_input import ROW_FORMAT
from .transfer import catalog, selection
from .usage_projection import project_uses
from .validation_use import context_differences

QUESTIONS = """Find missing interactions in the verification history of a public change. Start from an ordinary caller's obligations in the request. Reuse a working call with its actual setup. When supplied, P links are fallible static search hints. Verify each against the snippets. Shared names may only be setup helpers. For the same operation compare what varies on one receiver. Across operations, follow a specific produced value or state into a consuming argument or read. Ignore irrelevant links.

For each promising public effect, use the most relevant question below. Do not enumerate a grid.
* Activation: what moved together? Change one input independently, holding prerequisites fixed and disabling competing explanations.
* Binding: were two roles exercised separately? Make them meet on the same subject and operation, or separate roles that always coincided.
* Time: which fact held before creation, use or completion? Preserve object identity, move one event, and read at the point the effect becomes observable.
* Observation: did an edit remove a check or change what was observed? Carry a meaningful public read across a different path, including side effects on exit.

Check only the relevant decision in the production change. Which two plausible behaviors fit the example but diverge on your exact input? Keep the distinguishing input, its control and the read together. Include ordinary requirements missed by the traces, using zero for an absent source. Prioritize distinct effects over filling ranks. Avoid generic risks and verdicts."""

DISCOVER = (
    QUESTIONS
    + """

Return JSON only {"uses":[{"pair":1,"step":0,"use":"working call + required interaction | concrete change and control reaching the implementation decision | public observation and timing"}]}. Use integer P ranks and step IDs. Give 10 to 14 concise suggestions, about 55 words each. No programs."""
)


def static_hints(connections, supports, matches):
    """Keep the roles of the endpoints. An operation match alone is not a flow."""
    facts = []
    for edge in connections:
        kind = edge["relation"]
        if kind == "same_operation_name_in_static_profiles":
            facts.extend(f"shared name {c['name']}" for c in edge["calls"])
        elif kind == "local_input_or_receiver_binding":
            facts.extend(
                f"local {u['provider']} -> {u['target']}.{u['slot']}"
                for u in edge["uses"]
            )
        elif kind == "imported_call_to_source_declaration":
            facts.append(f"definition {edge['api']} at {edge['target']}.{edge['slot']}")
        elif kind == "receiver_calls_to_source_declarations":
            calls = ", ".join(c["name"] for c in edge["calls"])
            facts.append(f"{edge['instance']}:{edge['class']} calls {calls}")
        elif kind == "same_receiver_operation_different_exits":
            reads = ", ".join(edge["reads_missing_after_exceptional_exit"])
            facts.append(f"{edge['target'][-1]} reads on normal exit only: {reads}")
    specific = []
    for match in matches:
        rel = match["relation"]
        if match["origin"] == "same_operation_and_source_connections":
            continue
        # Name the source of the match and show compact facts without file handles.
        details = {
            k: rel[k]
            for k in (
                "kind",
                "operation",
                "method",
                "policy",
                "sibling",
                "observer",
                "input",
                "source_read",
                "donor_read",
                "field",
                "evidence",
            )
            if k in rel
        }
        if details:
            specific.append(
                match["origin"] + " " + json.dumps(details, ensure_ascii=False)
            )
    contexts = []
    contrasts = context_differences(supports)
    for match in matches:
        contrasts.extend(match["relation"].get("context_differences", ()))
    for change in contrasts:
        op = change["operation"]
        if change["ports"]:
            op += f" at {change['target']}({','.join(change['ports'])})"
        contexts.append(f"{op} varies in {','.join(change['varies'])}")
    # Use the previous six-link budget. Reserve space for both match and contrast.
    mixed = zip_longest(dict.fromkeys(facts), dict.fromkeys(contexts))
    return (specific + [item for pair in mixed for item in pair if item])[:6]


def discovery_input(request_and_modules, checks_and_pairs, change, hints):
    pieces = [request_and_modules, checks_and_pairs]
    if hints:
        pieces.append(
            "TENTATIVE STATIC LINKS\n"
            + "\n".join(
                f"P{rank} | " + " / ".join(items)
                for rank, items in hints.items()
                if items
            )
        )
    pieces.append(change)
    return DISCOVER, "\n\n".join(pieces)


# The same four questions guide discovery in the pilot and the integrated run.
TRACE = (
    QUESTIONS
    + """

Treat each proposed gap as a difference between two possible implementations that fit the observed calls. Preserve the exact path that distinguishes them. Transfer a check to a different exit by keeping the same setup and reaching the same operation before varying how it exits. Separate independent causes from downstream consequences. If the change triggers another event, follow its effect to completion on the same object. Do not suppress it as interference.

Read the request independently for ordinary callers omitted by all pairs. Consider what happens when a caller supplies only the minimum necessary input, or reuses an existing consumer that depends on prior state. Verify the relevant guard or skipped branch for each contrast. Look for a real use that reached it. Include changes to checks after failures. Avoid restating the same idea for each P number.

Return JSON only {"uses":[{"pair":1,"check":3,"use":"working call and common prerequisites | one independent change and concrete control reaching the relevant decision | public read and when it distinguishes the two behaviors"}]}. Use integer P rank and integer C block number, never the step number. Zero means no such evidence. Give 14-18 distinct concise candidates, about 60 words each, no test programs."""
)

CHOOSE = """Choose ten experiments to test a public request. Each R row proposes an interaction and a way to observe it. Candidate opinions are untrusted. Prefer different plausible implementation mistakes with reachable, discriminating inputs. Cover independent requirements, including ordinary uses missed by the developer. Preserve a rare, decisive input over several variants of the same effect.

For each selected R row carry through the actual public operation, necessary setup, one concrete change and the observation it affects. Keep its simplest distinguishing row intact. Give a control changing only the proposed cause. If omitting a parameter matters, leave it absent. Use data that really reach the decision, considering the other conditions that might decide the outcome alone. Unify roles at ONE consumer when separate checks cannot reveal whether they interact. A change of subject, lifecycle or binding can destroy the contrast.

For transitions specify what already holds, then the event, then when to read the same object. Check both direct and settled effects where they differ. Keep intermediate events caused by the input. A claim that the baseline has reset state needs a real reason. Do not assume all earlier events are cleared by one read. When combining R rows keep the strongest ordinary control and its original trigger. Each question goes to a separate programmer.

Return JSON only {"selected":[{"basis":[3],"operation":"one concrete call with its live prerequisites","rows":["exact distinguishing input and order","minimal matched control with the same setup"],"read":"observation and timing, how to avoid masking"}]}. Exactly ten by priority, about 80 words each. Use integer R numbers in basis, primary source first. No predictions or verdicts."""

PROGRAM = (
    """Submit one small zero-assertion public experiment via run_probe_test. All reading is done. Use the real entry point, imports and setup from the working examples. Check the exact call signature against the code. Historical opinions and the proposed plan are fallible. The request defines the problem. Record observed behavior, never a verdict.

Implement the decisive contrast in SOURCE USES and MATCHED INPUTS. Keep the simplest distinguishing row, including deliberate omissions and prerequisites. Make at least one control differ only in the proposed cause. Do not replace that input with a more complex one. Preserve the same object through a transition. Use fresh independent setups between rows. Keep the operation and its observable effect in the same experiment, including after exceptions. Observe immediate effects before they are overwritten and await downstream completion when relevant. Use bounded waits with unconditional cleanup, including when an expected event never occurs. Record each setup, operation or observation error separately.

Write a short direct program, about 35 lines. Use plain JSON with a rows array. Never import a test, assert, imitate the implementation or emit the answer you expect. Use public APIs available in base or named in the request. Adjust relative imports to the given file. Top-level imports in imports, unindented function statements in body, ending with return of an object. JS/TS body is async. No test declarations, unbounded waits or placeholder submissions. Submit once."""
    + ROW_FORMAT
)


def path_hints(connections, supports, matches):
    """Preserve the shared setup and transition that give a read its meaning."""
    cues = []
    for edge in connections:
        if edge["relation"] == "same_receiver_operation_different_exits":
            cases = edge["existing_uses"]
            opening = json.dumps(edge["same_constructor_settings"], ensure_ascii=False)
            error = cases["exceptional"]["historic_guard"]
            reads = ", ".join(edge["reads_missing_after_exceptional_exit"])
            cues.append(
                f"Keep common setup {opening}. Apply {cases['normal']['activation']} "
                f"to {edge['target'][-1]}. Transfer {reads} from the normal setup "
                f"to the exceptional path ({error}) after entering the operation."
            )
    for match in matches:
        rel = match["relation"]
        if "left" in rel and "right" in rel:
            cues.append(
                "observed uses "
                + json.dumps([rel["left"], rel["right"]], ensure_ascii=False)
            )
    return (cues + static_hints(connections, supports, matches))[:6]


def history_blocks(checks):
    """A C number names a single historical program or edit, even in a batch run."""
    return re.split(r"\n\n(?=\[step \d+,)", checks) if checks else []


def trace_input(task, evidence, paths):
    history = "\n\n".join(
        f"C{n} {block}" for n, block in enumerate(evidence["check_blocks"], 1)
    )
    change = "\n".join(
        diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
    )
    _, message = discovery_input(
        f"PUBLIC REQUEST\n{task['issue']}\n\nBASE SIBLING MODULES\n{neighbors(task, paths)}",
        f"CHECKS FROM THE AUTHOR\n{history}\n\nPAIRED USES\n{project_uses(evidence['pairs'], {})}",
        f"SUBMITTED PRODUCTION CHANGE\n{change}",
        evidence["hints"],
    )
    return TRACE, message


def suggestions(reply, evidence):
    """Resolve model citations at the input boundary. Unbound ideas remain hypotheses."""
    ranks = {p["rank"] for p in evidence["pairs"]}
    steps = [
        int(text.partition(",")[0].removeprefix("[step "))
        for text in evidence["check_blocks"]
    ]
    rows = []
    for use in reply["uses"]:
        pair, check = use.get("pair"), use.get("check")
        pair = pair if type(pair) is int and pair in ranks else 0
        check = check if type(check) is int and 1 <= check <= len(steps) else 0
        rows.append(
            {
                "pair": pair,
                "check": check,
                "step": steps[check - 1] if check else 0,
                "use": use["use"],
            }
        )
    return rows


def choose_input(task, table):
    return CHOOSE, "PUBLIC REQUEST\n" + task["issue"] + "\n\n" + catalog(table, [])


DIRECT = (
    QUESTIONS
    + """

Choose ten experiments directly in priority order, one per distinct effect. Start with the simplest caller that the request allows, preserving omitted arguments. For state changes include the consequence of the event at its actual completion. Stop at a distinguishing example. No implementation review, exhaustive search or programs.

Return JSON only {"uses":[{"pair":1,"check":3,"use":"what the example leaves coupled or unchecked","operation":"working call and common setup","rows":["exact distinguishing input or sequence","matched control"],"read":"public effect and when to read it"}]}. About 60 words each. Cite P rank and C block as integers, zero if absent. Never cite the step number."""
)


def direct_experiments(reply, evidence):
    """Each proposal owns its inputs and read. No second pass rewrites them."""
    rows = reply["uses"][:10]
    basis = suggestions({"uses": rows}, evidence)
    selected = [dict(row, basis=[i]) for i, row in enumerate(rows, 1)]
    return selection({"selected": selected}, evidence, basis, by_pair=True)
