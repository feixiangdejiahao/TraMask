"""Link one successful static analysis per delivery across prioritize.py batches."""

import argparse
import os
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.llm import MODEL
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from research.v6_host_graft_20261206.case_inputs import ROOT


def request_settings(folder):
    # The final user message varies by case. Keep the actual system prompt and options.
    request = read_json(folder / "request.json")
    if request["model"] != MODEL:
        raise ValueError(f"{folder}: expected {MODEL}")
    request["messages"].pop()
    return request


def assemble(out, batches):
    sources, tokens = {}, {}
    settings = None
    for batch in batches:
        plan = read_json(batch / "plan.json")
        params = plan["parameters"]
        summary = read_json(batch / "summary.json")
        if plan["model"] != MODEL:
            raise ValueError(f"{batch}: expected {MODEL}")
        if sorted(params["cases"]) != sorted([*summary["tokens"], *summary["errors"]]):
            raise ValueError(f"{batch}: case outcomes differ from plan")
        inputs = [ROOT / params[key] for key in ("intent", "checks", "choices")]
        views = [ROOT / path for path in params.get("rank") or params.get("weave") or []]
        for sid, count in summary["tokens"].items():
            if sid in sources:
                raise ValueError(f"{sid}: multiple successful analyses")
            src = batch / "cases" / sid
            folders = [src, *(view / "cases" / sid for view in views)]
            cp = read_json(inputs[0] / "cases" / sid / "checkpoint.json")
            for folder in folders:
                if read_json(folder / "checkpoint.json") != cp:
                    raise ValueError(f"{folder}: different delivery from intent")
            # Ranking batches can use different shards of the same upstream view.
            config = inputs, [request_settings(folder) for folder in folders]
            if settings is None:
                settings = config
            if config != settings:
                raise ValueError(f"{src}: different inputs, view order or prompts")
            usage = read_json(src / "usage.json")
            if usage["response_model"] != MODEL or usage["finish_reason"] != "stop":
                raise ValueError(f"{src}: expected a complete {MODEL} response")
            if usage["usage"]["total_tokens"] != count:
                raise ValueError(f"{src}: token count differs from summary")
            if views:
                ranks = [item["rank"] for item in read_json(src / "selection.json")]
                if ranks != list(range(1, 11)):
                    raise ValueError(f"{src}: expected ten ordered contrasts")
            elif not read_json(src / "parsed.json")["gaps"]:
                raise ValueError(f"{src}: empty proposals")
            sources[sid] = os.path.relpath(batch / "plan.json", out)
            tokens[sid] = count

    if sorted(sources) != CASES:
        mismatch = sorted(set(CASES) ^ sources.keys())
        raise ValueError(f"unexpected or missing cases: {mismatch}")
    out.mkdir(parents=True)
    cases = out / "cases"
    cases.mkdir()
    for sid in CASES:
        src = (out / sources[sid]).parent / "cases" / sid
        (cases / sid).symlink_to(os.path.relpath(src, cases), target_is_directory=True)
    write_json(out / "plan.json", {"model": MODEL, "cases": CASES, "sources": sources})
    total = sum(tokens.values())
    write_json(out / "summary.json", {"tokens": tokens, "total_tokens": total})
    print(f"{len(sources)} cases, {total} tokens")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("batches", type=Path, nargs="+")
    args = parser.parse_args()
    assemble(args.out, args.batches)
