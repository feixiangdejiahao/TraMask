"""Dual-layer reporting: flat CSV for scripts/papers + human-readable REPORT.md."""

from __future__ import annotations

import csv
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eval_harness.html_report import write_html_report

CSV_COLUMNS = [
    "benchmark",
    "model",
    "method",
    "n_total",
    "n_ok",
    "n_timeout",
    "n_env_incompatible",
    "n_api_error",
    "avg_duration_s",
    "avg_prompt_tokens",
    "avg_cached_tokens",
    "avg_completion_tokens",
    "avg_reasoning_tokens",
    "total_cost_usd",
    "avg_valid_cost_usd",
    "tasks_with_buggy_signal",
    "tasks_gold_eligible",
    "tasks_gold_checked",
    "tasks_fail_to_pass",
    "tasks_both_failed",
    "tasks_diverged",
    "tasks_unchanged",
    "tasks_ungraded",
]


def _escape_md_cell(text: str, limit: int = 120) -> str:
    return text.replace("\r", " ").replace("\n", " ").replace("|", "\\|")[:limit]


def load_results_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def aggregate_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[(r["benchmark"], r["model"], r["method"])].append(r)

    summary: list[dict[str, Any]] = []
    for (bm, model, method), items in sorted(groups.items()):
        valid = [x for x in items if x["status"] in ("ok", "timeout")]
        n_v = len(valid)
        n_ok = sum(1 for x in items if x["status"] == "ok")
        n_to = sum(1 for x in items if x["status"] == "timeout")
        n_incompat = sum(1 for x in items if x["status"] == "env_incompatible")
        n_err = sum(1 for x in items if x["status"] == "api_error")

        avg_dur = sum(x["duration_s"] for x in valid) / n_v if n_v else 0.0
        avg_pt = sum(x["prompt_tokens"] for x in valid) / n_v if n_v else 0.0
        avg_ca = sum(x["cached_tokens"] for x in valid) / n_v if n_v else 0.0
        avg_ct = sum(x["completion_tokens"] for x in valid) / n_v if n_v else 0.0
        avg_rt = sum(x["reasoning_tokens"] for x in valid) / n_v if n_v else 0.0
        # Total USD sums ALL statuses (including partial spend on api_error) so table sum == report header total.
        tot_cost_all = sum(x.get("cost_usd", 0.0) for x in items)
        valid_cost = sum(x.get("cost_usd", 0.0) for x in valid)
        avg_valid_cost = valid_cost / n_v if n_v else 0.0

        sig_tasks = sum(1 for x in valid if x.get("buggy_signal_count", 0) > 0)
        gold_eligible = sum(1 for x in valid if x.get("has_gold_patch") or x.get("gold_evaluated"))
        gold_checked = sum(1 for x in valid if x.get("gold_evaluated"))
        # A task may contain both a contrast and additional inconclusive or failing nodes.
        outcomes = {
            f"tasks_{name}": sum(x[f"n_{name}"] > 0 for x in valid)
            for name in ("fail_to_pass", "both_failed", "diverged", "unchanged", "ungraded")
        }

        summary.append(
            {
                "benchmark": bm,
                "model": model,
                "method": method,
                "n_total": len(items),
                "n_ok": n_ok,
                "n_timeout": n_to,
                "n_env_incompatible": n_incompat,
                "n_api_error": n_err,
                "avg_duration_s": round(avg_dur, 2),
                "avg_prompt_tokens": round(avg_pt, 1),
                "avg_cached_tokens": round(avg_ca, 1),
                "avg_completion_tokens": round(avg_ct, 1),
                "avg_reasoning_tokens": round(avg_rt, 1),
                "total_cost_usd": round(tot_cost_all, 4),
                "avg_valid_cost_usd": round(avg_valid_cost, 4),
                "tasks_with_buggy_signal": sig_tasks,
                "tasks_gold_eligible": gold_eligible,
                "tasks_gold_checked": gold_checked,
                **outcomes,
            }
        )
    return summary


def write_summary_csv(summary: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for row in summary:
            w.writerow(row)
    os.replace(tmp, path)


def write_markdown_report(rows: list[dict[str, Any]], summary: list[dict[str, Any]], path: Path) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tot_usd = sum(r.get("cost_usd", 0.0) for r in rows)
    tot_tok = sum(r.get("total_tokens", 0) for r in rows)
    lines = [
        "# EviWeave Evaluation Report",
        "",
        f"- **Generated at**: {now}",
        (
            f"- **Total runs**: `{len(rows)}` (`ok={sum(1 for r in rows if r['status']=='ok')}`, "
            f"`timeout={sum(1 for r in rows if r['status']=='timeout')}`, "
            f"`env_incompatible={sum(1 for r in rows if r['status']=='env_incompatible')}`, "
            f"`api_error={sum(1 for r in rows if r['status']=='api_error')}`)"
        ),
        f"- **Total tokens (all statuses)**: `{tot_tok / 1e6:.2f}M` | **Total cost (all statuses)**: `${tot_usd:.2f}`",
        "",
        "## Summary by Benchmark × Model × Method",
        "",
        (
            "F2P means a named test failed on the submission and passed on the reference. "
            "Both failed records two call failures, which can have different causes. "
            "Testora compares normalized example output separately. "
            "These observations require a cause-level review before drawing conclusions about defects."
        ),
        "",
        (
            "Counts are runs with at least one such item and may overlap. "
            "Ungraded includes missing references, skipped tests and execution problems."
        ),
        "",
        (
            "| Benchmark | Model | Method | Valid / Total | Avg Min | Avg Tok (In/Out) | Total USD | Signal | "
            "Reference attempts / eligible | F2P | Both failed | Diverged | Unchanged | Ungraded |"
        ),
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in summary:
        n_v = s["n_ok"] + s["n_timeout"]
        lines.append(
            f"| {s['benchmark']} | `{s['model']}` | `{s['method']}` | {n_v}/{s['n_total']} | "
            f"{s['avg_duration_s']/60:.1f}m | {s['avg_prompt_tokens']/1000:.1f}k / "
            f"{s['avg_completion_tokens']/1000:.1f}k | ${s['total_cost_usd']:.2f} | "
            f"{s['tasks_with_buggy_signal']}/{n_v} | {s['tasks_gold_checked']}/{s['tasks_gold_eligible']} | "
            f"{s['tasks_fail_to_pass']} | {s['tasks_both_failed']} | {s['tasks_diverged']} | "
            f"{s['tasks_unchanged']} | {s['tasks_ungraded']} |"
        )

    observations = [r for r in rows if r["gold_evaluated"] or r["n_ungraded"]]
    if observations:
        lines += [
            "",
            "## Evidence by run",
            "",
            "| Benchmark | Model | Method | Task | F2P | Both failed | Diverged | Unchanged | Ungraded | Artifact |",
            "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
        for r in observations:
            lines.append(
                f"| {r['benchmark']} | `{r['model']}` | `{r['method']}` | `{r['slug']}` | "
                f"{r['n_fail_to_pass']} | {r['n_both_failed']} | {r['n_diverged']} | "
                f"{r['n_unchanged']} | {r['n_ungraded']} | `{r['artifact_dir']}` |"
            )

    incompat = [r for r in rows if r["status"] in ("env_incompatible", "api_error")]
    if incompat:
        lines += [
            "",
            f"## Non-Valid Runs (Environment Incompatible / API Errors: {len(incompat)} total)",
            "",
            "| Status | ID | Method | Reason |",
            "| --- | --- | --- | --- |",
        ]
        for r in incompat[:50]:
            lines.append(
                f"| `{r['status']}` | `{r['id']}` | `{r['method']}` | {_escape_md_cell(str(r.get('reason', '')))} |"
            )
        if len(incompat) > 50:
            lines.append("")
            lines.append(f"_Showing first 50 of {len(incompat)} non-valid runs; inspect `results.jsonl` for the complete list._")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_all_reports(
    rows: list[dict[str, Any]],
    out_dir: Path,
    *,
    title_en: str = "Post-Patch Combinatorial Testing Evaluation Report",
    title_zh: str = "补丁组合缺陷检测评测报告",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ordered = sorted(rows, key=lambda r: (r["benchmark"], r["model"], r["method"], r["slug"]))
    summary = aggregate_rows(ordered)
    write_summary_csv(summary, out_dir / "summary.csv")
    write_markdown_report(ordered, summary, out_dir / "REPORT.md")
    write_html_report(ordered, out_dir / "report.html", lang="en", title_en=title_en, title_zh=title_zh)
    write_html_report(ordered, out_dir / "report.zh.html", lang="zh", title_en=title_en, title_zh=title_zh)
    return ordered, summary


def load_runs_results(out_dir: Path) -> list[dict[str, Any]]:
    runs_dir = out_dir / "runs"
    if not runs_dir.is_dir():
        return []
    return [json.loads(rp.read_text(encoding="utf-8")) for rp in sorted(runs_dir.rglob("result.json"))]


def refresh_reports_from_runs(
    out_dir: Path,
    *,
    title_en: str = "Post-Patch Combinatorial Testing Evaluation Report",
    title_zh: str = "补丁组合缺陷检测评测报告",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Atomically regenerate summary.csv, REPORT.md, report.html, and report.zh.html directly from runs/*/result.json."""
    return write_all_reports(load_runs_results(out_dir), out_dir, title_en=title_en, title_zh=title_zh)


def generate_reports(
    out_dir: Path,
    *,
    title_en: str = "Post-Patch Combinatorial Testing Evaluation Report",
    title_zh: str = "补丁组合缺陷检测评测报告",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = load_results_jsonl(out_dir / "results.jsonl")
    return write_all_reports(rows, out_dir, title_en=title_en, title_zh=title_zh)
