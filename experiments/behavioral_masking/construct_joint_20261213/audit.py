"""Check whether the selected relation, inputs, observation and sources reached the writer."""

import argparse
from collections import Counter
from itertools import zip_longest
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import reported_row_phases
from eviweave.transfer import catalog, render_fragments
from eviweave.usage_projection import project_uses
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import (
    LINK,
    STEPS,
    prompt,
    sent,
)


def discovery_sources(evidence, trace):
    """Resolve C numbers against the original history, including repeated steps."""
    assert redact(project_uses(evidence["pairs"], {})) in trace
    blocks = evidence["check_blocks"]
    assert "\n\n".join(blocks) == evidence["checks"]
    steps = {}
    for i, block in enumerate(blocks, 1):
        assert redact(f"C{i} {block}") in trace, i
        steps[i] = int(STEPS.match(block)[1])
    if "routes" in evidence:
        for rank, route in evidence["routes"].items():
            assert redact(f"P{rank}: {route}") in trace
        return steps
    hints = [
        f"P{rank} | " + " / ".join(items)
        for rank, items in evidence["hints"].items()
        if items
    ]
    if hints:
        assert redact("TENTATIVE STATIC LINKS\n" + "\n".join(hints)) in trace
    return steps


def writer_sources(evidence, steps, q, shown, text):
    """A step alone cannot identify which of the tests at that step was sent."""
    cited = dict.fromkeys(r["check"] for r in q["basis"] if r["check"])
    primary = next((r["pair"] for r in q["basis"] if r["pair"]), 0)
    if primary:
        assert shown[0] == primary
    # Check the actual headings independently of the writer's excerpt policy.
    for i in cited:
        heading = evidence["check_blocks"][i - 1].partition("\n")[0]
        assert sent(f"{heading[:-1]}, C{i}]") in text
    assert q["steps"] == sorted({steps[i] for i in cited})
    frequency = Counter(steps.values())
    unshown = sorted(set(q["pair_ranks"]) - set(shown))
    # A full body can also reach the writer through an A/B example or setup.
    missing = [
        i
        for i in cited
        if sent(evidence["check_blocks"][i - 1].partition("\n")[2]) not in text
    ]
    uncited = not primary and not cited
    hints = evidence["routes"] if "routes" in evidence else evidence["hints"]
    return {
        "checks": " ".join(f"C{i}" for i in cited),
        "check_refs": len(cited),
        "step_refs": len(q["steps"]),
        "ambiguous_step_refs": sum(frequency[n] > 1 for n in q["steps"]),
        "same_step_multiple_checks": int(len(cited) > len(q["steps"])),
        "cited_pair_with_hint": int(bool(hints.get(str(primary)))),
        "multiple_pairs": int(len(q["pair_ranks"]) > 1),
        "unshown_pairs": " ".join(f"P{i}" for i in unshown),
        "unshown_pair_refs": len(unshown),
        "complete_check_bodies": len(cited) - len(missing),
        "incomplete_check_bodies": len(missing),
        "incomplete_checks": " ".join(f"C{i}" for i in missing),
        "uncited_pairs_shown": int(uncited and bool(shown)),
        "uncited_history_shown": int(
            uncited and "\nHISTORICAL EXAMPLE (possibly outdated)\n[step " in text
        ),
        "uncited_setup_shown": int(
            uncited
            and "\nRELATED SETUP FROM A RUNNER (ignore assertions)\n[step " in text
        ),
    }


def original_contrasts(src, rejected, suggestions):
    """Check source identity and order against the independent model replies."""
    views = {
        view: read_json(src / view / "parsed.json")["uses"]
        for view in ("decisions", "trace", "factors")
        if view not in rejected
    }
    originals = [
        (view, row)
        for group in zip_longest(*views.values())
        for view, row in zip(views, group, strict=True)
        if row is not None
    ]
    for (view, row), suggestion in zip(originals, suggestions, strict=True):
        assert suggestion["view"] == view
        if view != "trace":
            assert suggestion["pair"] == suggestion["check"] == 0
        for field in ("use", "operation", "rows", "read"):
            assert suggestion[field] == row[field], (src.name, view, field)


def writer_table(q, text):
    """Every R input has its own setup, row and observation inside the same task."""
    uses, operations, inputs, reads = [], [], [], []
    for i, entry in zip(q["row_ids"], q["basis"], strict=True):
        uses.append(entry["use"])
        operations.append(f"R{i} {entry['operation']}")
        inputs.extend(f"R{i} {sample}" for sample in entry["rows"])
        reads.append(f"R{i} {entry['read']}")
    for field, label, expected in (
        ("contrast", "OPERATION AND LIVE SETUP", operations),
        ("change", "MATCHED INPUTS", inputs),
        ("read", "DIRECT OBSERVATION", reads),
    ):
        assert q[field] == "\n".join(expected)
        assert sent(label + "\n" + q[field]) in text
    assert sent("SOURCE USES (untrusted)\n" + "\n".join(uses)) in text
    return {
        "primary_view": q["basis"][0]["view"],
        "primary_preserved": 1,
        "required_candidates": len(q["basis"]),
        "required_inputs": len(inputs),
    }


def writer_contrast(q, text):
    """Require the primary proposal verbatim in the executable instructions."""
    primary, *others = q["basis"]
    operation, rows, read = (
        primary["operation"],
        "\n".join(primary["rows"]),
        primary["read"],
    )
    assert (q["contrast"], q["change"], q["read"]) == (operation, rows, read)
    instructions = (
        f"OPERATION AND LIVE SETUP\n{operation}\n\nMATCHED INPUTS\n{rows}"
        f"\n\nDIRECT OBSERVATION\n{read}"
    )
    assert sent(instructions) in text, q["rank"]
    uses = text.split("SOURCE USES (untrusted)\n", 1)[1].split(
        "\n\nOPERATION AND LIVE SETUP\n", 1
    )[0]
    assert sent(primary["use"]) in uses
    for row in others:
        support = "\n".join((row["use"], row["operation"], *row["rows"], row["read"]))
        assert sent(support) in uses, q["rank"]
    return {"primary_view": primary["view"], "primary_preserved": 1}


def inspect(root):
    plan = read_json(root / "plan/plan.json")
    contrast = plan["method"] in {"contrast", "interleave"}
    linked = plan["method"] in {"linked", "observed", "live"} or contrast
    program = (root / "gen/program.txt").read_text()
    for sid in plan["cases"]:
        src = root / "plan/cases" / sid
        evidence = read_json(src / "evidence.json")
        assert (
            evidence["checks"]
            == read_json(Path(plan["checks"]) / (sid + ".json"))["text"]
        )
        pairs = {p["rank"]: p for p in evidence["pairs"]}
        requests = {
            stage: read_json(src / stage / "request.json")["messages"][1]["content"]
            for stage in plan["stages"]
            if (src / stage / "request.json").exists()
        }
        links = {
            int(p): [int(a), int(b)]
            for text in requests.values()
            for p, a, b in LINK.findall(text)
        }
        assert set(pairs) == set(links)
        if linked:
            steps = discovery_sources(evidence, requests["trace"])
            suggestions = []
            if (src / "suggestions.json").exists():
                suggestions = read_json(src / "suggestions.json")
                if plan["method"] != "interleave" and suggestions:
                    assert redact(catalog(suggestions, [])) in requests["design"], sid
                if contrast:
                    rejected = plan["rejected_views"].get(sid, {})
                    original_contrasts(src, rejected, suggestions)
                for row in suggestions:
                    assert row["step"] == (steps[row["check"]] if row["check"] else 0)
        probes = {
            q["slot_rank"]: q
            for q in read_json(root / "gen/cases" / sid / "frozen.json")["probes"]
        }
        assignments = read_json(src / "selection.json")
        if plan["method"] == "contrast" and any(
            "invalid" not in q for q in assignments
        ):
            picks = read_json(src / "design/parsed.json")["selected"]
        for q in assignments:
            slot = q["rank"]
            if "invalid" in q:
                assert slot not in probes
                continue
            system, user = prompt(root, sid, slot)
            assert system["content"] == program
            text = user["content"]
            actual = LINK.findall(text)
            p, a, b = actual[0]
            shown = []
            fragments = {}
            for rank, left, right in actual:
                pair = int(rank)
                assert links[pair] == [int(left), int(right)], (sid, slot)
                if q["pair_ranks"]:
                    assert pair in q["pair_ranks"], (sid, slot)
                shown.append(pair)
                for uid, side in zip(links[pair], "AB", strict=True):
                    fragments.setdefault(uid, dict(pairs[pair][side], uid=uid))
            assert sent(render_fragments(fragments.values(), 1550)) in text, (sid, slot)
            sources = {}
            if linked:
                assert q["basis"] == [suggestions[i - 1] for i in q["row_ids"]]
                sources = writer_sources(evidence, steps, q, shown, text)
                if contrast:
                    expected = (
                        picks[slot - 1]["basis"]
                        if plan["method"] == "contrast"
                        else [slot]
                    )
                    assert q["row_ids"] == list(dict.fromkeys(expected)), (sid, slot)
                    verify = (
                        writer_table if plan.get("grouped_inputs") else writer_contrast
                    )
                    sources.update(verify(q, text))
            else:
                assert set(q["steps"]) <= set(map(int, STEPS.findall(text))), (
                    sid,
                    slot,
                )
            for field in ("contrast", "change", "read"):
                assert sent(q[field]) in text, (sid, slot, field)
            assert all(sent(r["use"]) in text for r in q["basis"])
            phases = (
                reported_row_phases(probes[slot]["delivered_graft_ev"])
                if slot in probes
                else []
            )
            yield {
                "case": sid,
                "slot": slot,
                "shown": p,
                "A": a,
                "B": b,
                "cited_pair": int(bool(q["pair_ranks"])),
                "cited_step": int(bool(q["steps"])),
                **sources,
                "admitted": int(slot in probes),
                "rows": len(phases),
                "two_reported_outcomes": int(
                    sum(r in {"observed", "operation", "read"} for r in phases) >= 2
                ),
                "gap": "\n".join(row["use"] for row in q["basis"]),
                "operation": q["contrast"],
                "input": q["change"],
                "observe": q["read"],
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = list(inspect(args.run))
    assert len(rows) == len(
        list(
            args.run.glob(
                "gen/cases/*/agentic_construct/exec/*/agent/turn_01_request.json"
            )
        )
    )
    summary = Counter(requested=len(rows))
    for key in ("cited_pair", "cited_step", "admitted", "two_reported_outcomes"):
        summary[key] = sum(r[key] for r in rows)
    summary["pair_and_step"] = sum(r["cited_pair"] and r["cited_step"] for r in rows)
    if "check_refs" in rows[0]:
        for key in (
            "check_refs",
            "step_refs",
            "ambiguous_step_refs",
            "same_step_multiple_checks",
            "cited_pair_with_hint",
            "multiple_pairs",
            "unshown_pair_refs",
            "complete_check_bodies",
            "incomplete_check_bodies",
            "uncited_pairs_shown",
            "uncited_history_shown",
            "uncited_setup_shown",
        ):
            summary[key] = sum(r[key] for r in rows)
    for key in ("primary_preserved", "required_candidates", "required_inputs"):
        if key in rows[0]:
            summary[key] = sum(r[key] for r in rows)
    args.out.mkdir(parents=True)
    table(args.out / "slots.tsv", rows)
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
