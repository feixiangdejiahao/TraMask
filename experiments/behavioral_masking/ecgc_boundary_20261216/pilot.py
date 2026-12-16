"""Attach binding results, usage, and original target operands to each frozen online answer."""

from pathlib import Path
import sys

from eviweave.artifacts import read_json as read
from eviweave.path_selection import Uses, syntax_key
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs

source, dest = map(Path, sys.argv[1:])
dest.mkdir()
sample = {keys[0] for keys in read(source / "sample.json").values()}
counts = read(source / "huawei/summary.json")
assert set(counts) == sample
details = []
summary = []
for k, n in counts.items():
    dirs = [
        source / wave / k
        for wave in ("first", "second", "serial")
        if (source / wave / k / "request.json").exists()
    ]
    assert len({d.joinpath("request.json").read_bytes() for d in dirs}) == 1
    final = dirs[-1]
    req = read(final / "request.json")
    assert (
        req["model"] == "huawei/deepseek-v4.1-flash-1017"
        and "reasoning_effort" not in req
        and "thinking" not in req
    )
    usage = read(final / "usage.json")["usage"]
    calls = [read(d / "http.json") for d in dirs]
    answers = read(final / "parsed.json")["selected"]
    selected = read(source / "huawei" / k / "choices.json")
    assert (
        len(answers) == len(selected) == n["n"] <= 10
        and all(c["status"] == 429 for c in calls[:-1])
        and calls[-1]["status"] == 200
    )
    accepted = {v["variant"]: v["rank"] for v in selected if "invalid" not in v}
    rejected = iter(v["invalid"] for v in selected if "invalid" in v)
    args, _, observed = inputs(k, True)
    index = Uses(*args[:5], observed, syntax_key=syntax_key)
    for i, answer in enumerate(answers, 1):
        host, num = answer["target"].split(".")
        role = answer["role"]
        slot = accepted.get(answer["variant"])
        details.append(
            dict(
                key=k,
                proposal=i,
                target=answer["target"],
                source=answer["source"],
                role=role,
                rank=slot,
                invalid="" if slot else next(rejected),
                original=index.operands((host, int(num) - 1)).get(role),
                copied=answer["delta"]["before"],
                proposed=answer["delta"]["after"],
            )
        )
    assert next(rejected, None) is None
    summary.append(
        dict(
            key=k,
            http=[s["status"] for s in calls],
            seconds=calls[-1]["seconds"],
            raw=len(answers),
            valid=len(accepted),
            invalid=n["invalid"],
            prompt=usage["prompt_tokens"],
            reasoning=usage["completion_tokens_details"]["reasoning_tokens"],
            total=usage["total_tokens"],
        )
    )
save(dest / "usage.tsv", summary)
save(dest / "binding.tsv", details)
