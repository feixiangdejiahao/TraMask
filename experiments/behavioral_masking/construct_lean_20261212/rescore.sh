#!/bin/bash
# Rebuild the static ledger and each independent score. No model or Docker.
set -eu
test "$#" -eq 1
mkdir "$1"
export PYTHONPATH=.:src
runs=results/behavioral_masking/20261212_construct
original=experiments/behavioral_masking/construct_budget_20261212
code=experiments/behavioral_masking/construct_lean_20261212
py=.venv/bin/python

bash "$original/rescore.sh" "$1/v2"
for file in calls.tsv summary.json; do
    cmp "$1/v2/static/$file" "${runs}_budget_costs_n37_r02/$file"
done
"$py" "$original/archive_reviews.py" lean "$1/lean.post_hoc.tsv"
"$py" "$code/score.py" "${runs}_lean_n37_r01" "${runs}_lean_eval_n37_r01" "$1/lean" \
    --reviews "$1/lean.post_hoc.tsv"
cmp "$1/lean/slots.tsv" "${runs}_lean_score_n37_r01/slots.tsv"
"$py" "$code/compare.py" "$1/lean" "$1/lean_compare"
"$py" "$original/archive_reviews.py" lean_paired "$1/paired.post_hoc.tsv"
"$py" "$code/score.py" "${runs}_lean_paired_n37_r01" "${runs}_lean_paired_eval_n37_r01" "$1/paired" \
    --reviews "$1/paired.post_hoc.tsv"
cmp "$1/paired/slots.tsv" "${runs}_lean_paired_score_n37_r01/slots.tsv"
"$py" "$code/compare.py" "$1/paired" "$1/paired_compare"
"$py" "$original/report.py" "$1/index.html" --costs "$1/v2/static" \
    --scores "$1/v2/ranked" "$1/v2/prepared" "$1/lean" "$1/paired"
