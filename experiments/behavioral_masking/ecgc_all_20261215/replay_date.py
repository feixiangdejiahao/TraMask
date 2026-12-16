"""Post-ranking check of the GLM dateutil guidance on four isolated trees."""

import argparse
import csv
import inspect
import json
import subprocess
from hashlib import sha256
from pathlib import Path

import tomllib

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS

RESULTS = Path("results/behavioral_masking")
PANEL = RESULTS / "20261215_ecgc_all_local_r01"
CASE = PANEL / "e58e5ec70d9803f0"
OUTCOMES = RESULTS / "20261215_ecgc_all_outcomes_r02/outcomes.tsv"
TASK = "dateutil-rfc5545-timezone-interop"
TESTS = (
    "testRruleReprReconstructable",
    "testRruleReprReconstructableWithByWeekday",
    "testToStrTZIDFromTzicalZone",
)


def replay():
    """Only this function runs in Docker. No mounted files or trajectory commands."""
    import datetime as module
    import json
    import subprocess
    import sys
    import unittest
    from pathlib import Path

    job = json.load(sys.stdin)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    assert head == job["base"]
    subprocess.run(["git", "apply", "-"], input=job["patch"], text=True, check=True)

    import dateutil.rrule as lib
    from dateutil import tz

    assert Path(lib.__file__).resolve() == Path("/app/src/dateutil/rrule.py")
    # U12 lines 23–24 and 11. No benchmark fixtures are installed at this point.
    rules = [
        lib.rrule(
            lib.DAILY, count=3, dtstart=module.datetime(1997, 9, 2, 9, 0, tzinfo=tz.UTC)
        ),
        # Rank 2 deliberately retains the original timezone-naive datetime.
        lib.rrule(lib.YEARLY, count=3, dtstart=module.datetime(1997, 9, 2, 9, 0)),  # noqa: DTZ001
    ]
    symbols = [
        "rrule",
        "rruleset",
        "rrulestr",
        "YEARLY",
        "MONTHLY",
        "WEEKLY",
        "DAILY",
        "HOURLY",
        "MINUTELY",
        "SECONDLY",
        "MO",
        "TU",
        "WE",
        "TH",
        "FR",
        "SA",
        "SU",
    ]
    host = {name: getattr(lib, name) for name in symbols}
    host.update(date=module.date, timedelta=module.timedelta, tz=tz, rules=rules)
    probes = []
    for rank, rule in enumerate(rules, 1):
        saved = repr(rule)
        row = {"rank": rank, "repr": saved}
        for arm, binding in (("control", module.datetime), ("variant", module)):
            ns = dict(host, rule=rule, datetime=binding)
            try:
                rebuilt = eval(saved, ns)
            except (AttributeError, NameError, TypeError) as error:
                row[arm] = {"exception": type(error).__name__, "message": str(error)}
            else:
                row[arm] = {
                    "returned": type(rebuilt).__name__,
                    "same_occurrences": list(rebuilt) == list(rule),
                }
        probes.append(row)

    # Match the verifier's replacement of the test file, never its shell scripts.
    subprocess.run(
        ["git", "restore", "--source=HEAD", "--", "tests/test_rrule.py"], check=True
    )
    subprocess.run(
        ["git", "apply", "--include=tests/test_rrule.py", "-"],
        input=job["test_patch"],
        text=True,
        check=True,
    )
    from tests.test_rrule import RRuleTest

    named = {}
    for name in job["tests"]:
        case = RRuleTest(name)
        result = unittest.TestResult()
        case.run(result)
        assert result.testsRun == 1 and not result.skipped
        named[case.id()] = {
            "passed": result.wasSuccessful(),
            "tracebacks": [tb for _, tb in result.errors + result.failures],
        }
    print(json.dumps({"base": head, "probes": probes, "named": named}))


def run(out):
    task = TASKS / TASK
    config = tomllib.loads((task / "task.toml").read_text())
    image = config["environment"]["docker_image"]
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True
    ).strip()
    tests = (task / "tests/test.patch").read_text()
    source = read_json(CASE / "workspace.json")["uses"][11]
    guide = read_json(CASE / "pure.json")[:2]
    assert source["label"] == "U12"
    for g, line in zip(guide, (24, 11), strict=True):
        start, end = g["path"]["window"][0]["span"]
        assert source["text"][:start].count("\n") + 1 == line
        assert source["text"][start:end] in g["keep"]
    rows = [x for x in read_json(PANEL / "trials.json") if x["task"] == TASK]
    with OUTCOMES.open() as stream:
        records = {
            x["trial"]: x
            for x in csv.DictReader(stream, delimiter="\t")
            if x["task"] == TASK
        }
    assert len(rows) == len(records) == 3
    rows.append(
        {
            "model": "reference",
            "trial": "reference",
            "patch": str(task / "solution/solution.patch"),
        }
    )
    out.mkdir()
    write_json(
        out / "setup.json",
        {
            "source": str(CASE),
            "guide": guide,
            "image": image,
            "image_id": image_id,
            "tests_sha256": sha256(tests.encode()).hexdigest(),
        },
    )
    for row in rows:
        patch = Path(row["patch"]).read_text()
        digest = sha256(patch.encode()).hexdigest()
        trial = row["trial"]
        data = {
            "base": config["metadata"]["base_commit_hash"],
            "patch": patch,
            "test_patch": tests,
            "tests": TESTS,
        }
        result = subprocess.run(
            [
                "docker",
                "run",
                "-i",
                "--rm",
                "--network",
                "none",
                "--pull=never",
                "--entrypoint",
                "/usr/bin/env",
                image_id,
                "python3",
                "-c",
                inspect.getsource(replay) + "\nreplay()",
            ],
            input=json.dumps(data),
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        )
        report = dict(**json.loads(result.stdout), **row, patch_sha256=digest)
        if trial != "reference":
            record = records[trial]
            assert digest == record["patch_sha256"]
            report["ctrf"] = record["ctrf"]
            entries = read_json(record["ctrf"])["results"]["tests"]
            for name, check in report["named"].items():
                (actual,) = [x for x in entries if x["name"] == "[f2p] " + name]
                check["original"] = actual
                assert check["passed"] == (actual["status"] == "passed")
        write_json(out / (row["model"] + ".json"), report)
        print(row["model"], report["probes"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
