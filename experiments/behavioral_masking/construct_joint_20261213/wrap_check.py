"""Apply the generation checks to archived final submissions, including failed D0 runs."""

import argparse
import csv
from pathlib import Path

from eviweave.agent_tools import parse_json_reply
from eviweave.artifacts import read_json, write_json
from eviweave.probe import wrap_stage3_atomic_test


def inspect(root):
    checked = 0
    rejected = []
    with (root / "score/slots.tsv").open() as file:
        for row in csv.DictReader(file, delimiter="\t"):
            if row["attempts"] == "0":
                continue
            record = Path(row["record"])
            context = read_json(record)
            (attempt,) = context["probe_attempts"]
            directory = record.parent / "exec" / attempt["exec_dir"]
            native = read_json(directory / "native_delivered/plan.json")
            reply = record.parent / "agent" / f"turn_{context['turns']:02d}_response.json"
            calls = read_json(reply)["choices"][0]["message"]["tool_calls"]
            call = next(c["function"] for c in calls if c["function"]["name"] == "run_probe_test")
            spec = parse_json_reply(call["arguments"])
            assert row["candidate_id"].endswith("_" + spec["test_id"])
            wrapped = wrap_stage3_atomic_test(
                spec, slot_dest=native["files"][0]["destination"],
                slot_cmd=native["command"], check_submission=True,
            )
            checked += 1
            if wrapped["ok"]:
                assert wrapped["code"] == (directory / "probe_run.txt").read_text()
            else:
                rejected.append({
                    "case": row["case"], "slot": int(row["slot_rank"]),
                    "original_status": row["align_status"], "reason": wrapped["reason"],
                    "response": str(reply), "execution": str(directory / "native_delivered"),
                })
    assert checked == read_json(root / "score/budget.json")["native_attempts"]
    return {"checked": checked, "rejected": rejected}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    summary = {root.name: inspect(root) for root in args.runs}
    args.out.mkdir(parents=True)
    write_json(args.out / "summary.json", summary)
