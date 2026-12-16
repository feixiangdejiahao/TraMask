"""Complete one missing contrast at a real observation, then preserve it in the test."""

from .agentic_construct import module_guidance, split_prod_patch_by_file
from .context_material import render_operations
from .experiment_input import PROGRAM as TABLE_PROGRAM
from .experiment_input import ROW_FORMAT
from .grounded_uses import uses
from .observed_transfer import LIVE_PROGRAM

REUSE_DESIGN = """Design small tests of the public request using the developer's validation trajectory. A combination gap is a distinction the examples leave unresolved. An input x was checked with read r, another input y with read s. What would r observe on y? Keep the working setup for r and make the smallest transfer that could expose a different behavior. Include an original example as a control. Even a previously executed input needs the missing read. Printed output, assertions and implementations are not specifications.

Use the ranked P pairs. Links are possible input differences and consumers. Check the actual operands, receiver and timing in the fragments. An endpoint may supply a declaration, caller, value or read. Borrow just a missing fact across pairs. Reuse disputed inputs in check edits C, especially if an observation was dropped. Keep the plain case and its precise operands before generalizing. Conditions always seen together can vary independently. Conditions tested separately can take effect together on one subject in the same operation. Preserve omissions. For transitions retain the original object through the event and observe the first affected use.

Cover distinct effects throughout the request, including minor clauses, defaults and existing callers. Each comparison goes to a separate programmer. Give a concrete control and separating input at the same public read. Would a simpler implementation ignoring the difference pass both? Break that coincidence. Commit the comparison immediately and move on. Do not enumerate implementation bugs or rank portfolios.

Return JSON only. About 60 words per comparison. No code, predictions or rationale. List only relevant source labels in the four arrays. An empty array has zero elements. Allowed elements are exact P sides (P1.A, P1.B etc.) and check IDs (C1 etc.). Only cited bodies are forwarded.
{"selected":[{"read":"what to read on both, on which object and when","keep":"public operation and activation conditions","control":"concrete original use","variant":"minimal change of value, relationship or order","sources":{"read":["P1.A"],"keep":["P1.A"],"control":[],"variant":["P1.B"]}}]}"""

REUSE_PROGRAM = (
    """Call run_probe_test now with one compact program, no assertions. Use public APIs available in base or named by the request. Use examples for setup. Do not import tests, depend on test data or modify the implementation.

Execute the given comparison at one public read. Keep an exact original input from the cited use at that read as well, if different and relevant. Check that the variants really distinguish the behavior. Preserve the simplest ordinary case, literal operands, omitted values and independent bindings. If two conditions interact, make them effective jointly on the same subject. For a change over time retain the original object across it, using a separate control if a baseline read would consume first use. Capture the first affected result and relevant side effects before other actions or cleanup.

Use a short helper for matched rows. Give unique labels. Keep raw values and useful trigger evidence. On success use phase observed. Catch errors per input at the actual failing phase. No verdicts. Put top-level imports in imports and unindented statements in body. JS/TS bodies are async. End with return of a plain JSON object. No test declarations or unbounded waits."""
    + ROW_FORMAT
)

_BINARY = {"grounded_minimal", "grounded_transfer", "grounded_reuse"}

MINIMAL_DESIGN = """Design public API experiments for an implementation under development. A combination gap is a distinction that prior checks left undecided. A partial implementation and a correct one may agree on all the old examples. Find the smallest input, relationship, or ordering where they could disagree at a real observation. Do not assume the patch is wrong.

Start at working calls and reads in the ranked pairs P. If one example tries x with read r and another y with read s, try y with r on the first setup. Transfer just the condition that matters. Keep the same receiver, enabling circumstances and timing. Preserve the actual operands of the clearest contrasts. The two sides of one P are sufficient. Consult another use only for a specific missing fact. An arrow shows a possible data flow, not an instruction to copy the whole example. Earlier edits can reveal an original counterexample. Never treat the author's assertion as truth.

Trace the value to its first decision in the submitted code. Look for ordinary inputs where this implementation might diverge from the request while passing the examples. Challenge each proposed test: if the implementation ignored the relevant distinction, could it still produce the SAME observation on these exact inputs? Make the contrast decisive. Disable competing causes, preserve implicit defaults and first use, include the simplest ordinary case before a richer one. For two conditions that always coincide separate them, for conditions tried separately exercise them on the SAME subject. If state changes, establish a baseline before triggering, retain the original handle and read again immediately, even on exceptional exit.

Give one compact experiment for each distinct public effect. Cover independent obligations, including minor clauses and existing callers even when no example matches exactly. Reuse a P when its other observation is distinct. One question per slot, no duplicates. Each goes directly to a different programmer. Give literal operands, no predicted answers or code.
Return JSON only {"selected":[{"pairs":[1],"checks":[],"keep":"public call, setup and necessary conditions","control":"precise baseline","variant":"minimal distinguishing input or sequence, what changed","read":"trigger proof and exact public observation on both, which object and when"}]}. Use integer P and C numbers for materials actually needed, empty lists when absent. About 90 words per experiment."""

MINIMAL_PROGRAM = (
    LIVE_PROGRAM
    + """
Execute the exact contrast first. A use can be misleading: make sure a change is effective, no earlier rejection hides it, and any choice left implicit remains absent. Where a complex input could mask the effect also run its smallest conventional form. Keep the same public read on both. Include the original raw result, relevant fields and actual side effects when small. Capture before cleanup. A successful row has phase "observed" and a value, a failed row has the actual failing phase and error. Each input label is unique."""
)


REQUIREMENTS = """Your job is to design minimal distinguishing examples a library user would expect to work. A combination gap means two different implementations could agree on all the old observations. Expose the distinction at a real public read. The submitted code is one hypothesis, and an earlier assertion can be wrong.

Read the public request clause by clause. Take the next untested promise, including small notes, defaults, compatibility and interactions. Find the common working call and its consumer in the ranked pairs P. Static links point to possible transfers. One pair can suffice. Transfer the other side's input or read. Use another P or earlier edit C only for a missing fact. When the request describes an existing user whose example is absent, supply the simplest ordinary call. Check the first relevant decision in the change for preconditions. A claim that already looks implemented still needs an experiment.

At the SAME observation, break the coincidence that would let a partially correct implementation pass. If the source explicitly supplies every value, vary just one while another is left implicit. Ensure at least two distinguishable parts when testing independence. If two constraints were tested separately, require both in ONE call, sharing the underlying subject, especially the general and specialized form of the same condition. Make just one true. If configuration changes, create an object BEFORE the change and exercise that very object after it, beside a fresh object. Disable competing triggers and observe ordinary behavior before any explicit intervention. Use nontrivial concrete operands. Calculate that a boundary is really crossed. These are ways of finding the separating input, not extra topics.

Commit one short comparison per distinct effect as you encounter it. Do not trade off proposals or list alternatives. A programmer will get just this one item. State literal inputs, exact setup, activation proof and first public read. No code, verdicts or predicted results. Return JSON only {"selected":[{"pairs":[1],"checks":[],"keep":"actual working setup and call","control":"ordinary input","variant":"exact separating input or order","read":"same public observation and timing, hidden coincidence"}]}. Give each key once. Use only integers for P and C numbers actually needed, [] if absent. About 75 words each."""


TRANSFER_PROGRAM = (
    LIVE_PROGRAM
    + """
Use the native tool. One public effect. For FIXED CHANGE stop with the given comparison. Otherwise the two suggested inputs are a starting pair. Check the OTHER USES at this same operation (~> possible consumer). Which distinct use would still fail if both your rows happened to work? Execute the missing comparison too, at the SAME observation. Prefer the shortest public call that returns the actual objects. Read content as well as status.

Use just the relevant contrast. When two constraints interact, try a single call with both the broad and the narrower form of one condition, using one underlying value. Remove an unnecessary condition, for instance run a plain valid scalar example without any richer input. Where a composite value is completely specified, also supply one part of a two-part value, leave the other at its ordinary default and read both. For a boundary include a non-degenerate input clearly beyond it and calculate its effect. Keep each real binding independent, even if another works. Never adapt them to agree. For a transition keep the original object across the change even when also creating a new one. Read immediately and let normal effects finish before final observation. Preserve raw outputs and errors for each input."""
)

DESIGN = """Plan public experiments for an implementation under development. A combination gap is a distinction left unresolved by existing checks. Two plausible implementations agree on the old inputs and may diverge when one condition transfers to another use. Keep the same observation active and identify which coincidence in the old examples could hide the difference.

Start with ranked evidence pairs P. Each link points to a possible transfer or observation. Keep the host's working call, receiver and read. Borrow the smallest relevant condition from the donor. Verify against the actual uses. One pair is enough. Consult a second pair or historical check C only to supply a missing fact. Some historical files were only read. Do not assume the author's assertions or the implementation are correct. If one caller accepts a result that another would reject, keep the first input and apply the second caller's read. Keep this even if the first input was already tested.

For each distinct public effect create one small table. Carry the original input and the distinguishing example together. Each row should reach the SAME public observation with the fewest moving parts. Explain exactly which simpler check could miss the distinction. Look at the first relevant branch in the submitted change for necessary preconditions. A plausible implementation decision still deserves a test. Stop when a concrete table is ready, then move on to the next effect. Include minor clauses and ordinary existing callers, even without a matching example. Reuse a P for different effects.

Keep enough independent values to break accidental agreement. If two conditions always coincide make just one true. If checks measure them separately require them together in one operation on the same subject, even for a general condition and its specialization. Preserve the plain input alongside a richer one. Use partial values as well as complete ones, observe omitted parts too. For transitions, establish observations before setup and retain the original handle across a change as well as creating a fresh one. Check both orders if that changes what is visible. Compute concrete values on both sides of the relevant boundary and keep other triggers inactive. Use only applicable contrasts. Don't iterate over possible portfolios."""

PROGRAM = (
    TABLE_PROGRAM
    + """
Use the native run_probe_test tool call, not text or XML. ONE execution. Include the exact matched inputs and the simplest independent control at the same observation. An input table is a minimum, not a restriction on necessary controls. Respect specific instructions to stop after the given comparison. Keep the same observation across all rows. If the public call can be bound in different ways, execute both independently. Do not adapt or wrap the bindings to make them agree. Confirm the change is actually enabled and capture the first effect and the completed outcome before teardown. When several settings can affect the same result, change one while another remains active and read the actual outcome. Keep the measurement sensitive to the interaction. Use the OTHER USES to check the actual operands and the shortest public path to the result. Do not substitute labels for values. Verify that the example reaches the intended side of each limit, with elements on BOTH sides. Exercise the ordinary non-degenerate input where applying the transformation ONCE would still leave a value outside. If testing an object with properties, include two plain fields with distinct defaults and supply just one. When two constraints share an underlying subject, use their conjunction in one call, with one already true before the other takes effect. Read the actual members and fields before further updates. Never edit the API or its internal data."""
)

FORMAT = """
Each item goes directly to its own programmer. Return JSON only {"selected":[{"pairs":[1],"checks":[2],"keep":"precise public operation and live setup","rows":["literal baseline input","distinctive variant of the same interaction"],"read":"what to read on each and when, which simpler check would mask the difference and why"}]}. Include all five keys for every experiment. Give two to four matched input descriptions as strings, never objects. Cite only the bare integer P and C numbers actually needed, never strings, [] if absent. About 100 words per experiment. No verdicts, predictions or runnable programs."""


def edits(blocks):
    """Only changes to a previously exercised check, with both sides visible."""
    result = []
    for block in blocks:
        header, _, body = block.partition("\n")
        if ", edit " in header and ", runner" in header and "\n-" in body:
            result.append(block)
    return result


def _links(evidence, ranks):
    return "\n".join(
        f"P{n} {evidence['relations'][str(n)]}"
        for n in ranks
        if str(n) in evidence["relations"] and str(n) not in evidence["changes"]
    )


def trajectory_material(task, evidence):
    request = "PUBLIC REQUEST\n" + task["issue"]
    binary = evidence["cross"] in _BINARY or evidence["cross"] == "grounded_suite"
    parts = [request]
    # Keep planning local to the paired uses. The writer still sees the
    # implementation excerpt retrieved for its concrete comparison.
    if evidence["cross"] not in {"grounded_challenge", "grounded_reuse"}:
        change = "\n".join(
            diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
        )
        parts.append("SUBMITTED IMPLEMENTATION\n" + change)
    if evidence["check_blocks"]:
        parts.append(
            (
                "PRIOR CHECK EDITS (optional, batch status does not prove this call)\n"
                if binary
                else "PRIOR USES AND EDITS (optional, read-only evidence is not a run)\n"
            )
            + "\n\n".join(
                f"C{i} {b}" for i, b in enumerate(evidence["check_blocks"], 1)
            )
        )
    if evidence["cross"] == "grounded_suite":
        parts.append(
            "RANKED PAIRS WITH CANDIDATE LINKS (verify each in the code)\n"
            + uses(evidence["pairs"], evidence["relations"], inline_links=True)
        )
    else:
        parts.append("RANKED USES\n" + uses(evidence["pairs"], evidence["relations"]))
        extra = evidence.get("complements", [])
        regular = [p["rank"] for p in evidence["pairs"] if p["rank"] not in extra]
        parts.append(
            "STATIC LOCATIONS (candidate reads only)\n" + _links(evidence, regular)
        )
        if extra:
            parts.append(
                "COMPLEMENTARY USES (verify applicability)\n" + _links(evidence, extra)
            )
    if evidence["cross"] in {"grounded_reuse", "grounded_suite"}:
        guidance = module_guidance(task["patch_added_files"], task["issue"])
        if guidance:
            parts.append(guidance)
    if evidence["changes"]:
        parts.append(
            (
                "AVAILABLE CHANGES\n"
                if evidence["cross"] == "grounded_suite"
                else "ALREADY ALLOCATED, DO NOT REPEAT\n"
            )
            + "\n".join(f"P{n} {change}" for n, change in evidence["changes"].items())
        )
    parts.append(request)
    return "\n\n".join(parts)


def design_input(task, evidence):
    binary = evidence["cross"] in _BINARY
    count = 10 - len(evidence["changes"])
    if binary:
        instruction = {
            "grounded_minimal": MINIMAL_DESIGN,
            "grounded_transfer": REQUIREMENTS,
            "grounded_reuse": REUSE_DESIGN,
        }[evidence["cross"]]
        instruction += f" Return exactly {count} new experiments in priority order."
    else:
        focus = PUBLIC if evidence["cross"] == "grounded_challenge" else DESIGN
        instruction = focus + FORMAT + f" Return exactly {count} new experiments."
    return instruction, trajectory_material(task, evidence)


def _item(rank, pairs, checks, setup, change, read):
    return {
        "rank": rank,
        "pair_ranks": pairs,
        "checks": checks,
        "steps": [],
        "basis": [{"pair": p, "check": 0, "step": 0, "use": f"P{p}"} for p in pairs]
        + [{"pair": 0, "check": c, "step": 0, "use": f"C{c}"} for c in checks],
        "contrast": setup,
        "change": change,
        "read": read,
    }


def fixed_experiments(evidence):
    """Preallocated edits do not depend on successful open-ended planning."""
    minimal = evidence["cross"] in _BINARY
    return [
        _item(
            i,
            [int(n)],
            [],
            f"Reuse the original public setup from P{n}."
            if minimal
            else f"Reuse the original public setup from P{n}. Execute only the fixed comparison.",
            "FIXED CHANGE: " + change,
            "Keep the source read and the first visible effect for both inputs."
            if minimal
            else "Keep the source read on both inputs. The control is already included. Stop after the given comparison, no other transitions or mutations.",
        )
        for i, (n, change) in enumerate(evidence["changes"].items(), 1)
    ]


def _bind_uses(row, fields, ranks, checks):
    """Keep the role next to its text, and resolve only citations in this experiment."""
    sources = row.get("sources")
    if not isinstance(sources, dict) or sources.keys() != set(fields):
        return None
    refs = {f"P{n}.{side}": (n, 0) for n in ranks for side in "AB"}
    refs.update({f"C{i}": (0, i) for i in range(1, len(checks) + 1)})
    roles = {}
    for field in fields:
        tags = sources[field]
        if not isinstance(tags, list):
            return None
        for tag in tags:
            if not isinstance(tag, str) or tag not in refs:
                return None
            roles.setdefault(tag, set()).add(field)
    pairs, edits, sides, basis = [], [], [], []
    for tag, parts in roles.items():
        pair, edit = refs[tag]
        if pair:
            pairs.append(pair)
            sides.append(tag)
        else:
            edits.append(edit)
        basis.append(
            {
                "pair": pair,
                "check": edit,
                "step": 0,
                "use": f"{tag} for {', '.join(sorted(parts))}",
            }
        )
    return dict(row, pairs=pairs, checks=edits, sides=sides, basis=basis)


def experiments(reply, evidence):
    """A fixed edit consumes exactly one slot, independent of plan order."""
    items = fixed_experiments(evidence)
    binary = evidence["cross"] in _BINARY
    fields = ("keep", "control", "variant", "read") if binary else ("keep", "read")
    ranks = {p["rank"] for p in evidence["pairs"]}
    for row in reply["selected"][: 10 - len(items)]:
        rank = len(items) + 1
        invalid = {"rank": rank, "invalid": "invalid contrast or unbound citation"}
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k].strip() for k in fields
        ):
            items.append(invalid)
            continue
        if evidence["cross"] == "grounded_reuse":
            row = _bind_uses(row, fields, ranks, evidence["check_blocks"])
            if row is None:
                items.append(invalid)
                continue
        elif not (
            (
                binary
                or (
                    isinstance(row.get("rows"), list)
                    and 2 <= len(row["rows"]) <= 4
                    and all(isinstance(x, str) and x.strip() for x in row["rows"])
                )
            )
            and isinstance(row.get("pairs"), list)
            and all(type(p) is int and p in ranks for p in row["pairs"])
            and isinstance(row.get("checks"), list)
            and all(
                type(c) is int and 1 <= c <= len(evidence["check_blocks"])
                for c in row["checks"]
            )
        ):
            items.append(invalid)
            continue
        inputs = (
            "Control " + row["control"] + "\nVariant " + row["variant"]
            if binary
            else "\n".join(row["rows"])
        )
        items.append(
            _item(
                rank,
                list(dict.fromkeys(row["pairs"])),
                list(dict.fromkeys(row["checks"])),
                row["keep"],
                inputs,
                row["read"],
            )
        )
        if evidence["cross"] == "grounded_reuse":
            items[-1].update(sides=row["sides"], basis=row["basis"])
    return items


def writer_context(item, evidence):
    pairs = [p for p in evidence["pairs"] if p["rank"] in item["pair_ranks"]]
    if "sides" in item:
        examples = uses(evidence["pairs"], evidence["relations"], cited=item["sides"])
    else:
        examples = uses(pairs, evidence["relations"])
    links = _links(evidence, item["pair_ranks"])
    if links:
        examples += "\nPossible flows only\n" + links
    history = "\n\n".join(
        f"C{c} {evidence['check_blocks'][c - 1]}" for c in item["checks"]
    )
    if "operations" in evidence and item["rank"] > len(evidence["changes"]):
        question = "\n".join(item[k] for k in ("contrast", "change", "read"))
        other = render_operations(evidence["operations"], question)
        if other:
            examples += "\nOTHER USES (possible flows only)\n" + other
    return "CITED USES", examples, history, ""


PUBLIC = """Plan a test at each distinct public observation in the request. A combination gap is a use the existing checks leave ambiguous. For example a renderer always reads after an explicit update, while another client reads automatically. Trigger the change in the first example and preserve the second consumer's original read before any manual update. Keep the unmodified example for comparison.

Work through the user's clauses, including notes, examples and compatibility. Use the ranked P pairs to locate actual calls and results. Arrows are possible transfers. Find an input on one side and a different consumer on the other. Keep the public receiver, setup and read, transferring the one condition that changes what is observable. Fill a missing fact from another P or historical edit C only when necessary. Ignore expected results. Keep the exact operands of an earlier disagreement, even if somebody already ran it. Cover each distinct effect once, including ordinary inputs absent from the examples.

Write a small matched table immediately for each effect. Use real values. Include ordinary defaults alongside the example, intersect separate conditions on one subject and vary conditions always seen together independently. On transitions keep the original subject, establish the baseline before the event and observe the actual new state on it. Stop at the requested number. No proposals to rank or trade off."""

CHALLENGE = """For each listed slot fill a missing cell at the assigned public read. A combination gap occurs when the same observation on all existing examples could justify two different rules. Use the request to decide what users can do independently. Follow the supplied use to the first relevant decision in the production change. A P number links the slot to its original static context. It is a clue, not proof of the rule or a new topic.

Find two roles the examples always make coincide. Keep one fixed while changing just the other. Preserve the original operands and consumer. Before dismissing a condition as redundant, ask whether it was already true at the start or became true during this interaction. When two conditions concern the same subject, test them together where only one becomes true. For a configurable operation separate creation from first use on that very subject. Establish the baseline, activate the operation, and observe the first valid read before further changes. Keep implicit choices absent and disable competing triggers.

Give ONE concrete input in the same experiment. If already decisive, give its necessary activation condition. State the literal operands, receiver, ordering and read. No new topics, code, explanations or predicted answers. Return JSON only {"selected":[{"slot":1,"input":"one executable change with exact prerequisite and observation, about 45 words"}]}. Use each listed slot number exactly once, in order."""


CHALLENGE_PROGRAM = (
    TABLE_PROGRAM
    + """
Execute the original comparison AND the specified EXTRA INPUT at that same public read, even if you consider one redundant. Keep all other settings unchanged. For a FIXED CHANGE the given comparison is complete. Do not add anything. Keep the simple conventional case even when richer examples are available. Exercise different natural bindings independently without adapting them to agree. Keep the first observed result, let automatic effects finish naturally and read again. Use the shortest public API returning the actual value. Submit with the native tool now."""
)


def challenge_input(task, items, evidence):
    """Ask only for the missing input at each already assigned read."""
    change = "\n".join(
        diff for _, diff in split_prod_patch_by_file(task["submitted_patch"])
    )
    links, assigned = {}, []
    for item in items[len(evidence["changes"]) :]:
        if "invalid" in item:
            continue
        labels = []
        for rank in item["pair_ranks"]:
            if str(rank) in evidence["relations"]:
                tag = f"P{rank}"
                labels.append(tag)
                links[tag] = evidence["relations"][str(rank)]
        source = ", ".join(labels) or "no linked call"
        assigned.append(
            f"Slot {item['rank']} ({source})\n{item['contrast']}\n{item['change']}\n{item['read']}"
        )
    if not assigned:
        return None
    request = "PUBLIC REQUEST\n" + task["issue"]
    return CHALLENGE, "\n\n".join(
        (
            request,
            "PRODUCTION CHANGE\n" + change,
            "STATIC CALLS AND POSSIBLE READS\n"
            + "\n".join(f"{tag} {text}" for tag, text in links.items()),
            "ASSIGNED EXPERIMENTS\n" + "\n\n".join(assigned),
            request,
        )
    )


def add_inputs(items, evidence, supplement):
    """An extra input may never replace a comparison or take another slot."""
    open_slots = {
        item["rank"]
        for item in items[len(evidence["changes"]) :]
        if "invalid" not in item
    }
    extra = {}
    for row in supplement["selected"]:
        if not (
            isinstance(row, dict)
            and type(row.get("slot")) is int
            and row["slot"] in open_slots
            and row["slot"] not in extra
            and isinstance(row.get("input"), str)
            and row["input"].strip()
        ):
            return items, "invalid, duplicate or unassigned extra input"
        extra[row["slot"]] = row["input"]
    if extra.keys() != open_slots:
        return items, "extra inputs do not cover the assigned slots"
    result = []
    for item in items:
        if item["rank"] in extra:
            item = dict(
                item, change=item["change"] + "\nEXTRA INPUT: " + extra[item["rank"]]
            )
        result.append(item)
    return result, ""
