"""Inspect the frozen 37 deliveries. No calls to the model or a test runner."""

import argparse
import csv
import re
from collections import Counter
from pathlib import Path

from eviweave.anchored_transfer import fixed_change
from eviweave.artifacts import read_json, write_json
from eviweave.context_material import _locations, project
from eviweave.usage_projection import _excerpt
from experiments.behavioral_masking.construct_cross_20261213.inputs import ARCHIVE
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    RESULTS_BM,
    sources,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

RUN = {k: RESULTS_BM / f"20261213_construct_cross_{k}_r01" for k in "abc"}
LIVE = RESULTS_BM / "20261213_construct_live_r01"
NOTES = Path("research/construct_gap_audit_20261213/cases")


def rows(path):
    with path.open() as fp:
        return list(csv.DictReader(fp, delimiter="\t"))


def link_kind(matches):
    if not matches:
        return "unaligned"
    (match,) = matches
    rel = match["relation"]
    if match["origin"] != "same_operation_and_source_connections":
        return match["origin"]
    if rel["source_frames"]:
        return "graft"
    if rel["source_relations"]:
        return "source_link"
    return "context"


def elided(code, line):
    excerpt = _excerpt(code, 3200)
    if excerpt == code:
        return False
    head, tail = excerpt.split("\n[... excerpt omitted ...]\n")
    return (
        len(head.splitlines()) < line <= len(code.splitlines()) - len(tail.splitlines())
    )


def inspect_pairs(sid, old):
    e = read_json(RUN["b"] / f"plan/cases/{sid}/evidence.json")
    c = read_json(RUN["c"] / f"plan/cases/{sid}/evidence.json")
    prompts = [
        read_json(RUN[arm] / f"plan/cases/{sid}/design/request.json")["messages"][1][
            "content"
        ]
        for arm in "bc"
    ]
    archive = read_json(ARCHIVE / f"cases/{sid}.json")
    views = read_json(ARCHIVE / f"directed/{sid}.json") if archive["programs"] else {}
    records = list(sources(sid, e["pairs"], align_carriers=True))
    live = read_json(LIVE / f"plan/cases/{sid}/evidence.json")
    links = project(records, archive, views)
    if {str(k): v for k, v in links.items()} != e["relations"] or e["relations"] != c[
        "relations"
    ]:
        raise ValueError(f"Projected material differs for {sid}")
    for rank, doc, pick, _, matches in records:
        native = old[sid, str(rank)]
        if pick["complete_identity"] != native["identity"]:
            raise ValueError(f"Wrong upstream identity for {sid} P{rank}")
        key = str(rank)
        restricted = "input_scope" in doc
        kind = "restricted" if restricted else link_kind(matches)
        fixed = "" if restricted else fixed_change(doc, matches)
        if live["changes"].get(key, "") != fixed:
            raise ValueError(f"Live edit differs for {sid} P{key}")
        item = archive["pairs"][key]
        view = views.get(key)
        direct = 0
        if view:
            direct = sum(
                line.startswith("Host P")
                for line in _locations(rank, doc, item, archive["programs"], view)
            )
        body = links.get(rank, "")
        if body and any(redact(body) not in prompt for prompt in prompts):
            raise ValueError(f"Link not shown for {sid} P{rank}")
        original = [s for s in body.splitlines() if s.startswith("Host P")]
        shown = [s for s in original if s == redact(s)]
        arg = [s for s in shown if re.search(r" differs in [^|]*\barg\d+", s)]
        locs = re.findall(rf"\bP{rank}\.([AB]) L(\d+)\b", redact(body))
        omitted = sum(elided(doc[side]["text"], int(num)) for side, num in locs)
        frames = sum(
            len(m["relation"]["source_frames"])
            for m in matches
            if m["origin"] == "same_operation_and_source_connections" and not restricted
        )
        yield {
            "case": sid,
            "pair": rank,
            "native": native["origin"],
            "match": kind,
            "fixed": int(bool(fixed)),
            "frames": frames,
            "edits_shown": redact(body).count("Recorded edit in "),
            "directions_pre_budget": direct,
            "host_lines": len(original),
            "sent_host_lines": len(shown),
            "with_may_feed": sum(" may feed " in s for s in shown),
            "with_arg": len(arg),
            "with_arg_and_read": sum(" may feed " in s for s in arg),
            "with_arg_and_host_read": sum(
                " may feed " in s.split(" <- donor ")[0] for s in arg
            ),
            "only_arg": sum(
                bool(re.search(r" differs in arg\d+(?:\s*\||$)", s)) for s in arg
            ),
            "with_arg_only_and_read": sum(
                bool(re.search(r" differs in arg\d+(?:\s*\||$)", s))
                and " may feed " in s
                for s in arg
            ),
            "addresses": len(locs),
            "address_in_cut": omitted,
            "cut_sides": sum(len(doc[k]["text"]) > 3200 for k in "AB"),
            "link_lines_hidden": sum(redact(s) != s for s in body.splitlines()),
        }


def inspect_plan(sid, arm, folder):
    response = read_json(folder / "design/response.json")
    thought = response["choices"][0]["message"]["reasoning_content"]
    plans = [r for r in read_json(folder / "selection.json") if "invalid" not in r]
    picked = read_json(folder / "design/parsed.json")["selected"]
    records = [picked[p["rank"] - 1] for p in plans]
    blocks = read_json(folder / "evidence.json")["check_blocks"]
    only_read = {
        k
        for k, line in enumerate(blocks, 1)
        if "file read only]" in line.splitlines()[0]
    }
    return {
        "arm": arm,
        "case": sid,
        "trace_chars": len(thought),
        "reasoning_tokens": response["usage"]["completion_tokens_details"][
            "reasoning_tokens"
        ],
        "another_p": len(re.findall(r"\banother P\b", thought, flags=re.IGNORECASE)),
        "same_p": len(re.findall(r"\bsame P\b", thought, flags=re.IGNORECASE)),
        "mentions_static": len(re.findall(r"\bstatic\b", thought, flags=re.IGNORECASE)),
        "mentions_borrow": len(re.findall(r"\bborrow\b", thought, flags=re.IGNORECASE)),
        "plans": len(plans),
        "cross_pair": sum(len(x["pair_ranks"]) > 1 for x in plans),
        "self_only": sum(set(x["borrow"]) == {x["anchor"]} for x in records),
        "empty_borrow": sum(not x["borrow"] for x in records),
        "history_cited": sum(bool(x["checks"]) for x in plans),
        "blocks": len(blocks),
        "file_read_only_blocks": len(only_read),
        "cites_file_read_only": sum(
            bool(only_read.intersection(x["checks"])) for x in plans
        ),
        "all_citations_file_read_only": sum(
            bool(x["checks"]) and only_read.issuperset(x["checks"]) for x in plans
        ),
    }


def inspect_focus(note, scores, slots):
    sid, arm, slot = note["case"], note["arm"], int(note["slot"])
    root = RUN[arm]
    fs = root / f"plan/cases/{sid}"
    msg = read_json(fs / "design/response.json")["choices"][0]["message"][
        "reasoning_content"
    ]
    start, stop = map(int, note["span"].split("-"))
    focus = read_json(fs / "selection.json")[slot - 1]
    if not 0 <= start < stop <= len(msg) or focus["rank"] != slot:
        raise ValueError(f"Trace or slot out of bounds for {sid}")
    score = scores[arm, sid]
    if (note["stage"] == "已命中") != (score["judgment"] == "direct") or (
        note["stage"] == "未知"
    ) != (score["judgment"] == "unknown"):
        raise ValueError(f"Judgment differs for {sid}")
    if arm == "c" and scores["b", sid]["judgment"] != "direct":
        raise ValueError(f"Expected to audit B first for {sid}")
    prog = root / f"gen/cases/{sid}/agentic_construct/exec/slot_{slot:02d}/agent"
    writer = read_json(prog / "turn_01_response.json")["choices"][0]["message"]
    rank = int(slots[arm, sid, slot]["construct_rank"])
    observation = root / f"eval/cases/{sid}/{rank:02d}/observation.json"
    if read_json(observation)["exec_dir"].split("/")[0] != f"slot_{slot:02d}":
        raise ValueError(f"Replay not from {sid} slot {slot}")
    return {
        **note,
        **{k: scores[k, sid]["judgment"] for k in ("a", "b", "c", "live")},
        "task_mechanism": score["mechanism"],
        "task_comparison": score["comparison"],
        "selected_pairs": ",".join(map(str, focus["pair_ranks"])),
        "writer_trace_chars": len(writer["reasoning_content"] or ""),
        "plan": str(fs / "design/parsed.json"),
        "request": str(fs / "design/request.json"),
        "analysis_file": str(fs / "design/response.json"),
        "writer": str(prog / "turn_01_response.json"),
        "observations": str(observation),
    }


def main(out):
    labels = [r for p in sorted(NOTES.glob("?.tsv")) for r in rows(p)]
    old = {
        (s["case"], s["rank"]): s
        for s in rows(RESULTS_BM / "20261213_top10_combinations_r01/native.tsv")
    }
    scores = {
        (a, r["case"]): r
        for a, path in {**RUN, "live": LIVE}.items()
        for r in rows(path / "score/evidence.tsv")
    }
    slots = {
        (a, r["case"], int(r["slot_rank"])): r
        for a, path in RUN.items()
        for r in rows(path / "score/slots.tsv")
    }
    cases = sorted(sid for a, sid in scores if a == "b")
    if sorted(r["case"] for r in labels) != cases:
        raise ValueError("Missing or repeated case")
    pairs, plans, subjects = [], [], []
    snippets = set()
    for sid in cases:
        for arm, path in RUN.items():
            f = path / f"plan/cases/{sid}"
            plans.append(inspect_plan(sid, arm, f))
        base = RUN["b"] / f"plan/cases/{sid}"
        for p in read_json(base / "evidence.json")["pairs"]:
            for side in "AB":
                s = p[side]
                snippets.add((sid, s["kind"], s["name"], s["path"], s["text"]))
        pairs.extend(inspect_pairs(sid, old))
    for note in sorted(labels, key=lambda r: r["case"]):
        subjects.append(inspect_focus(note, scores, slots))
    summary = {
        "cases": len(cases),
        "pairs": len(pairs),
        "distinct_fragments": len(snippets),
        "cut_fragments": sum(len(s[-1]) > 3200 for s in snippets),
        "cases_with_cut": len({s[0] for s in snippets if len(s[-1]) > 3200}),
        "native": Counter(p["native"] for p in pairs),
        "matches": Counter(p["match"] for p in pairs),
        "projection": {},
        "prompt": {},
        "focus": Counter(s["stage"] for s in subjects),
        "needed_by_arm": {
            arm: Counter(s["focus"] for s in subjects if s["arm"] == arm)
            for arm in "bc"
        },
    }
    for k in list(pairs[0])[4:]:
        selected = [p for p in pairs if p[k]]
        summary["projection"][k] = {
            "n": sum(p[k] for p in pairs),
            "pairs": len(selected),
            "cases": len({p["case"] for p in selected}),
        }
    for arm in RUN:
        group = [r for r in plans if r["arm"] == arm]
        summary["prompt"][arm] = {
            k: {"n": sum(p[k] for p in group), "cases": sum(bool(p[k]) for p in group)}
            for k in list(plans[0])[2:]
        }
    out.mkdir(parents=True)
    table(out / "pairs.tsv", pairs)
    table(out / "plans.tsv", plans)
    table(out / "cases.tsv", subjects)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    main(parser.parse_args().out)
