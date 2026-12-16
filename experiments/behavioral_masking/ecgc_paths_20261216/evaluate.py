"""Unblind native tests only after checking the actual delivered writer request."""

import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from eviweave.combination_guidance import writer_input
from eviweave.probe import detect_slot_runner
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.report import measured
from experiments.behavioral_masking.ecgc_order_20261216.evaluate import (
    accounting,
    stats,
)
from experiments.behavioral_masking.ecgc_order_20261216.packets import mask
from experiments.behavioral_masking.ecgc_paths_20261216.packets import cases
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def http_records(prefix):
    attempts = defaultdict(list)
    for arm in ("binding", "bounds", "writers"):
        for wave in sorted(prefix.parent.glob(prefix.name + "_" + arm + "_r*")):
            for path in sorted(wave.glob("**/http.json")):
                parent = path.parent
                key = (arm, str(parent.relative_to(wave)))
                attempts[key].append(parent)
    http = []
    counts = defaultdict(Counter)
    for (arm, slot), dirs in sorted(attempts.items()):
        q = read(dirs[0] / "request.json")
        for i, d in enumerate(dirs, 1):
            receipt = read(d / "http.json")
            status = receipt["status"]
            assert status == (200 if i == len(dirs) else 429)
            assert q == read(d / "request.json")
            counts[arm][str(status)] += 1
            usage = accounting(d) if status == 200 else Counter()
            counts[arm] += usage
            http.append(
                {
                    "group": arm,
                    "slot": slot,
                    "attempt": i,
                    "status": status,
                    "seconds": receipt["seconds"],
                    "reasoning": usage["reasoning"],
                    "total": usage["total"],
                    "path": str(d),
                }
            )
    return http, counts


def analyze(prefix, domain, out, *label_paths):
    out.mkdir()
    labels = {r["id"]: r for path in label_paths for r in read_rows(path)}
    waves = sorted(prefix.parent.glob(prefix.name + "_writers_r*"))
    plans = sorted(prefix.parent.glob(prefix.name + "_authors_r*"))
    work = list(cases(waves, plans))
    assert len(work) == sum(
        len(read(p / k)) for p in plans for k in ("pending.json", "reused.json")
    )
    slots = load_delivered_only_context(sorted({j["sid"] for j, _, _, _ in work}))
    rows = []
    for job, d, row, reused in work:
        sid = job["sid"]
        label = mask(job["group"], job["row"])
        result = measured(row, d.parents[2], labels.pop(label))
        slot = slots[sid]["__delivered_slot__"]
        destination = slot["files"][0]["destination"]
        runner = detect_slot_runner(destination, slot["command"])
        request = read(d / "request.json")
        matches = []
        for c in read(domain / sid / "choices.json"):
            if "invalid" in c:
                continue
            system, text = writer_input(
                read(domain / sid / "uses.json"), c, destination, runner
            )
            if [m["content"] for m in request["messages"]] == [system, redact(text)]:
                matches.append(c["rank"])
        (rank,) = matches
        assert rank <= 10
        accounting(d)
        rows.append(
            dict(
                case=sid,
                repeat=row["rep"],
                rank=rank,
                executed_rank=row["rank"],
                id=label,
                history=int(reused),
                **result,
                directory=str(d),
            )
        )
    assert not labels
    rows.sort(key=lambda r: (r["case"], r["repeat"]))
    http, cost = http_records(prefix)
    save(out / "authors.tsv", rows)
    save(out / "http.tsv", http)
    summary = {
        "all": stats(rows),
        "new": stats([r for r in rows if not r["history"]]),
        "http": cost,
    }
    write(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    analyze(*map(Path, sys.argv[1:]))
