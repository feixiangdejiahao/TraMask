# EviWeave Evaluation Harness (`eval_harness`)

A clean, reproducible, channel-isolated evaluation framework for running **EviWeave** alongside post-patch combination-gap test-generation baselines (`Testora-SpecOracle`, `Traj-CombPrompt`, `LLM+ACTS`, `CoverUp`) across multiple LLM backends and benchmarks (`DeepSWE v1.1`, `RoadmapBench`).

## Architecture

```text
eval_harness/
├── configs/
│   ├── models.yaml          # API channels (independent concurrency & semaphores), model IDs, USD pricing
│   └── methods.yaml         # Method budgets (steps, timeouts, repair rounds, language support)
├── schema.py                # Frozen dataclasses parsed once at the CLI boundary
├── manifest.py              # Reproducible JSONL manifest builder & verified repo-language map
├── llm_client.py            # Unified SSE streaming client (OpenAI Responses + Chat APIs), strict retry whitelist
├── docker_env.py            # `sleep infinity` + `--init`/resource-capped containers, `bash -c`, matched test execution
├── pytest_evidence.py       # Native pytest phase reports and comparisons by full node ID
├── scheduler.py             # Per-channel worker pools, O(1) incremental JSONL logging, partial-spend preservation
├── reporting.py             # Flat `results.jsonl` + `summary.csv` + `REPORT.md` + `report.html` / `report.zh.html`
├── html_report.py           # Offline academic minimalist bilingual dashboard (English & Chinese, zero jargon)
├── methods/
│   ├── eviweave_method.py   # EviWeave collect+combinations (ATIF-v1.7 & base_commit staging) -> test gen
│   └── baselines.py         # Testora-SpecOracle, Traj-CombPrompt, LLM+ACTS, CoverUp
└── __main__.py              # Unified CLI (`build-manifest`, `run`, `report`)
```

## Prerequisites

- **Core Python environment**: Python 3.12+, `pyyaml`, `openai`, `httpx`, `pytest`, Docker daemon with benchmark images accessible.
- **Per-baseline vendor dependencies** (only required for the baselines you select via `--methods`):
  - `eviweave`: local `src/eviweave/` package (included in this repository).
  - `testora_spec_oracle`: Testora source cloned at `vendor/baselines/testora/repo/src`.
  - `traj_comb_prompt`: `mini-swe-agent` (`>=2.4.6`) installed in the active Python environment.
  - `llm_acts`: Java runtime (`java`) and NIST ACTS 3.2 JAR at `vendor/baselines/acts/acts_3.2.jar`.
  - `coverup`: CoverUp repo and Python virtualenvs at `vendor/baselines/coverup/{repo,.venv-3.10,.venv-3.11,.venv,.venv-3.13}` (containers whose Python minor version matches `supported_python_minors` auto-select the matching venv; older versions like 3.7/3.9 are recorded as `status="env_incompatible"`).

## Quickstart

1. Use your private `.env` at the repository root and configure your API keys (and optional `OPENAI_PROXY` if your network requires an HTTP proxy).
2. Adjust channel concurrency or model pricing in `eval_harness/configs/models.yaml` if needed.
3. Build a reproducible JSONL task manifest:
   ```bash
   python -m eval_harness build-manifest \
     --benchmark deepswe --model gpt-6-luna \
     --trials-json results/external_benchmarks/deepswe_gpt6_luna_20261127/trials.json \
     --tasks-dir /path/to/deep-swe/tasks \
     --artifacts-root results/external_benchmarks/deepswe_gpt6_luna_20261127/trial-artifacts \
     --languages python --out results/runs/manifest.jsonl
   ```
4. Execute EviWeave and all baselines with channel-isolated parallelism and resume support:
   ```bash
   python -m eval_harness run \
     --manifest results/runs/manifest.jsonl \
     --out-dir results/runs/exp_01 \
     --methods eviweave,testora_spec_oracle,traj_comb_prompt,llm_acts,coverup \
     --resume
   ```
5. Inspect outputs in `results/runs/exp_01/`:
   - `report.html` / `report.zh.html` — self-contained academic minimalist dashboards in English and Chinese (zero external dependencies, built-in plain-language reading guide, instant `中文 / EN` toggle, booktabs tables, Pareto plot, Task × Method matrix)
   - `REPORT.md` — summary tables of observed results, per-run evidence and environment/API diagnostics
   - `summary.csv` — aggregated metrics per `(benchmark, model, method)` ready for paper tables/plots
   - `results.jsonl` — flat machine-readable record per `(instance, method)` for automated analysis
   - `runs/<instance_id>/<method>/` — raw generated tests, logs, classifications, and atomic `result.json`

## Interpreting generated tests

Use a new output directory for these experiments. Older reports collapsed distinct results into two labels and cannot recover the original phase information.

A pytest comparison uses the full path relative to the generated test root, class, function and parameter ID. Each side must complete setup and teardown. The `gold_eval` field in each result retains the compared items. `details.pytest_counts` and `gold_eval.reference_pytest` record individual outcomes and failure diagnostics.

| Field | Observation |
| --- | --- |
| `fail_to_pass_items` | The call failed on the submission and passed on the reference. |
| `both_failed_items` | Both calls failed. Compare their traces to establish whether they failed at the same operation for the same reason. |
| `diverged_items`, `unchanged_items` | Testora examples with differing or identical normalized output. |
| `ungraded_items` | The node or session could not be compared. Reasons include unavailable references, collection or fixture errors, skips, timeouts and missing results. |

The CSV counts runs with at least one item in each category. Categories can overlap. `tasks_gold_checked` counts attempts, including reference timeouts. A contrast alone does not establish a defect or a match to the benchmark failure. Assess the failing operation, expected behavior and implementation cause separately.
