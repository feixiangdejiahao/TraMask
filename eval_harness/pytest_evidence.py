"""Capture native pytest phases for generated tests and compare named outcomes."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any

from eval_harness.schema import GoldEvalResult

# Executed inside the benchmark image. Only pytest and the standard library are available.
# The full nodeid is relative to the same explicit test root on both submissions.
PYTEST_RUNNER = r"""
import json
import sys
import pytest

records = []

class Recorder:
    def pytest_collectreport(self, report):
        if not report.passed:
            records.append((report.nodeid, 'collection', report.outcome, str(report.longrepr)))

    def pytest_runtest_logreport(self, report):
        outcome = report.outcome
        if hasattr(report, 'wasxfail'):
            outcome = 'xpassed' if report.passed else 'xfailed'
        elif report.failed and isinstance(report.longrepr, str) and report.longrepr.startswith('[XPASS(strict)]'):
            outcome = 'xpassed_strict'
        detail = str(report.longrepr) if report.failed or report.skipped else ''
        records.append((report.nodeid, report.when, outcome, detail))

rc = pytest.main(sys.argv[1:], plugins=[Recorder()])
print('\nEVIWEAVE_PYTEST=' + json.dumps(records))
sys.exit(rc)
"""


@dataclass
class PytestRun:
    returncode: int | None = None
    outcomes: dict[str, str] = field(default_factory=dict)
    diagnostics: list[dict[str, str]] = field(default_factory=list)
    issue: str = ""

    @property
    def failed_tests(self) -> list[str]:
        if self.issue:
            return []
        return [node for node, outcome in self.outcomes.items() if outcome == "failed"]

    @property
    def passed(self) -> int:
        return sum(outcome == "passed" for outcome in self.outcomes.values())

    @property
    def errors(self) -> int:
        return sum(outcome.endswith("_error") for outcome in self.outcomes.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "failed": len(self.failed_tests),
            "passed": self.passed,
            "errors": self.errors,
            "skipped": sum(value == "skipped" for value in self.outcomes.values()),
        }


def parse_pytest_run(stdout: str, returncode: int) -> tuple[str, PytestRun]:
    log, marker, payload = stdout.rpartition("\nEVIWEAVE_PYTEST=")
    if not marker:
        return stdout, PytestRun(returncode, issue="missing_report")

    run = PytestRun(returncode)
    phases: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for node, phase, outcome, detail in json.loads(payload.splitlines()[0]):
        phases[node].append((phase, outcome))
        if detail:
            run.diagnostics.append({"node": node, "phase": phase, "detail": detail})

    for node, reports in phases.items():
        by_phase = dict(reports)
        if len(by_phase) != len(reports):
            result = "duplicate_phase"
        elif "collection" in by_phase:
            result = (
                "collection_error"
                if by_phase["collection"] == "failed"
                else "collection_skipped"
            )
        elif by_phase.get("setup") == "failed":
            result = "setup_error"
        elif by_phase.get("teardown") == "failed":
            result = "teardown_error"
        elif by_phase.get("setup") != "passed":
            result = by_phase.get("setup", "missing_setup")
        elif by_phase.get("teardown") != "passed":
            result = by_phase.get("teardown", "missing_teardown")
        else:
            result = by_phase.get("call", "missing_call")
        run.outcomes[node] = result

    if returncode not in (0, 1):
        if "collection_error" in run.outcomes.values():
            run.issue = "collection_error"
        elif "collection_skipped" in run.outcomes.values():
            run.issue = "collection_skipped"
        else:
            run.issue = "no_tests" if returncode == 5 else "execution_error"
    return log, run


def compute_fail_to_pass(
    delivered: PytestRun, reference: PytestRun | None
) -> GoldEvalResult:
    """Compare the same relative path, class, test name and parameter ID on D and R."""
    result = GoldEvalResult(evaluated=reference is not None)
    if reference is not None:
        result.gold_rc = reference.returncode
        result.reference_pytest = reference.to_dict()
    if delivered.issue and not delivered.outcomes:
        result.ungraded_items["<session>"] = f"delivered_{delivered.issue}"

    for node, status in delivered.outcomes.items():
        if status == "passed":
            continue
        if status != "failed":
            result.ungraded_items[node] = f"delivered_{status}"
            continue
        if delivered.issue:
            result.ungraded_items[node] = f"delivered_{delivered.issue}"
            continue
        if reference is None:
            result.ungraded_items[node] = "reference_unavailable"
            continue
        path = node.partition("::")[0]
        outcome = reference.issue or reference.outcomes.get(node, "missing")
        if outcome == "missing" and reference.outcomes.get(path) in (
            "collection_error",
            "collection_skipped",
        ):
            outcome = reference.outcomes[path]
        if outcome == "passed":
            result.fail_to_pass_items.append(node)
        elif outcome == "failed":
            result.both_failed_items.append(node)
        else:
            result.ungraded_items[node] = f"reference_{outcome}"
    return result
