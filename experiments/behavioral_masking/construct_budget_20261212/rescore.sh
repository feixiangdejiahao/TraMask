#!/bin/bash
# Check both frozen portfolios from the repository root. No network, model or Docker.
set -eu
test "$#" -eq 1
mkdir "$1"
export PYTHONPATH=.:src
runs=results/behavioral_masking/20261212_construct
code=experiments/behavioral_masking/construct_budget_20261212

.venv/bin/python "$code/costs.py" "$1/static"
for name in ranked prepared; do
    .venv/bin/python "$code/archive_reviews.py" "$name" "$1/$name.post_hoc.tsv"
    .venv/bin/python "$code/score.py" "${runs}_${name}_n37_r01" \
        "${runs}_${name}_eval_n37_r01" "$1/$name" \
        --reviews "$1/$name.post_hoc.tsv"
    cmp "$1/$name/slots.tsv" "${runs}_${name}_score_n37_r01/slots.tsv"
done
.venv/bin/python "$code/report.py" "$1/index.html" --scores "$1/ranked" "$1/prepared"
