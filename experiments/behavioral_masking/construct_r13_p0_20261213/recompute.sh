#!/usr/bin/env bash
# Recalculate from the frozen dossiers and signed-off semantic judgments.
set -eu
export PYTHONPATH=.:src
py=.venv/bin/python
base=experiments/behavioral_masking
b=$base/construct_budget_20261212
x=$base/construct_transfer_20261212
i=$base/construct_intervention_20261213
t=$base/construct_r13_p0_20261213
w=research/construct_r13_p0_20261213
rb=results/behavioral_masking
old=$rb/20261212_construct_transfer_real_n37_r13
fixed=$rb/20261213_construct_r13_p0_fixed_n37_r01
replan=$rb/20261213_construct_r13_p0_replan_n37_r01
out=$1
mkdir "$out"
for mode in fixed replan; do
    run=$rb/20261213_construct_r13_p0_${mode}_n37_r01
    dst=$out/$mode
    mkdir "$dst"
    "$py" "$b/reviews.py" "$run/gen" "$run/eval" "$dst/reviews.tsv"
    cmp "$dst/reviews.tsv" "$run/reviews.tsv"
    "$py" "$x/score.py" "$run/gen" "$run/eval" "$dst/score" --reviews "$w/reviews/$mode"/?.tsv
    "$py" "$t/audit.py" "$run" "$dst/audit"
    "$py" "$base/construct_rows_20261213.py" "$run" --out "$dst/rows"
    "$py" "$i/imports.py" --out "$dst/imports" "$run"
    for part in score audit rows imports; do
        diff -qr "$dst/$part" "$run/$part"
    done
done
"$py" "$x/costs.py" "$old" "$fixed" "$replan" --out "$out/costs"
"$py" "$t/compare.py" "$fixed" "$replan" "$out/comparison"
diff -qr "$out/costs" "$replan/costs"
diff -qr "$out/comparison" "$replan/comparison"
echo "All derived tables match the two frozen runs."
