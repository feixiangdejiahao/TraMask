"""Keep static call sites and historical checks attached to a concrete stimulus and read."""

from pathlib import Path

from . import anchored_transfer, linked_trace, witness
from .anchors import SUFFIXES
from .contrast_design import evidence_relevance
from .program_search import program_profile
from .static_variations import variations
from .transfer import catalog
from .usage_projection import project_uses

PROGRAM = (
    anchored_transfer.PROGRAM
    + """
The static call and read are syntax from actual earlier uses. Reuse their binding and public consumer if relevant. Transfer one argument, omission or transition, keeping the observation active. Preserve concrete counterexamples found in the history even if a later edit worked around them. When a public effect is missing include evidence that the trigger ran (actual calls, intermediate state, or returned object). Use working base imports and avoid private helpers available only in the submitted change."""
)

TRACE = """Recover combination gaps in an API's development history. Each P links two fragments by an upstream static relation. Each C names an actual check. Trace one public effect backwards from the observation to its receiver and inputs. A combination gap occurs when two behaviors would agree on all these observations yet differ if one condition were transferred. An existing check may already display a discrepancy that was dismissed or later hidden. Keep that concrete input.

For a shared operation preserve one side's observation and setup. Transfer only the smallest difference from the other side. Across operations carry the same produced value or state into the consumer. For a declaration, recover which branch or omitted setting the caller never tried. A static excerpt is a search location, not a semantic guarantee. Reuse another P or C where needed to activate the read. Preserve old and new checks, mutations of the same object, immediate effects, and ordinary inputs before elaborate variants.

Return JSON only {"uses":[{"pair":1,"check":1,"use":"working call and setup to preserve | smallest distinguishing input or ordering and control | exact observation and timing"}]}. Cite P and C as integers, 0 if absent. Cover each P and important missing or weakened checks, 16-20 concise independent candidates. Do not predict results."""

DECISION = """Read the submitted change in light of the public request and the static uses. Find specific ordinary inputs on which two plausible interpretations diverge, including small side clauses. Follow each selected value only to its first relevant branch and public effect. Ask which prerequisites make this check observable and what original example accidentally hides it. Preserve omitted arguments and first use of a fresh instance. Give distinct useful cases even if the implementation appears sound. Stop after finding the separating inputs. No review report, tests or verdicts.
Return JSON only {"gates":["decision or masking condition | exact simple distinguishing call, prerequisite and near control | first read, identity and timing"]}. 10 to 14 short entries, about 45 words each."""


def _calls(part, occurrences, sites, shared, question):
    # These offsets are relative to the joined evidence fragment.
    raw = part["text"].encode()

    def extract(span):
        return " ".join(raw[slice(*span)].decode().split())

    choices = {}
    for call in occurrences:
        api = call["api"]
        if (api, tuple(call["range"])) not in sites:
            continue
        expr = extract(call["range"])
        if not expr or len(expr) > 240:
            continue
        for read in call["observations"]:
            if read["kind"] not in ("field", "observer_call", "assert", "consumer"):
                continue
            observation = extract(read["range"])
            if observation and observation != expr and len(observation) <= 180:
                line = f"{expr} -> {observation}"
                choices[line] = (api in shared, read["kind"] != "consumer")
    if not choices:
        return ""
    score = evidence_relevance(question, list(choices))
    return max(choices, key=lambda t: (score(t), choices[t], -len(t)))


def project(records, issue):
    records = list(records)
    data = anchored_transfer.project(records)
    cache = {}
    routes = {}
    for rank, doc, pick, support, matches in records:
        if "input_scope" in doc:
            continue
        sites = {
            side: {
                (row["api"], tuple(span))
                for s in support
                for profile in s["source_profiles"]
                if profile["program"] == pick[side]
                for row in profile["rows"]
                for span in row["operation_ranges"]
            }
            for side in "AB"
        }
        shared = {a for a, _ in sites["A"]} & {a for a, _ in sites["B"]}
        context = variations(doc["code_connections"], support, matches)
        links = data["locations"].get(rank, [])
        lines = list(dict.fromkeys(links + context))[:3]
        query = issue + " " + " ".join(lines)
        for side in "AB":
            part = doc[side]
            if (
                not sites[side]
                or Path(part["path"]).suffix not in SUFFIXES
                or "declaration" in part["kind"]
            ):
                continue
            key = pick[side]
            if key not in cache:
                cache[key] = program_profile(part)["occurrences"]
            text = _calls(part, cache[key], sites[side], shared, query)
            if text:
                lines.append(side + " call -> possible read: " + text)
        if lines:
            routes[rank] = " | ".join(lines)
    return {**data, "routes": routes}


def viewpoints(task, evidence, paths):
    views = witness.viewpoints(task, evidence, paths)
    routes = "\n".join(f"P{i}: {s}" for i, s in evidence["routes"].items())
    changes = "\n".join(f"P{i}: {s}" for i, s in evidence["changes"].items())
    history = "\n\n".join(
        f"C{i} {s}" for i, s in enumerate(evidence["check_blocks"], 1)
    )
    index = (
        "\n\nUPSTREAM OPERATION AND OBSERVATION SITES\n"
        + routes
        + "\n\nFIXED CHANGES\n"
        + changes
    )
    request = "REQUEST\n" + task["issue"]
    views["trace"] = (
        TRACE,
        request
        + "\n\nHISTORICAL CHECKS\n"
        + history
        + "\n\nPAIRED USES\n"
        + project_uses(evidence["pairs"], {})
        + index
        + "\n\n"
        + request,
    )
    views["decisions"] = (DECISION, views["decisions"][1] + index)
    return views


def candidates(answers, evidence):
    fixed = [
        {"pair": rank, "check": 0, "step": 0, "use": "FIXED CHANGE: " + change}
        for rank, change in evidence["changes"].items()
    ]
    rows = []
    if "trace" in answers:
        rows = linked_trace.suggestions(answers["trace"], evidence)
    if "factors" in answers:
        rows.extend(
            {"pair": 0, "check": 0, "step": 0, "use": "Caller: " + item["contrast"]}
            for item in answers["factors"]["selected"]
        )
    if "decisions" in answers:
        rows.extend(
            {"pair": 0, "check": 0, "step": 0, "use": "Implementation: " + g}
            for g in answers["decisions"]["gates"]
        )
    seen = set()
    for row in fixed + rows:
        p = row["pair"]
        if p in evidence["routes"] and p not in seen:
            row["route"] = evidence["routes"][p]
            seen.add(p)
    return fixed + rows


def choose_input(task, table):
    request = "PUBLIC REQUEST\n" + task["issue"]
    instruction = (
        anchored_transfer.CHOOSE
        + """
Use the attached upstream routes to keep each interaction executable. The arrows indicate possible reads only. Bind each promising caller or implementation scenario to its nearest working trace by citing that R too. Keep material from complementary pairs together where needed. Cover a missing branch even if it has no exact trace. Carry the exact minimal inputs from R into rows; make BOTH the ordinary and exceptional outcomes observable. Never modify the tested API."""
    )
    return instruction, "\n\n".join((request, catalog(table, []), request))


def experiments(reply, evidence, table):
    results = anchored_transfer.experiments(reply, evidence, table)
    for item in results:
        if "invalid" in item:
            continue
        ranks = item["pair_ranks"]
        lines = [
            f"P{i} {evidence['routes'][i]}" for i in ranks if i in evidence["routes"]
        ]
        if lines:
            item["read"] += (
                "\nUpstream supporting locations (verify relevance):\n"
                + "\n".join(lines)
            )
    return results


LIVE_PROGRAM = (
    """You are writing the FINAL experiment. You have exactly ONE execution. Only the program you submit in the current tool call will run. There is no later turn to see output, explore, debug, or replace it. Reading is complete. Submit the actual matched experiment now via run_probe_test. No preliminary tool calls, source inspection, module listing, discovery or placeholders.

Use the upstream example and historical check to find a working public operation. FIRST execute the exact simplest distinguishing input from MATCHED INPUTS and its ordinary control. Preserve any FIXED CHANGE. Then vary the same setup for the remaining rows. Do not replace a specified input with a related test. Keep each exceptional case isolated. Keep deliberate omissions, ordinary primitive values, and the exact boundary condition. Verify the trigger actually ran.

Carry the same subject through a transition. Install observers before triggering it. Take a plain snapshot of the first result, apply one change, and RUN THE OBSERVATION AGAIN on the live subject immediately. Reading an old snapshot twice cannot show a change. Preserve the old handle when its identity matters. Record concrete values or exceptions, never a verdict. When expectations or plans conflict, expose both inputs to the real API.

Write a short, direct zero-assertion experiment in the destination file, using real imports and setup. Never imitate or modify the API. No test declarations or unbounded waits. Top-level imports in imports, unindented statements in body, ending with return of a plain JSON object. JS/TS body is async. Call run_probe_test once with the complete solution."""
    + anchored_transfer.ROW_FORMAT
)


def live_input(task, table):
    instruction, body = choose_input(task, table)
    return (
        instruction
        + """
Keep each slot executable in one short program. Put the smallest distinguishing input FIRST. Ask for one public effect only. Preserve an unmodified historical control and a contrast that reaches the same read. Do not pack unrelated consumers into the same slot. Prefer an ordinary discriminating example over diagnostics, option enumeration or stress tests. Reinvoke the observation on the same live object after each change. Keep separate slots for independent effects, even when they use the same API.""",
        body,
    )
