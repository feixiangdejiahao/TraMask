"""Old acceptance, draft and review messages for archived model experiments only."""

import re
from collections import defaultdict
from itertools import islice

from eviweave import combination_guidance as guidance
from eviweave.combination_guidance import _coordinates
from eviweave.program_ranking import _terms


def _prompt_panel(workspace, programs, profiles, issue):
    names = {i: f"U{j}" for j, i in enumerate(workspace["indices"], 1)}
    changes = "\n".join(
        p["text"] for p in workspace["uses"] if p["label"].startswith("D")
    )
    changed = set(re.findall(r"\b([a-zA-Z_$][\w$]*)\s*\(", changes))
    fields = _variations(programs, profiles, names, _terms(issue), changed)
    return dict(workspace, ports="\n".join(islice(fields, 36)))


def panel(programs, profiles, links, selected, issue, patch, *, limit=46000):
    workspace = guidance.panel(
        programs, profiles, links, selected, issue, patch, limit=limit
    )
    return _prompt_panel(workspace, programs, profiles, issue)


def manifest_panel(manifest):
    issue, base, sites, programs, *rest = guidance.manifest_panel(manifest)
    return issue, _prompt_panel(base, programs, sites, issue), sites, programs, *rest


def _variations(programs, profiles, names, request, changed):
    """Offer the original values and explicit zero-argument uses on the same port."""
    cells = defaultdict(dict)
    empty = {}
    for i in names:
        for site in profiles[i]["sites"]:
            if all(a["slot"] in ("receiver", "callable") for a in site["inputs"]):
                empty.setdefault(site["api"], i)
        for key, value in _coordinates(programs[i], profiles[i]):
            cells[key].setdefault(value, i)

    def priority(key):
        api, _, field = key
        name = api.rsplit(".", 1)[-1]
        return (
            -len(request & _terms(field + " " + name)),
            name not in changed,
            not field,
            key,
        )

    for key in sorted(cells, key=priority):
        api, position, field = key
        offers = cells[key]
        if len(set(offers.values()) | ({empty[api]} if api in empty else set())) < 2:
            continue
        entries = []
        if api in empty:
            entries.append(f"{names[empty[api]]} (no arguments)")
        entries.extend(f"{names[i]} {val}" for val, i in offers.items())
        yield f"{api} {position} {field} | " + " | ".join(entries[:8])


def _review_panel(base, expanded, offers):
    """Show new source material only for the endpoints of a ranked proposal."""
    selected = {r[k] for r in offers for k in ("host", "donor")}
    previous = set(base["indices"] + base["neighbors"])
    n = len(expanded["indices"])
    m = n + len(expanded["neighbors"])
    hosts = []
    clients = []
    excerpts = []
    uses = []
    for j, i in enumerate(expanded["indices"] + expanded["neighbors"]):
        row = expanded["uses"][j]
        if i not in previous and row["label"] not in selected:
            continue
        uses.append(row)
        if j < n:
            hosts.append(i)
        else:
            clients.append(i)
            excerpts.append(expanded["excerpts"][j - n])
    uses.extend(expanded["uses"][m:])
    return dict(base, indices=hosts, neighbors=clients, excerpts=excerpts, uses=uses)


DESIGN = """Choose up to ten new, executable contrasts for a developer who wants to check a submitted change. You have a public contract, uses recovered from actual validation work (U), supplementary calls from other clients and alternative argument shapes (X, excerpts), and excerpts of the submitted implementation (D). A combination gap is a distinction the existing observations leave undecided. An example can run and even pass while silently accepting the wrong behavior. The selection unit is the missing experiment, not a pair of related names.

Work like a maintainer doing a correctness review. Look for the smallest ordinary regression and any inconsistent behavior the checks could have missed, including cases where the implementation appears plausible. Treat the task as a specification with multiple independent obligations. Look for a hidden assumption shared by the tests and the implementation. Test what happens when that assumption alone stops holding. For each proposed transplant mentally trace that exact input through the relevant decision until a caller can tell. A variation outside a decision cannot reveal what happens inside it. Favor a concrete violated obligation over a generic stress test. Where the implementation delegates to a different operation, use existing clients of that operation to check the argument shape it expects.

Find the strongest evidence of a disagreement. Begin with a concrete validated public operation and its read. Locate the decision in the implementation responsible for that read. Compare what the public request or existing callers require with what that decision actually does. Ask which condition can change the outcome while the developer's check would still pass. Think about the minimal ordinary case too: a special case can work while the standard path breaks. Consider every distinct public obligation before spending another slot on the same feature.

Fill that gap by transferring one *specific* fact from a second fragment into the host. It can be an input form, a precondition, the order of live uses, or an observation applied at a new point. A D fragment can donate a concrete branch, absent argument, guard, or interaction that is missing from the U examples. State exactly which part of the donor is exercised where. Derive a public way to reach it. Do not call implementation helpers. Do not cite incidental scaffolding. A bare copy of a complete use, or a new input unrelated to both fragments, is not a combination.

Rank highest a legal input with a specific reason to expect different observable behavior between the intended contract and this submission. Next prefer an independent uncertainty in a different public effect. Do not reward novelty or complexity alone. Check what happens to the actual operands in both rows. If two conditions are involved, they must be live at the same decision on the same subject. Keep required earlier events and the first distinguishing read, including state observable on exceptional exit. Drop choices defeated by setup, overwritten state or an insensitive read. Static input groups help locate alternatives; inspect the fragments to check that they really fit.

Each selected item goes to a programmer who gets only those two fragments and the instruction. Make it directly actionable. KEEP must identify the public setup including activation, lifetime and bindings. CONTROL gives the exact baseline. CHANGE names one minimal transplant into it with exact operands and order. READ specifies the public observable, receiver, and when to capture it in both rows. Describe operations only. Omit predictions, assertions and alternative proposals. Prefer ten distinct comparisons if supported.

Return JSON only {"selected":[{"host":"U1","donor":"D1","keep":"setup","control":"baseline action","variant":"concrete change and where it goes","read":"observation and time"}]}. Use actual identifiers. Host must be a runnable U, donor a different U, X or D. No code for the test itself."""


ACCEPTANCE = """Design the ten most useful new acceptance comparisons for the public request below, grounding every comparison in the supplied validation history. You are the maintainer deciding what would actually demonstrate compliance. The public contract and the conventions of existing callers are authoritative. The submitted implementation may have defects. Its tests may even encode those mistakes as passing expectations.

Use the following process internally.

1. List the independent promises of the request in your own words. Include ordinary behavior the change must preserve. For each promise, ask what an independent caller would directly check, how a reasonable but incomplete implementation might pass the existing checks, and what exact example would expose the difference. Focus on explicitly requested behavior, the interaction between requested features, and familiar legal inputs. Avoid exotic cases, private helpers, malformed inputs and incidental implementation details unless called for. Include important clauses even when no old test mentions them by name.
2. Locate concrete validation actions that can carry each comparison. Identify the setup and observation of each. A combination gap is a missing experiment implicit in those actions: if two examples pin down parts of a contract in isolation, do those same parts still work when they meet? A name match alone is not a gap. Treat the static grouping as leads. Use a validation fragment U as the host. Transfer a specific behavior, input shape, context or read from another U, a recorded client X, or a branch D in the submitted change. Copying a complete example or changing only its expected answer does not count. You may synthesize a new operand from the evidence. You do not have to preserve the author's incidental choices.
3. Look for assumptions the checks and the code share. For each comparison make one such assumption false. When several constraints concern one subject, put them into a single decision on that subject rather than observing each separately. Make a behavior appear INSIDE another behavior, at the point where its meaning changes. Compare the ordinary and exceptional cases on exactly the same observation. If the default or an omitted part has never been tested, remove only that explicit part. When independent parameters always coincide in the evidence, vary just one across a meaningful boundary. If behavior depends on time, put the change BETWEEN the two decisive events, reuse the original receiver, and read before a later action could hide the difference. For a dependency, vary an input that should be irrelevant and measure the effect on the dependent operation. For a transformation, inspect the first output a real consumer would need, even when a round trip seems to work.
4. Rank by how likely the comparison is to reveal a concrete violation of an important promise. Check the actual stimulus against the code to see whether the intended behavior will be reached. The simplest witness of an untested requirement beats another obscure variation on a well covered one. Spread the budget across different promises and observations. Choose a single precise experiment per rank, no menus. Preserve binding, setup, legal values, timing and lifetimes. Include both rows and the sensitive read even on an error path if needed.

A programmer will receive ONLY your instruction and the two cited fragments. Give enough information to implement the experiment directly without independently discovering which case matters. State the exact public API, concrete inputs and the required event order. Specify both the observation and its timing. Do not provide expected results, assertions, private helper calls or full test code.

Return JSON only {"selected":[{"host":"U1","donor":"X1","keep":"shared concrete setup and activation","control":"exact baseline stimulus","variant":"one new transfer including its source, operands and location","read":"public measurement and timing in both rows"}]}. Use actual identifiers from the input. The host must be a runnable U, the donor another U, X (other client excerpt) or D (delivered code excerpt). Return ten if possible, at most ten."""


REVIEW = """Review an unverified draft of acceptance tests against the public request and the submitted code. Your job is to deliver up to ten concrete, executable comparisons. The observations in the validation history are evidence of what was exercised, not oracles. The draft is expendable.

First look for lost distinctions in the validation history, independently of the draft. A combination gap occurs when two interpretations of the public contract fit all the old observations but diverge on applying parts of those uses together. Reconstruct the state, operation, and observation of the relevant uses. Which facts always travel together in them? Which distinctions does the submitted code forget, or introduce for no good reason? Trace the smallest legal caller action that separates these interpretations. Look for both directions: two cases that must remain distinct but share a representation or path, and two forms of the same promise that take different paths. Tests may actively assert the same mistaken assumption as the implementation.

Seek the simplest missing cell of an interaction. Compose roles on the same subject, not just names. A narrower case can coexist with its broader category, one construct can be used inside another, and an implicit input can come from the surrounding context. Try the common alternative form of a feature where the code recognizes only one shape. Ask when an input is actually sampled. If creation, first use, update or notification are separate, move the change across that boundary on the original receiver. Read at the first point the user can tell, before later events, recovery, normalization or finalization can mask it. Remove extra factors that could explain away the difference. Apply these ideas only where supported by the code and the request.

Then audit the draft. Keep its strongest comparisons. Replace weak or redundant ones with missed interactions discovered above. Check the real operands, lifetime, order, and path through the submitted code. Favor comparisons that expose a plausible, concrete discrepancy with the public contract on ordinary inputs. Give priority to independent obligations over variants of the same effect. Where the public request supports multiple cases of a rule, do not infer coverage of the whole rule from one example.

Each comparison must combine an actual validation use U with a distinct U, a client call X, or an implementation condition D. Both must contribute. Derive a concrete change from the donor and put it in the host's context, including any setup needed to reach it. Do not simply repeat an existing complete example with a new expectation. In particular, the transferred row itself must exercise the missing interaction. Record the decisive public observation in both rows. Make the change precise enough to execute from your instructions and the two cited snippets alone. Include the exact public inputs, where the transplant goes, and when and on what to read, including after an error if relevant. One experiment per rank. Do not supply assertions or test code.

Return JSON only {"selected":[{"host":"U1","donor":"D1","distinction":"brief public reason the old observations do not cover this interaction, with the code location if available","keep":"shared setup and activation","control":"concrete baseline action","variant":"one precise transfer with operands and order","read":"public measurement and timing in both rows"}]}. Use the actual source labels. The programmer will not see your distinction or the draft. Return ten when supported."""


def review_message(prompt, draft, title="UNVERIFIED DRAFT"):
    """The reviewer sees unscored proposals. The writer never sees unselected items."""
    lines = []
    for r in draft:
        if "invalid" not in r:
            lines.append(
                f"{r['host']} + {r['donor']}\nKEEP {r['keep']}\nCONTROL {r['control']}"
                f"\nCHANGE {r['variant']}\nREAD {r['read']}"
            )
    return prompt + "\n\n" + title + "\n" + "\n\n".join(lines)


def message(issue, workspace):
    entries = [
        f"{p['label']} {p['kind']} {p['path']} {p['name']}\n{p['text']}"
        for p in workspace["uses"]
    ]
    n = len(workspace["indices"])
    m = n + len(workspace["neighbors"])
    extra = [
        f"{p['label']} {p['path']} {p['name']}\n{text}"
        for p, text in zip(workspace["uses"][n:m], workspace["excerpts"], strict=True)
    ]
    return "\n\n".join(
        [
            "PUBLIC REQUEST\n" + issue,
            "SUBMITTED CHANGE EXCERPTS\n" + "\n\n".join(entries[m:]),
            "OTHER CLIENTS AND ALTERNATIVE FORMS (call excerpts)\n" + "\n".join(extra),
            "STATIC INPUT ALTERNATIVES (hypotheses)\n" + workspace["ports"],
            "VALIDATION FRAGMENTS\n" + "\n\n".join(entries[:n]),
        ]
    )


def bind(workspace, reply):
    """Invalid suggestions consume their original rank and are never backfilled."""
    labels = {f"U{j}": i for j, i in enumerate(workspace["indices"], 1)}
    donors = {p["label"]: p["label"] for p in workspace["uses"]}
    donors.update(labels)
    donors.update({f"X{j}": i for j, i in enumerate(workspace["neighbors"], 1)})
    rows = []
    seen = set()
    for rank, row in enumerate(reply["selected"][:10], 1):
        reason = None
        fields = ("host", "donor", "keep", "control", "variant", "read")
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k].strip() for k in fields
        ):
            reason = "incomplete instruction"
        elif row["control"].strip() == row["variant"].strip():
            reason = "identical control and change"
        elif (
            row["host"] not in labels
            or row["donor"] not in donors
            or row["host"] == row["donor"]
        ):
            reason = "unbound or identical endpoints"
        else:
            key = tuple(row[k].strip() for k in fields)
            if key in seen:
                reason = "duplicate instruction"
            seen.add(key)
        if reason:
            rows.append({"rank": rank, "invalid": reason})
        else:
            rows.append(
                {
                    "rank": rank,
                    "a": labels[row["host"]],
                    "b": donors[row["donor"]],
                    **{k: row[k] for k in fields},
                    **{
                        k: row[k]
                        for k in ("target", "source", "decision")
                        if isinstance(row.get(k), str)
                    },
                }
            )
    return rows


def boundary_material(extra, windows, fixed):
    """Expose callers outside change hunks without sharing unselected drafts."""
    return review_message(
        extra + "\n\nSURROUNDING CODE\n" + windows, fixed[:5], "FIXED FIVE"
    )
