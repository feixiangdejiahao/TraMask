#!/usr/bin/env bash
# A diagnostic run. Keep all decisions, including rejected plans, unchanged.
set -eu
here=experiments/behavioral_masking/construct_joint_20261213
source_run=$1
run=$2
test -f "$source_run/freeze.txt"
test ! -L "$source_run/plan"
mkdir "$run"
date -Ins >"$run/start.txt"
ln -s "$(realpath --relative-to="$run" "$source_run/plan")" "$run/plan"
date -Ins >"$run/planned.txt"
bash "$here/execute.sh" "$run"
