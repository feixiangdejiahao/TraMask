"""Reproject frozen choices without running any planners, writers or programs."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.experiment_input import pair_context, pair_writer_evidence
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import LINK, sent


def project(run):
    old = {(r["case"], int(r["slot"])): r for r in read_rows(run / "audit/slots.tsv")}
    for sid in read_json(run / "plan/plan.json")["cases"]:
        src = run / "plan/cases" / sid
        evidence = pair_writer_evidence(read_json(src / "evidence.json"))
        request = read_json(src / "trace/request.json")["messages"][1]["content"]
        links = {int(p): (a, b) for p, a, b in LINK.findall(request)}
        for q in read_json(src / "selection.json"):
            if "invalid" in q:
                continue
            slot = q["rank"]
            before = old.pop((sid, slot))
            question = "\n".join(q[k] for k in ("contrast", "change", "read"))
            _, examples, history, _ = pair_context(q, question, evidence)
            shown = LINK.findall(examples)
            assert all(links[int(p)] == (a, b) for p, a, b in shown)
            pairs = list(dict.fromkeys(r["pair"] for r in q["basis"] if r["pair"]))
            assert [int(p) for p, _, _ in shown] == (pairs or [int(before["shown"])])
            checks = list(dict.fromkeys(r["check"] for r in q["basis"] if r["check"]))
            for i in checks:
                header, _, body = evidence["check_blocks"][i - 1].partition("\n")
                assert sent(f"{header[:-1]}, C{i}]\n{body}") in sent(history)
            yield {
                "case": sid,
                "slot": slot,
                "cited_pairs": len(pairs),
                "previously_missing_pairs": int(before["unshown_pair_refs"]),
                "complete_blocks": len(checks),
                "previously_incomplete_blocks": int(before["incomplete_check_bodies"]),
                "shown": " ".join(f"P{p}" for p, _, _ in shown),
                "checks": " ".join(f"C{i}" for i in checks),
            }
    assert not old


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = list(project(args.run))
    counts = {
        k: sum(r[k] for r in rows)
        for k in (
            "cited_pairs",
            "previously_missing_pairs",
            "complete_blocks",
            "previously_incomplete_blocks",
        )
    }
    args.out.mkdir(parents=True)
    table(args.out / "slots.tsv", rows)
    write_json(args.out / "summary.json", dict(reprojected=len(rows), **counts))


if __name__ == "__main__":
    main()
