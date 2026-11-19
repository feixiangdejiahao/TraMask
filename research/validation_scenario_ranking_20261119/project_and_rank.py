"""Build scenario records and rank a frozen cohort without evaluation labels."""

import argparse
import gzip
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from collect_pairs import read

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from eviweave.anchors import _parser
from eviweave.callback_setup_replay import _runner_args, runner_setup_outcomes
from eviweave.directed_index import _grammar
from eviweave.input_context_selection import (
    context_frame_offers,
    project_context_inputs,
)
from eviweave.material_behavior import original_coordinates
from eviweave.program_ranking import public_guidance
from eviweave.program_search import analyze_programs
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources
from eviweave.validation_scenarios import (
    ScenarioIndex,
    file_input_edit,
    order_by_coverage,
    reference_edits,
)


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def straight_line_occurrence(program, occurrence, tree):
    # We have a named pass for this test body. Only count an explicit,
    # straight-line operation and a result use in that body.
    boundaries = {"if_statement", "ternary_expression", "switch_statement", "for_statement",
                  "for_in_statement", "while_statement", "do_statement", "try_statement",
                  "binary_expression"}
    spans = [occurrence["range"], *(o["range"] for o in occurrence["observations"]
                                   if o["range"] is not None)]
    first, last = program["body_range"]
    scopes = set()
    for start, end in spans:
        mapped = original_coordinates(program["ranges"], (start, end))
        if mapped["status"] != "one_original_interval":
            return False
        left, right = mapped["source_ranges"][0]
        if not first <= left < right <= last:
            return False
        node = tree.root_node.descendant_for_byte_range(start, end - 1)
        while node is not None:
            if node.type in boundaries and (node.type != "binary_expression"
                                            or node.child_by_field_name("operator") is None
                                            or node.child_by_field_name("operator").type in {"&&", "||", "??"}):
                return False
            if node.type in {"function_expression", "arrow_function", "function_declaration"}:
                scopes.add((node.start_byte, node.end_byte))
                break
            node = node.parent
    return len(scopes) == 1


def confirmed_history(index, executions, replay):
    outcome = runner_setup_outcomes(executions, replay)
    known, tested = set(), set()
    for pos, p in enumerate(index.programs):
        grammar = _grammar(p["path"])
        if p["kind"] != "formal_test" or grammar not in {".ts", ".tsx"}:
            continue
        if not any(_runner_args(executions[ref]["argv"]) is not None for ref in p.get("execution_refs", ())
                   if ref in executions):
            continue
        *suite, name = p["name"].split(" > ")
        if outcome(p, tuple(suite), name, ()) != "observed":
            continue
        tested.add(p["id"])
        tree = _parser(grammar).parse(p["text"].encode())
        for scene, _, occurrence in index.local(pos):
            if straight_line_occurrence(p, occurrence, tree):
                known.add(scene)
    return known, tested


def supplement_edits(portfolio, native, index, programs):
    edits = defaultdict(list)
    reference = portfolio / "independent_references.json"
    if reference.is_file():
        for offer in read(reference):
            donor = programs[index[offer["B"]]]["text"].encode()
            for relation in offer["relations"]:
                edits[offer["A"], offer["B"]].extend(reference_edits(relation, donor))
    consumed = portfolio / "consumed_positions.json"
    if consumed.is_file():
        projected = read(native / "python_consumers.json.gz")["projection"]["programs"]
        hosts = defaultdict(list)
        for operations in projected:
            for api, rows in operations.items():
                for row in rows:
                    if row["receipt"]["program"] in index:
                        hosts[row["receipt"]["program"], api].append(row)
        for offer in read(consumed):
            expected = {(obs["site"]["source"], tuple(obs["site"]["range"]))
                        for obs in offer["observations"]}
            for host in hosts[offer["observer"], offer["api"]]:
                observed = {(obs["call"]["source"], tuple(obs["call"]["range"]))
                            for obs in host["receipt"]["observation_sources"]}
                if not expected or not expected <= observed:
                    continue
                edit = file_input_edit(offer, host)
                if edit is not None:
                    edits[offer["A"], offer["B"]].append(edit)
    sidecar_programs = {program["id"]: pos for pos, program in enumerate(programs)}
    sidecars = {sidecar_programs[row["program"]]: row for row in read(native / "input_sidecars.json.gz")
                if row["program"] in sidecar_programs and row["inputs"]}
    return edits, sidecars


def run(job):
    archive, pairs_dir, output, case = job
    started = perf_counter()
    task = archive / "cohort/cases" / case
    raw = task / "restore/cases" / case
    native = task / "native/cases" / case
    final = task / "portfolio/cases" / case
    views = read(final / "rankings.json")
    offers = {row["complete_identity"]: row for rows in views.values() for row in rows}
    current = [row["complete_identity"] for row in read(final / "choices.json")]
    payload = read(pairs_dir / f"{case}.json.gz")
    assert set(payload) == set(offers), case
    program_map = {}
    for ident, (a, b) in payload.items():
        assert digest({"A": a, "B": b}) == ident
        assert (a["id"], b["id"]) == (offers[ident]["A"], offers[ident]["B"])
        for p in (a, b):
            # A repeated program can carry differing execution attachments.
            # Its parsed closed text and coordinate projection must agree.
            if p["id"] in program_map:
                previous = program_map[p["id"]]
                assert (p["path"], p["ranges"], p["text"]) == (
                    previous["path"], previous["ranges"], previous["text"]), p["id"]
            else:
                program_map[p["id"]] = p
    anchors = {p["A"] for p in offers.values()}
    programs = [dict(p, agent_eligible=p["id"] in anchors) for p in program_map.values()]
    indices = {p["id"]: i for i, p in enumerate(programs)}
    pairs = [{"a": indices[r["A"]], "b": indices[r["B"]]} for r in offers.values()]
    public = read(task / "restore/public_inputs.json")[case]
    sources = read(native / "sources.json.gz") if programs else {}
    submitted = read(raw / "submitted_sources.json")
    guidance = public_guidance(public["issue"], public["patch"])
    analyses, relations, _ = analyze_programs(programs)
    task_entries = read(native / "source_task_entries.json.gz")["entries"]
    prepared = prepare_port_sources(programs, analyses, guidance, relation_rows=relations,
                                    task_entries=task_entries)
    projection = project_material_ports(programs, analyses, guidance, prepared=prepared,
                                        fact_port_binding="source")
    extras, sidecars = supplement_edits(final, native, indices, programs)
    grafts, hosts, unrooted = project_context_inputs(projection, sidecars)
    index = ScenarioIndex(programs, grafts, analyses, sources, submitted)
    frames, _ = context_frame_offers(sidecars, hosts, pairs)
    archive_executions = read(raw / "observed_executions.json.gz") if programs else {}
    history, passing = confirmed_history(index, archive_executions, raw / "original_replay")
    prior_syntax = {scene for i, p in enumerate(programs)
                    if p["kind"] in {"formal_test", "repository_test", "direct_script"}
                    for scene, _, _ in index.local(i)}
    provided, compared, details, example = {}, {}, {}, {}
    for pair_index, (ident, offer) in enumerate(offers.items()):
        key = offer["A"], offer["B"]
        a, b = indices[key[0]], indices[key[1]]
        edits = [*index.propose(a, b), *extras[key]]
        for frame in frames.get(pair_index, ()):
            edits.extend(index.from_explicit_frame(a, frame))
        provided[ident] = {edit.after for edit in edits}
        compared[ident] = {(edit.before, edit.after) for edit in edits}
        details[ident] = {"origin": offer["origin"], "scenes": len(provided[ident]),
                          "explanations": dict(Counter(edit.witness[0] for edit in edits)),
                          "already_expressed": len(provided[ident] & prior_syntax),
                          "confirmed_history": len(provided[ident] & history)}
        if edits:
            example[ident] = [asdict(edit) for edit in edits[:2]]
    start_selection = perf_counter()
    ordered = {
        "current": current,
        "context_comparison": order_by_coverage(offers.values(), compared, ()),
        "assembled_all": order_by_coverage(offers.values(), provided, ()),
        "assembled_novel": order_by_coverage(offers.values(), provided, history),
        "assembled_source_baseline": order_by_coverage(offers.values(), provided, prior_syntax),
        "assembled_novel_current_ties": order_by_coverage(offers.values(), provided, history,
                                                         reference_order=current),
        "assembled_novel_unique_B": order_by_coverage(offers.values(), provided, history, distinct_B=True),
    }
    elapsed = perf_counter()
    rec = {"case": case, "details": details, "orders": ordered,
           "scenes": len(set().union(*provided.values())), "history": len(history),
           "named_passes": len(passing), "unrooted_grafts": len(unrooted),
           "projection_seconds": start_selection - started,
           "selection_seconds": elapsed - start_selection}
    with (output / f"{case}.json").open("x") as stream:
        json.dump(rec, stream, indent=2)
    with gzip.open(output / f"{case}.examples.json.gz", "xt", compresslevel=1) as stream:
        json.dump(example, stream, ensure_ascii=False, separators=(",", ":"))
    print(case, rec["scenes"], sum(bool(v["scenes"]) for v in details.values()), len(offers), flush=True)
    return rec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("pairs", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--cases", nargs="+")
    args = parser.parse_args()
    cases = args.cases or sorted(p.name.removesuffix(".json.gz") for p in args.pairs.glob("*.json.gz"))
    args.out.mkdir()
    jobs = [(args.archive, args.pairs, args.out, case) for case in cases]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(run, jobs))


if __name__ == "__main__":
    main()
