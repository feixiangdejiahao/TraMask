"""Prompt projections for old contract, transfer and selection transcripts."""

from eviweave.observation_gaps import HOSTS
from experiments.behavioral_masking.ecgc_20261215.transcript import message

CONTRACT = """Act as an independent maintainer checking whether a submitted change actually meets the PUBLIC REQUEST. Find concrete counterexamples in ordinary public use. Old tests can pass while asserting the very mistake you are looking for. Do not assume the changes or the tests are correct.

The program analysis has recovered concrete uses U, other clients X, submitted source D, argument alternatives and execution context. Your part is the missing semantic link. Which public distinction matters, which two histories should be compared, and at which observation would a user tell the difference? A combination gap is a distinction left undecided by the old observations. Two behaviors can each work in isolation yet disagree when one supplies a value, context, event or observation to the other. An implementation branch can supply one of these, but you must activate it through a real public use.

Start from a plausible defect, not from a list of pairs. For each public promise, compare a minimal, independently chosen acceptance example against the actual code. Include ordinary old behavior that must still work for the new feature. Look for two inputs that a caller distinguishes but the implementation collapses, or two ways of doing the same thing that take inconsistent paths. Try to falsify the assumption shared by the code and its own examples. Pay special attention to the simplest legal case hidden by their scaffolding. If a checked case combines several inputs, isolate each part. If examples always use complete explicit settings, examine the normal public call without that override or with only part supplied. Conversely, where roles are tested separately, can they overlap on one subject at one decision? Use only distinctions supported by the contract. Do not spend the budget inventing complicated stress cases.

Trace the difference to the first observation that would catch it. A correct intermediate value is not enough if it is consumed again. Follow that exact value into its next operation. For a stateful use keep object identity, and put the action between the two relevant events. Identify the sampling time, including the state just before an automatic transition. For failure or early termination, actually reach the failing operation, capture the exit and inspect the affected object immediately before caller cleanup or recovery. For a transformation inspect the actual representation the next consumer receives, even when a round trip looks fine.

Give the best independent disagreements first. Compare the actual operands and results in the submitted implementation. Prefer a likely real defect on a common input to an arbitrary edge. Visit each different public decision before spending another place on the same one. Old examples and process exits show what someone tried, not that a requirement holds. A complete example repeated with another expectation is not a new combination.

Deliver up to ten precise changes, one per item. Start from a runnable U and transplant a specific fact from another U, X or D. Both must do real work. You may derive a minimal value to make them interact. The programmer gets ONLY these two fragments plus keep, control, variant, read. Give enough detail to execute without having to rediscover any condition. Include exact inputs and activation, where and in what order to make the one change, and a sensitive public measurement in both rows. No verdicts, menus, private helpers, or full programs. In target and source copy a short distinctive exact substring from each original fragment identifying the relevant operation or operand. No ellipses. These are source anchors, not the new inputs.

Return JSON only {"selected":[{"host":"U1","donor":"D1","target":"exact U text","source":"exact donor text","decision":"brief public distinction and code location","keep":"shared concrete setup, activation and live objects","control":"exact original action","variant":"one concrete transfer and where to apply it","read":"public measurement and exact time in both rows"}]}. Aim for ten if supported. Use the labels in the supplied material."""


def contract_input(issue, workspace, index, bindings):
    """Report only source-resolved defaults and actual process identities."""
    carriers, scripts = [], []
    for label, use in index.uses.items():
        if not label.startswith("U") or use["kind"] not in HOSTS:
            continue
        carriers.append(label)
        if label in index.observed:
            exits = {
                str(r["exit"])
                for r in index.observed[label]["runs"]
                if r["scope"] == "script"
            }
            if exits:
                scripts.append(f"{label} ({','.join(sorted(exits))})")
    facts = ["VALIDATION HOSTS " + " ".join(carriers)]
    if scripts:
        facts.append(
            "Historical direct scripts (process exit, not branch coverage) "
            + " ".join(scripts)
        )
    defaults = {}
    for record in bindings:
        if "default" in record:
            d = record["default"]
            key = d["path"], d["line"], record["field"]
            defaults.setdefault(
                key,
                f"{record['host']} {record['api']} supplies {record['field']}={record['explicit']}, {record['witness']['label']} omits it. Declaration default {d['value']} at {d['path']}:{d['line']}",
            )
    if defaults:
        facts.extend(
            [
                "EXPLICIT VS IMPLICIT INPUTS (check whether the setting masks the decision)",
                *defaults.values(),
            ]
        )
    return message(issue, workspace) + "\n\n" + "\n".join(facts)


TRANSFER = """Identify the most informative missing observations of this public API. You have fragments of real validation uses U, other callers X, and conditions D in the submitted code. Program analysis already supplies operation paths, changes of argument form and concrete observation points. Use this evidence as your working set. Your role is to tell which alternatives are semantically interchangeable and when an apparent interchange would break the public promise. Work from clients and the specification. You do not have to diagnose or prove implementation bugs.

A combination gap is an untried intersection of behaviors. Find the hidden restriction in how a feature was exercised. An implementation could satisfy every old example while only working under that restriction. Provide the simplest legal counterexample to the restriction. Start with the ordinary case for each independent public guarantee. Work across two different uses, including other callers X. Place the donor's condition, action, input form or observation at a precise point in the host. If using D, name the visible condition it contributes. Never just repeat an example or change an expectation. Try the opposite direction too. When the uses differ along two axes, separate them. Hold one fixed while changing the other.

Use these questions to locate a missing interaction, as applicable.
* What input is assumed complete, uniform, unique or always explicitly supplied? Isolate one member, leave the rest to normal defaults, or make two distinct roles share just one key or value. Check the public representation the next consumer sees. Include ordinary alternative forms from actual clients, including where the feature interacts with pre-existing behavior.
* Can a broader case and a narrower one apply at once? Compose the operands at the same decision on one object. Do not test them separately. Move one value across the smallest decision boundary that leaves other requirements satisfied.
* When is a value sampled? Insert the change between creation and use, or between consecutive uses, without replacing the object. Observe each side of the transition. Follow a result into the next consumption, including a deferred effect. For an early exit actually advance the consumer, record the exit or exception and inspect the original object's state before caller recovery or cleanup.

The path index is selective. An arrow follows a slot, a wavy arrow indicates possible derivation, and state? marks an intervening operation. A labelled output means a line was matched in an earlier script. None of these implies a correct result. Inspect the original code. Look for transfers from the validation fragments themselves. Code D helps you activate a condition via public inputs. Both rows must run against the identical submitted code. Never propose a patch, change the implementation, or include an expected answer in the instruction. Do not assume shared names imply a valid composition. Preserve any setup required for the action to take effect, remove overrides which would mask it, and choose a read that distinguishes the alternatives. Prioritize simple, independent contract checks across the whole request over exotic stress or many variants on one topic.

Return JSON only {"selected":[{"host":"U1","donor":"X1","target":"short exact substring of host","source":"short exact substring of donor","decision":"the public rule this distinguishes","keep":"concrete shared setup including activation","control":"baseline action and inputs","variant":"single transfer, exact operands, location and order","read":"public observation, timing and receiver in both rows"}]}. Aim for ten different decisions, at most ten. Each host is a listed validation U. Each donor is a different U, X or D. Both must actually contribute. No explanations outside the object, predictions, assertions, private entry points or test programs. Give enough detail that a programmer seeing only keep, control, variant, read and those two original fragments can execute directly without rediscovering the interaction."""


def transfer_input(issue, workspace, index, bindings, samples):
    from eviweave.observation_frontier import delegation, frontier, rendered_reads

    rows = frontier(index, rendered_reads(index, samples))
    bridges = list(delegation(index))
    return "\n\n".join(
        [
            contract_input(issue, workspace, index, bindings),
            "PATHS TO OBSERVATIONS\n" + "\n".join(rows),
            *(
                [
                    "POSSIBLE DELEGATION (verify the field and call binding, compare how arguments are packaged)\n"
                    + "\n".join(bridges)
                ]
                if bridges
                else []
            ),
            "PUBLIC PROMISES TO DISTINGUISH\n" + issue,
        ]
    )


SELECT = """Select up to ten independent missing public experiments. An experiment tests a combination gap when it joins conditions from different uses at one decision and the old observations could not distinguish their interaction. A passing script, a name match or a branch in the submitted code is not a specification.

Start with the numbered candidate interventions. The program has traced a subject, an input change or action, a consumption interval and a read. Decide which are legal and informative under the public request. Keep a complete experiment by its identifier alone. Do not redesign its setup. Omit a candidate if its effective input is unchanged, the result is already settled before the action, or an existing example covers it. Do not treat two controls for the same experiment as independent.

For an unresolved condition use PATHS TO OBSERVATIONS and POSSIBLE DELEGATION to locate one concrete transfer. A straight arrow carries a result, ~> is a possible dependency, state? is an intervening action. Historical output belongs only to the identified print site. A joint rendering may change for any argument. The index is selective. Check the source text before deciding. In a conditional delegation name the branch required, pick inputs which actually enter it, preserve the public entry and read what its client receives. At a later operation check how its operands relate to the earlier ones. Preserve identity, order, and any live resource. Advance deferred consumers. Measure both ordinary and exceptional exits before recovery or cleanup.

Return JSON only {"selected":[{"choose":"G1"},{"host":"U1","donor":"X1","target":"unique exact text inside the host call","source":"unique exact donor substring","decision":"public distinction","keep":"setup and conditions shared by both rows","control":"baseline action and inputs","variant":"one exact change with operands and location","read":"measurement, timing and subject in both rows"}]}. Each item is either a supplied G identifier alone or a complete new intervention. If correcting a candidate use the latter form. Use a listed validation host and a distinct U, X or D donor. Target must identify one concrete invocation or input within one invocation. Source may identify a declaration or branch. Copy literal quotations without ellipses. Give the programmer enough to execute with those two fragments and no further discovery. Use public calls and the identical implementation in both rows. No assertions, edits to implementation, expected answers or test programs. Rank by public significance. Return fewer than ten if the remaining items lack support."""


def selection_input(issue, workspace, index, bindings, samples, offers):
    """Use the same versioned path and preconditions for review and delivery."""
    cards = []
    for rank, r in enumerate(offers, 1):
        d = r["path"]["decision"]
        route = " → ".join(d["through"]) or "local"
        cards.append(
            f"G{rank} {r['host']} + {r['donor']} | {d['operation']} [{d['input']}] | retained calls {route} | {d['exit']}\n"
            f"KEEP {r['keep']}\nCONTROL {r['control']}\nCHANGE {r['variant']}\nREAD {r['read']}"
        )
    return (
        transfer_input(issue, workspace, index, bindings, samples)
        + "\n\nCANDIDATE INTERVENTIONS\n"
        + (
            "\n\n".join(cards)
            if cards
            else "No complete candidates. Use the cited paths to supply the missing intervention."
        )
    )
