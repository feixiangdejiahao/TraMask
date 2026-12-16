"""Join an offline mechanism review to the exact programs run at each checkpoint."""

import argparse
import csv
from collections import Counter
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_20261215.evaluate import table


def by_sid(path, field="sid"):
    with path.open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    index = {r[field]: r for r in rows}
    assert len(index) == len(rows)
    return index


def verify_code(path, expected):
    for side in ("D0", "D", "R"):
        program = path / side / "probe_run.txt"
        assert sha256(program.read_bytes()).hexdigest() == expected, program


def confirm(frozen, native, report, review, out, projects):
    grades = by_sid(report / "review.tsv")
    requests = by_sid(frozen / "requests.tsv")
    runs = by_sid(native / "summary.tsv", "case")
    findings = by_sid(review)
    assert (
        requests.keys()
        == runs.keys()
        == findings.keys()
        == {s for s, r in grades.items() if r["grade"] == "E"}
    )
    hosts = {read_json(path / "summary.json")["case"]: path for path in projects}
    assert set(hosts) == {
        s for s, r in findings.items() if r["stage"] in {"host", "rebuilt"}
    }
    rows = []
    for sid, req in requests.items():
        k = req["rank"]
        run = runs[sid]
        assert grades[sid]["rank"] == k == run["rank"]
        path = native / sid / ("P" + k) / run["repeat"] / run["arm"]
        assert run["code_sha256"] == req["code_sha256"]
        verify_code(path, req["code_sha256"])
        result = path
        digest = req["code_sha256"]
        if sid in hosts:
            result = hosts[sid]
            host = read_json(result / "summary.json")
            assert host["rank"] == int(k)
            digest = host["code_sha256"]
            verify_code(result, digest)
        if findings[sid]["stage"] != "host":
            assert digest == req["code_sha256"]
        obs = read_json(result / "observation.json")
        # Raw differences are diagnostics. The human review records the target
        # measurement when other fields vary (e.g. timestamps or temp paths).
        transferred = []
        for side in ("D0", "D", "R"):
            assert obs[side]["status"] == "ok"
            pair = obs[side]["event"]["value"]["rows"]
            assert [x["input"] for x in pair] == ["original", "transferred"]
            transferred.append(pair[1])
        rows.append(
            dict(
                **req,
                stage=findings[sid]["stage"],
                default_named=run["named"],
                observation=str(path / "observation.json"),
                project_observation=str(result / "observation.json")
                if sid in hosts
                else "",
                executed=str(result / "D" / "probe_run.txt"),
                executed_sha256=digest,
                transferred_raw_repeat=transferred[0] == transferred[1],
                transferred_raw_diff=transferred[1] != transferred[2],
            )
        )
    out.mkdir()
    table(out / "witnesses.tsv", rows)
    summary = dict(
        frozen=str(frozen),
        native=str(native),
        review=str(review),
        report=str(report),
        projects=[str(x) for x in projects],
        cases=len(rows),
        default_named=sum(x["default_named"] == "True" for x in rows),
        default_credited=len(rows) - len(hosts),
        stages=dict(Counter(r["stage"] for r in rows)),
        code_changes=[
            x["sid"] for x in rows if x["code_sha256"] != x["executed_sha256"]
        ],
        different_raw_repeats=[
            x["sid"] for x in rows if not x["transferred_raw_repeat"]
        ],
        different_raw_reference=sum(x["transferred_raw_diff"] for x in rows),
    )
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("frozen", "native", "report", "review", "out"):
        p.add_argument(key, type=Path)
    p.add_argument("projects", type=Path, nargs="*")
    confirm(**vars(p.parse_args()))
