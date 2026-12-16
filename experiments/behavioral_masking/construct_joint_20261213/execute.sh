#!/usr/bin/env bash
# Only use after a complete blind plan. Never dispatch a slot a second time.
set -eu
export PYTHONPATH=.:src
py=.venv/bin/python
base=experiments/behavioral_masking
b=$base/construct_budget_20261212
x=$base/construct_transfer_20261212
p=$base/construct_projection_20261212
i=$base/construct_intervention_20261213
run=$1
rebuild=(--rebuild S085 'cd /app/packages/vitest && npm run build')
test -f "$run/plan/summary.json"
test ! -e "$run/gen"
# Stop a planning pilot if even perfect generation cannot reach the target.
"$py" - "$run" <<'PY'
from pathlib import Path
import sys
from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_transfer_20261212.score import MINIMUM_HITS
plan = Path(sys.argv[1]) / "plan"
possible = sum(any("invalid" not in q for q in read_json(plan / "cases" / sid / "selection.json"))
               for sid in read_json(plan / "plan.json")["cases"])
if possible < MINIMUM_HITS:
    raise SystemExit(f"Plan only. At most {possible} deliveries can have an observation.")
PY
date -Ins >"$run/generation_start.txt"
if ! "$py" "$b/run.py" "$run/gen" --ranked "$run/plan" --workers 24 --turns 2 --project --transfer "${rebuild[@]}" >"$run/gen.log" 2>&1; then
    # The existing runner deliberately exits nonzero after freezing recorded HTTP errors.
    tail -n 12 "$run/gen.log"
    test -f "$run/gen/summary.json" && grep -Fxq 'provider errors recorded' "$run/gen.log" || exit 1
fi
date -Ins >"$run/freeze.txt"
"$py" "$x/score.py" "$run/gen" "$run/cost" --cost-only
"$py" "$p/evaluate.py" "$run/gen" "$run/eval" --workers 26 "${rebuild[@]}" >"$run/eval.log" 2>&1
date -Ins >"$run/eval_end.txt"
"$py" "$b/reviews.py" "$run/gen" "$run/eval" "$run/reviews.tsv"
"$py" "$base/construct_rows_20261213.py" "$run" --out "$run/rows"
"$py" "$i/imports.py" --out "$run/imports" "$run"
