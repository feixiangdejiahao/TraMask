#!/usr/bin/env bash
# One integrated Construct run, then separate replay of the frozen portfolios.
set -eu
export PYTHONPATH=.:src
py=.venv/bin/python
base=experiments/behavioral_masking
b=$base/construct_budget_20261212
x=$base/construct_transfer_20261212
p=$base/construct_projection_20261212
i=$base/construct_intervention_20261213
run=$1
shift
rebuild=(--rebuild S085 'cd /app/packages/vitest && npm run build')
mkdir "$run"
hist=results/behavioral_masking/20261213_history_n37_r01
date -Ins >"$run/start.txt"
if ! "$py" "$b/run.py" "$run/gen" --ranked "$run/plan" --online "$hist" --workers 24 --turns 2 --project --transfer "${rebuild[@]}" "$@" >"$run/gen.log" 2>&1; then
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
"$py" "$base/construct_default_20261213/timing.py" "$run" "$run/timing"
