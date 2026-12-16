"""Rebuild path projections and check historical model responses against their own inputs."""

import csv
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.observation_frontier import delegation, frontier, rendered_reads
from eviweave.observation_gaps import HOSTS
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.observation_gaps import (
    TRANSFER,
    transfer_input,
)
from experiments.behavioral_masking.ecgc_20261215.selection import _hypothesis
from experiments.behavioral_masking.ecgc_20261215.transcript import (
    ACCEPTANCE,
    bind,
    message,
)
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data

ROOT = Path("results/behavioral_masking")
FLOW = ROOT / "20261215_ecgc_flow_input_r01"
INDEX = ROOT / "20261215_ecgc_flow_index_r04"
PROFILE = ROOT / "20261215_ecgc_inspect_profile_r01"
PANEL = ROOT / "20261215_ecgc_panel_r07"


def check(job):
    out, sid = job
    pool, ws, index, bindings, _, _ = data(FLOW, sid)
    runs = {index.ids[k]: v for k, v in read(PROFILE / sid / "runs.json").items()}
    baseline = message(pool["issue"], ws)
    before = perf_counter()
    rows = frontier(index, rendered_reads(index, runs))
    elapsed = perf_counter() - before
    bridges = list(delegation(index))
    prompt = redact(transfer_input(pool["issue"], ws, index, bindings, runs))
    old = read(INDEX / sid / "request.json")
    reps = read(PROFILE / sid / "program.json")
    summary = dict(
        hosts=sum(
            label.startswith("U") and u["kind"] in HOSTS
            for label, u in index.uses.items()
        ),
        paths_shown=len(rows),
        state_shown=sum("-state?>" in r for r in rows),
        cut=sum("…" in r for r in rows),
        bridges=len(bridges),
        bindings=len(bindings),
        default=sum("default" in b for b in bindings),
        program_variants_in_prompt=sum(r["variant"] in prompt for r in reps),
        program_hosts_in_paths=sum(
            any(line.startswith(r["host"] + " ") for line in rows) for r in reps
        ),
        program_pair_in_paths=sum(
            all(
                any(line.startswith(label + " ") for line in rows)
                for label in [r["host"], r["donor"]]
            )
            for r in reps
        ),
        program_at_in_paths=sum(
            any(
                line.startswith(r["host"] + " ")
                and index.call((r["host"], r["path"]["at"]["call"])) in line
                for line in rows
            )
            for r in reps
        ),
        seconds=round(elapsed, 5),
        same=old == dict(system=TRANSFER, prompt=prompt),
        prompt_sha256=sha256(baseline.encode()).hexdigest(),
    )
    save(out / sid / "bridges.json", bridges)
    responses = {}
    for name, root in [
        ("default", "semantic_r03"),
        ("contract", "flow_contract_r01"),
        ("transfer", "flow_transfer_r01"),
    ]:
        case = ROOT / ("20261215_ecgc_" + root) / sid
        if not (case / "response.json").exists():
            continue
        req = read(case / "request.json")
        assert (
            req["model"] == "huawei/deepseek-v4.1-flash-1017"
            and "reasoning_effort" not in req
        )
        res = read(case / "response.json")
        metrics = Counter(
            responses=1,
            reasoning=res["usage"]["completion_tokens_details"]["reasoning_tokens"],
        )
        if name == "default":
            assert req["messages"][0]["content"] == ACCEPTANCE
            original = read(PANEL / sid / "workspace.json")
        else:
            original = read(FLOW / sid / "workspace.json")
            assert [(v["label"], v["text"], v["path"]) for v in original["uses"]] == [
                (v["label"], v["text"], v["path"]) for v in ws["uses"]
            ]
            actual = read(
                (INDEX if name == "transfer" else FLOW) / sid / "request.json"
            )
            assert [m["content"] for m in req["messages"]] == [
                actual["system"],
                actual["prompt"],
            ]
        c = res["choices"][0]
        metrics[c["finish_reason"]] += 1
        responses[name] = metrics
        if c["finish_reason"] != "stop":
            continue
        proposal = bind(original, read(case / "parsed.json"))
        metrics["rows"] = len(proposal)
        for r in proposal:
            if "invalid" in r:
                metrics["invalid"] += 1
                continue
            metrics["bound_labels"] += 1
            metrics["two_quotes"] += bool(r.get("target") and r.get("source"))
            if name == "default":
                assert not r.get("target") and not r.get("source")
                continue
            metrics["eligible"] += index.uses[r["host"]]["kind"] in HOSTS
            e, info = _hypothesis(index, r)
            metrics["both_spans"] += all(
                x is not None for x in info["citations"].values()
            )
            metrics["host_span"] += info["citations"]["target"] is not None
            metrics["host_call"] += e.at[1] is not None
            metrics["both_calls"] += e.at[1] is not None and e.donor[1] is not None
            metrics["D_donor"] += r["donor"].startswith("D")
            metrics["specific_slot"] += e.slot not in ("unresolved", "invocation")
            metrics["links"] += bool(index.links(e))
    return sid, dict(stats=summary, responses=responses)


def external(folder):
    ext = read(folder / "summary.json")
    with (ROOT / "20261215_ecgc_all_report_r01" / "deliveries.tsv").open() as f:
        labels = {
            r["key"]: r
            for r in csv.DictReader(f, delimiter="\t")
            if r["status"] != "metadata"
        }
    assert labels.keys() == ext.keys()
    groups = defaultdict(Counter)
    for key, a in ext.items():
        row = labels[key]
        groupset = ["all", row["model"], row["outcome"]]
        if row["criterion_status"] == "clear":
            groupset += ["clear", row["model"] + " clear"]
        for group in groupset:
            groups[group].update(
                deliveries=1,
                with_paths=bool(a["links"]),
                with_multi=bool(a["multi"]),
                with_state=bool(a["state"]),
                with_edits=bool(a["choices"]),
                outputs=a["choices"],
                with_exit=bool(a["chosen_exits"]),
            )
    return groups


if __name__ == "__main__":
    out, ext = map(Path, sys.argv[1:])
    out.mkdir()
    save(out / "external.json", external(ext))
    with ProcessPoolExecutor(8) as jobs:
        records = dict(
            jobs.map(check, [(out, s) for s in read(FLOW / "inputs.json")["cases"]])
        )
    save(out / "delivery.json", records)
    stats = Counter()
    responses = defaultdict(Counter)
    for s, d in records.items():
        stats.update({k: v for k, v in d["stats"].items() if k != "prompt_sha256"})
        for name, c in d["responses"].items():
            responses[name].update(c)
    save(out / "summary.json", dict(stats=stats, responses=responses))
    print(stats, dict(responses))
