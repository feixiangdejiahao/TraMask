"""Remove every specialized contrast. Show only the original generic call evidence."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    PREFIX,
    ROOT,
    old,
)


def prepare(prompt, out):
    raw = read(ROOT / (PREFIX + "panel_r05") / "inputs.json")
    primary = ["S005", "S020", "S042", "S066"]
    names = primary + ["S034", "S043", "S072"]
    cases = {}
    jobs = []
    out.mkdir()
    for sid in names:
        case = raw["cases"][sid]
        text = case["text"]
        if case["offer"]:
            text, cut, offer = text.partition("\n\nG1\n")
            assert cut and offer
            if case["context"]:
                text += "\n\nHOST CONTEXT\n" + case["context"]
        # IDs in the frozen generic anchor table are indexed from zero per use.
        info = []
        for label, call in case["calls"].items():

            def ref(i, side=label[0]):
                return side + str(i + 1)

            assert label == ref(call["call"])
            inputs = [
                f"{k} from {','.join(map(ref, a))}"
                for k, a in call["sources"].items()
                if a
            ]
            if call["previous"] is not None:
                inputs.append("earlier sample " + ref(call["previous"]))
            if call["state"]:
                inputs.append("intervening events " + ",".join(map(ref, call["state"])))
            if inputs:
                info.append(label + " | " + ", ".join(inputs))
        body = (
            text
            + "\n\nPOSSIBLE LOCAL SOURCES (source occurrence IDs, not observed values)\n"
            + "\n".join(info)
        )
        cases[sid] = {
            "text": body,
            "offer": None,
            **{k: case[k] for k in ("author", "calls", "context", "pure")},
        }
        q = read(old("plan") / "requests" / sid / "request.json")
        q["messages"][0]["content"] = prompt.read_text().strip()
        q["messages"][1]["content"] = body
        req = out / sid / "request.json"
        write(req, q)
        jobs.append(
            {
                "group": "coarse",
                "sid": sid,
                "row": None,
                "panel": str(out / "inputs.json"),
                "request": str(req),
            }
        )
    write(
        out / "inputs.json",
        {"cases": cases, "writer": raw["writer"], "primary": primary},
    )
    write(out / "pending.json", jobs)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
