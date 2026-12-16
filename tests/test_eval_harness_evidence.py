"""Exercise pytest's actual collection and phase reports on small generated suites."""

import subprocess
import sys
from pathlib import Path

from eval_harness.pytest_evidence import (
    PYTEST_RUNNER,
    PytestRun,
    compute_fail_to_pass,
    parse_pytest_run,
)
from eval_harness.reporting import write_all_reports
from eval_harness.schema import MethodResult, TokenUsage


def run_tests(root: Path) -> PytestRun:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            PYTEST_RUNNER,
            "--rootdir",
            str(root),
            "--color=no",
            "-v",
            str(root),
        ],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    _, run = parse_pytest_run(proc.stdout, proc.returncode)
    return run


def test_named_results_keep_relative_paths_and_all_pytest_phases(
    tmp_path: Path,
) -> None:
    for side in ["delivered", "reference"]:
        for package in ["a", "b"]:
            folder = tmp_path / side / package
            folder.mkdir(parents=True)
            (folder / "__init__.py").touch()
            passes = side == "reference" and package == "a"
            (folder / "test_same.py").write_text(
                "import pytest\n"
                "@pytest.mark.parametrize('arg', ['a - b', 'c d'])\n"
                f"def test_x(arg): assert {passes}\n",
                encoding="utf-8",
            )
    (tmp_path / "delivered" / "test_more.py").write_text(
        """
import pytest
@pytest.fixture
def broken():
    yield
    raise RuntimeError('bad cleanup')

def test_d_cleanup(broken): assert False
def test_d_setup(missing_fixture): pass
def test_r_cleanup(): assert False
def test_r_setup(): assert False
def test_skip(): assert False
def test_xfail(): assert False
@pytest.mark.xfail(strict=True)
def test_xpass_strict(): pass
def test_missing(): assert False
""",
        encoding="utf-8",
    )
    (tmp_path / "reference" / "test_more.py").write_text(
        """
import pytest
@pytest.fixture
def broken():
    yield
    raise RuntimeError('bad cleanup')

def test_d_cleanup(): pass
def test_d_setup(): pass
def test_r_cleanup(broken): pass
def test_r_setup(missing_fixture): pass
def test_skip(): pytest.skip("not available")
@pytest.mark.xfail
def test_xfail(): assert False
""",
        encoding="utf-8",
    )
    delivered = run_tests(tmp_path / "delivered")
    reference = run_tests(tmp_path / "reference")
    result = compute_fail_to_pass(delivered, reference)
    assert result.fail_to_pass_items == [
        "a/test_same.py::test_x[a - b]",
        "a/test_same.py::test_x[c d]",
    ]
    assert result.both_failed_items == [
        "b/test_same.py::test_x[a - b]",
        "b/test_same.py::test_x[c d]",
    ]
    assert result.ungraded_items == {
        "test_more.py::test_d_cleanup": "delivered_teardown_error",
        "test_more.py::test_d_setup": "delivered_setup_error",
        "test_more.py::test_r_cleanup": "reference_teardown_error",
        "test_more.py::test_r_setup": "reference_setup_error",
        "test_more.py::test_skip": "reference_skipped",
        "test_more.py::test_xfail": "reference_xfailed",
        "test_more.py::test_xpass_strict": "delivered_xpassed_strict",
        "test_more.py::test_missing": "reference_missing",
    }
    assert "test_more.py::test_d_cleanup" not in delivered.failed_tests
    assert any("bad cleanup" in row["detail"] for row in reference.diagnostics)


def test_unavailable_collection_timeout_and_missing_results(tmp_path: Path) -> None:
    (tmp_path / "test_x.py").write_text("def test_x(:\n", encoding="utf-8")
    syntax_error = run_tests(tmp_path)
    node = "test_x.py::test_x"
    delivered = PytestRun(1, {node: "failed"})
    assert syntax_error.issue == "collection_error"
    assert "SyntaxError" in syntax_error.diagnostics[0]["detail"]
    _, missing = parse_pytest_run("test_x.py::test_x PASSED [100%]", 0)
    for reference, reason in [
        (None, "reference_unavailable"),
        (syntax_error, "reference_collection_error"),
        (PytestRun(-1, issue="timeout"), "reference_timeout"),
        (missing, "reference_missing_report"),
        (PytestRun(0, {"nested/test_x.py::test_x": "passed"}), "reference_missing"),
    ]:
        result = compute_fail_to_pass(delivered, reference)
        assert result.ungraded_items == {node: reason}
        assert not result.fail_to_pass_items and not result.both_failed_items
        assert result.evaluated == (reference is not None)


def test_reports_count_mixed_evidence_without_claiming_defects(tmp_path: Path) -> None:
    a, b, c = ("test_x.py::test_" + name for name in "abc")
    gold = compute_fail_to_pass(
        PytestRun(1, {a: "failed", b: "failed", c: "failed"}),
        PytestRun(1, {a: "passed", b: "failed", c: "skipped"}),
    )
    row = MethodResult(
        id="demo",
        benchmark="deepswe",
        model="example",
        slug="demo",
        language="python",
        method="eviweave",
        status="ok",
        duration_s=1.0,
        token_usage=TokenUsage(),
        cost_usd=0.0,
        buggy_signal_count=3,
        has_gold_patch=True,
        gold_eval=gold,
    ).to_flat_dict()
    assert row["gold_eval"]["ungraded_items"] == {c: "reference_skipped"}
    assert "exposed_true_bug" not in row and "n_false_positives" not in row
    _, [summary] = write_all_reports([row], tmp_path)
    assert (
        summary["tasks_fail_to_pass"]
        == summary["tasks_both_failed"]
        == summary["tasks_ungraded"]
        == 1
    )
    assert summary["tasks_diverged"] == summary["tasks_unchanged"] == 0
    for filename in ("summary.csv", "REPORT.md", "report.html", "report.zh.html"):
        report = (tmp_path / filename).read_text(encoding="utf-8")
        assert "False Alarm" not in report and "误报" not in report
        assert "True Bug" not in report and "真缺陷" not in report


def test_testora_compares_full_outputs_and_excludes_timeouts() -> None:
    from eval_harness.methods.baselines import is_valid_testora_gold_divergence

    prefix, suffix = "x" * 2100, "y" * 1600
    assert is_valid_testora_gold_divergence(
        0, prefix + "1" + suffix, 0, prefix + "2" + suffix
    ) == (True, "output_divergence")
    assert is_valid_testora_gold_divergence(-1, "", 0, "ok") == (
        False,
        "delivered_timeout",
    )
    assert is_valid_testora_gold_divergence(0, "ok", -1, "") == (False, "gold_timeout")
