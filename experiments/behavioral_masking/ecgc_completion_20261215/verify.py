"""Check the full from-manifest ranking, the frozen endpoints and the model settings."""

import sys
from collections import Counter
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_completion_20261215.report import folder
from experiments.behavioral_masking.ecgc_guidance_20261215.verify import timing


def check(final, out):
    domain = folder("domain_r03")
    used = folder("replay_r02")
    elapsed = timing(final)
    assert elapsed["n"] == 36
    for sid in read_json(final / "summary.json"):
        decisions = read_json(final / sid / "choices.json")
        assert len(decisions) <= 10
        for r in decisions:
            assert r.pop("candidate") == f"G{r['rank']}"
        assert decisions == read_json(domain / sid / "choices.json"), sid
        received = read_json(final / sid / "uses.json")
        ids = {p["label"]: p["id"] for p in received if not p["label"].startswith("D")}
        assert ids == {
            p["label"]: p["id"] for p in read_json(domain / sid / "uses.json")
        }
    for row in read_json(folder("native_r01") / "plan.json"):
        sid, rank = row["sid"], row["rank"]
        assert read_json(final / sid / "uses.json") == read_json(
            used / sid / "uses.json"
        )
        assert (
            read_json(final / sid / "choices.json")[rank - 1]
            == read_json(used / sid / "choices.json")[rank - 1]
        )
    assert read_json(folder("panel_r02") / "inputs.json") == read_json(
        folder("panel_r05") / "inputs.json"
    )
    counts = {}
    for k in (
        "plan",
        "trial",
        "protocol",
        "semantic",
        "contract",
        "supplement",
        "native",
        "lifecycle",
    ):
        actual = Counter()
        for f in (folder(k + "_r01") / "requests").rglob("request.json"):
            q = read_json(f)
            assert q["model"] == llm.XMCP_FLASH and q["temperature"] == 0
            assert "reasoning_effort" not in q and "thinking" not in q
            status = read_json(f.with_name("http.json"))["status"]
            actual["sent"] += 1
            actual[f"http_{status}"] += 1
            if status == 200:
                usage = read_json(f.with_name("usage.json"))["usage"]
                actual["total"] += usage["total_tokens"]
                actual["reasoning"] += usage["completion_tokens_details"][
                    "reasoning_tokens"
                ]
        if k in ("trial", "protocol", "semantic", "supplement", "native"):
            done = read_json(folder(k + "_r01") / "completed.json")
            assert actual["sent"] == done["requested"]
            actual["executed"] = done["executed"]
        counts[k] = dict(actual)
    out.mkdir()
    write_json(out / "checks.json", {"profile": elapsed, "counts": counts})


if __name__ == "__main__":
    check(*map(Path, sys.argv[1:]))
