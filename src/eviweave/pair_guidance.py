"""Resolve one open contract question on a selected pair of validation uses.

Source anchors identify actual call occurrences. An anchor is provenance for a
hypothesis, never proof of its contract or an instruction to change production.
"""

from .activation import preserve_activation
from .behavior_paths import position
from .observation_frontier import frontier, rendered_reads
from .relation_probe import instruction

COMPLETE = """You have one evidence pair and one experiment slot. Resolve ONE missing interaction under the public request. The next author gets the two sources and your instruction. No expected values, assertions, implementation edits or full test code.

A combination gap is a behavior left undecided by the existing readings. If the offered experiment already isolates a meaningful such interaction, return {"choose":"G1"} unchanged. Otherwise complete one experiment. Use the call index to identify where the host A consumes a condition and which occurrence in B supplies a different use, ordering, or read. A shared word alone is not a link. The recorded paths are hints, not proof of reachability.

Look for a public distinction that existing examples cannot resolve. Keep the surrounding values that make it observable. Within one lifetime track what is produced, what consumes it, and when a later action can erase the evidence. For stateful interactions ask whether a rule about a previous operation still applies after its state changes. For a structured value locate the exact inner occurrence reaching the consumer. Consider normal and exceptional exits. Only use an angle supported by these sources. Choose the smallest contrast where the two interpretations would give different public observations. Do not simply repeat a complete test, switch to a different feature or list alternatives.

For a new or corrected instruction return JSON only {"target":"A call ID","source":"B call ID","keep":"fixed setup, exact inputs and live objects","control":"ordered baseline actions","variant":"one concrete transfer, where and when, with an executable value","read":"the same public measurement and precise checkpoint in each row"}. The IDs must be copied from the index, e.g. A2 and B3. The author already gets the fixture scopes. When no grounded contrast is possible return {"abstain":"reason"}."""


def pair_material(issue, index, runs, choices):
    """Freeze the writer-independent facts for one oriented pair."""
    host, donor = index.uses
    a, b = index.ids[host], index.ids[donor]
    identity = {"a": a, "b": b, "host": "A", "donor": "B", "keep": ""}
    (context,) = preserve_activation([identity], index.programs, index)
    blocks = ["PUBLIC REQUEST\n" + issue]
    calls = {}
    for name, label in (("A", host), ("B", donor)):
        part = index.uses[label]
        blocks.append(f"{name} [{label}] {part['path']} {part['name']}\n{part['text']}")
        for at in index.by_label[label]:
            key = name + str(at[1] + 1)
            calls[key] = index.anchor(at)
    lines = []
    for key, site in calls.items():
        label = site["use"]
        where = position(index.raw[label], site["span"][0])
        lines.append(f"{key} {where} {site['api']}")
    blocks.append("SOURCE CALLS\n" + "\n".join(lines))
    paths = frontier(index, rendered_reads(index, runs), limit=2400)
    if paths:
        blocks.append("PATHS TO READS (~> possible dependency)\n" + "\n".join(paths))
    offer = choices[0] if choices else None
    if offer:
        blocks.append("G1\n" + instruction(offer))
    elif context["keep"]:
        blocks.append("HOST CONTEXT\n" + context["keep"])
    return {
        "text": "\n\n".join(blocks),
        "calls": calls,
        "offer": offer,
        "context": context["keep"],
    }


def resolve_pair(material, reply):
    """An unbound completion consumes the slot, without silent replacement."""
    if not isinstance(reply, dict):
        return {"invalid": "expected a JSON object"}
    if "choose" in reply:
        if reply == {"choose": "G1"} and material["offer"]:
            return material["offer"]
        return {"invalid": "unavailable or ambiguous choice"}
    if "abstain" in reply:
        return {"invalid": "abstained", "reason": reply["abstain"]}
    fields = ("keep", "control", "variant", "read")
    for k in (*fields, "target", "source"):
        if not isinstance(reply.get(k), str) or not reply[k].strip():
            return {"invalid": "missing " + k}
    for k, side in (("target", "A"), ("source", "B")):
        if not reply[k].startswith(side) or reply[k] not in material["calls"]:
            return {"invalid": "unbound " + k}
    if reply["variant"].strip() == reply["control"].strip():
        return {"invalid": "unchanged input"}
    at, source = (material["calls"][reply[k]] for k in ("target", "source"))
    result = {k: reply[k].strip() for k in fields}
    result["keep"] = (material["context"] + "\n" + result["keep"]).strip()
    return {
        **result,
        "host": at["use"],
        "donor": source["use"],
        "path": {"origin": "semantic", "at": at, "from_use": source},
    }


SOURCE_COMPLETION = """The program analysis found two related uses and no complete contrast. Supply one executable combination instruction for a different author. Do not write the test or specify expected answers.

Compare the scope of a public promise with the condition that controls it in the delivered change. A condition in an implementation can be too narrow or too broad even if every existing use succeeds. What is the smallest state or input on which those scopes disagree? Anchor that question to a call in each source. Use one as the executable host. Transfer a specific condition, action or reading from the other to the same live subject. Pin down the concrete value, action order and first observable effect. Do not cite a full preexisting reproduction or merely change its expected answer. Do not rely on private calls or edits. The author sees A and B but not the implementation.

Return JSON only {"target":"A call ID","source":"B call ID","keep":"shared setup and live objects","control":"ordered baseline actions","variant":"one exact change with value, consumer and timing","read":"public measurement and checkpoint in both rows"}. Use exact occurrence IDs from SOURCE CALLS. If no interaction is supported return {"abstain":"reason"}."""


def with_changes(text, uses):
    """This diagnostic exposes the delivered production hunks, never test outcomes."""
    changes = [
        f"{r['path']} {r['name']}\n{r['text']}"
        for r in uses
        if r["kind"] == "implementation_change"
    ]
    return text + "\n\nDELIVERED CHANGES\n" + "\n\n".join(changes)
