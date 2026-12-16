"""One design per prompt, no D/R execution or access to the offline targets."""

import argparse
import csv
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from dotenv import dotenv_values

from eviweave.agent_tools import parse_json_reply
from eviweave.artifacts import read_json, write_json
from eviweave.llm import chat_turn
from research.v6_host_graft_20261206.case_inputs import upstream_pair_file

MODEL = "ds/deepseek-flash"
ROOT = Path(__file__).resolve().parents[3]
BASE = """You design one high-value, zero-assertion combination test for a repository patch, using public interfaces.
You have the issue and one or two source snippets selected from the task trajectory or repository. A snippet can be a usage or an implementation. Historical tests are evidence of usage, not necessarily correct expectations. You cannot execute code here.
"""
DIRECT = """Inspect the supplied material against the issue. Look for suspicious branches, wrong defaults, omissions, ordering, boundary cases, and weakly tested behavior. Use the available evidence to design the most valuable combination test. Double-check the inputs actually exercise its intended edge case."""
GAP = """Identify what was actually distinguished by the recorded usage. Find two plausible implementations consistent with those checks that would disagree on one unobserved behavior. Keep a working usage as your base. If B helps, transfer a condition or observation to the same operation as A. Otherwise use A alone. Make one small edit. Check the final pseudocode: could both implementations still yield the same observation because it used another object, exited earlier or read at the wrong time? If so, correct the design. An uncertain outcome is allowed."""
OUTPUT = """
Return only a JSON object with "test" (one concrete, self-contained pseudocode sketch as a single string, at most 14 lines, including setup, inputs, operation and the actual observations returned) and "purpose" (one short sentence). No assertions, predicted verdict, or list of alternatives."""


EDIT = """Your task is to EDIT A, not invent a new example. Keep A's concrete public operation, inputs and observations as far as possible. Find the smallest missing check at that exact operation. If B is present, compare it locally against A. What changes at the use site? A setup difference may also hide the behavior. A definition can reveal an untested alternative. Do not copy B wholesale.
Pick ONE concrete expression or time point. Change it or add one observation there. Preserve every unrelated condition. Before returning, try to explain how an implementation skipping the intended behavior could still produce your returned fields. If it could, fix the observation in the code at its first point of divergence. Preserve unexpected exceptions as observations. Do not decide which result is correct."""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--edit", action="store_true", help="Follow-up local edit comparison"
    )
    args = parser.parse_args()
    config = dotenv_values(ROOT / ".env")
    if not (config.get("xmcp_base_url") and config.get("xmcp_api_key")):
        raise ValueError("xmcp is required")
    with Path(__file__).with_name("pairs.tsv").open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    arms = (
        ("edit_A", "edit_AB")
        if args.edit
        else ("direct_A", "direct_AB", "gap_A", "gap_AB")
    )
    jobs = [(r["case"], int(r["rank"]), arm) for r in rows for arm in arms]
    random.Random(714).shuffle(jobs)
    args.out.mkdir(parents=True)
    write_json(args.out / "assignments.json", jobs)

    def one(job):
        index, (sid, rank, arm) = job
        directory = args.out / f"{index:02d}"
        src = read_json(upstream_pair_file(sid, rank))
        strategy, sides = arm.split("_")
        system = BASE + {"direct": DIRECT, "gap": GAP, "edit": EDIT}[strategy] + OUTPUT
        material = "ISSUE\n" + src["issue"]
        for side in sides:
            material += f"\n\n{side} ({src[side]['kind']})\n{src[side]['text']}"
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": material},
        ]
        try:
            response = chat_turn(
                messages,
                None,
                directory,
                root=ROOT,
                model=MODEL,
                turn_tag="proposal",
                json_object=True,
            )
        except httpx.HTTPStatusError as exc:
            print(index, exc.response.status_code, flush=True)
            raise
        choice = response["choices"][0]
        if choice["finish_reason"] != "stop":
            result = {"error": choice["finish_reason"]}
        else:
            try:
                result = parse_json_reply(choice["message"]["content"])
            except ValueError as exc:
                result = {"error": str(exc)}
        write_json(directory / "proposal.json", result)
        print(index, response["usage"]["total_tokens"], flush=True)

    work = list(enumerate(jobs, 1))
    one(work[0])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, work[1:]))


if __name__ == "__main__":
    main()
