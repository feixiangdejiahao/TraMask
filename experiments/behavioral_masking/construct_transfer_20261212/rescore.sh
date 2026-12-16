#!/bin/bash
# Retrospective scoring for the R13 comparison. No calls to a model or Docker.
set -eu
test "$#" -eq 1
mkdir "$1"
export PYTHONPATH=.:src
py=.venv/bin/python
code=experiments/behavioral_masking/construct_transfer_20261212
original=experiments/behavioral_masking/construct_budget_20261212
runs=results/behavioral_masking/20261212_construct_transfer
for spec in real_n37_r13 shuffled_n37_r10 none_n37_r10; do
    arm=${spec%%_*}
    run=${runs}_$spec
    dir=$1/$arm
    mkdir "$dir"
    ln --symbolic --relative "$run/plan" "$dir/plan"
    ln --symbolic --relative "$run/gen" "$dir/gen"
    "$py" "$original/archive_reviews.py" "$arm" "$dir/post_hoc.tsv"
    "$py" "$code/score.py" "$run/gen" "$run/eval" "$dir/score" \
        --reviews "$dir/post_hoc.tsv"
    cmp "$dir/score/slots.tsv" "$run/score/slots.tsv"
done
"$py" "$code/compare.py" --real "$1/real" --shuffled "$1/shuffled" --none "$1/none" "$1/compare"
"$py" "$code/groups.py" "$1/compare" "$1/groups"
"$py" "$code/provenance.py" "$1/real" "$1/shuffled" "$1/none" --out "$1/origin"
