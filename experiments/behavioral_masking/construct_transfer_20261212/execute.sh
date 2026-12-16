#!/usr/bin/env bash
# Run from repository root. Each arm gets a fresh directory and a frozen plan.
set -eu
export PYTHONPATH=.:src
py=.venv/bin/python
x=experiments/behavioral_masking
run=$1
plan=$2
rebuild=(--rebuild S085 'cd /app/packages/vitest && npm run build')
"$py" "$x/construct_budget_20261212/run.py" "$run/gen" --ranked "$plan" \
    --workers 32 --turns 2 --project --transfer "${rebuild[@]}" > "$run/gen.log" 2>&1
"$py" "$x/construct_transfer_20261212/score.py" "$run/gen" "$run/cost" --cost-only
"$py" "$x/construct_projection_20261212/evaluate.py" "$run/gen" "$run/eval" \
    --workers 26 "${rebuild[@]}" > "$run/eval.log" 2>&1
