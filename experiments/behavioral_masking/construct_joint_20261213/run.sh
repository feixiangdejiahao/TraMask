#!/usr/bin/env bash
# Usage from repository root: bash .../run.sh results/.../<unused-run>
set -eu
export PYTHONPATH=.:src
py=.venv/bin/python
base=experiments/behavioral_masking
here=$base/construct_joint_20261213
hist=results/behavioral_masking/20261213_history_n37_r01
run=$1
mkdir "$run"
date -Ins >"$run/start.txt"
"$py" "$here/plan.py" "$run/plan" --checks "$hist" --workers 20 --effort "${2:-none}" >"$run/plan.log" 2>&1
date -Ins >"$run/planned.txt"
bash "$here/execute.sh" "$run"
