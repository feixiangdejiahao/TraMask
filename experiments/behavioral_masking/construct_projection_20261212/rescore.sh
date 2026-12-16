#!/bin/bash
# Recheck frozen identifiers, named evidence and usage without Docker or model calls.
set -eu
test "$#" -eq 1
PYTHONPATH=.:src .venv/bin/python experiments/behavioral_masking/construct_projection_20261212/score.py "$1" \
  --reference-reviews research/construct_projection_20261212/reference.tsv \
  --phase results/behavioral_masking/20261212_construct_projection_n37_r01 results/behavioral_masking/20261212_construct_projection_eval_a_n13_r01,results/behavioral_masking/20261212_construct_projection_eval_b_n24_r01,results/behavioral_masking/20261212_construct_phase1_rebuilt_n1_r01 research/construct_projection_20261212/audit1a.tsv,research/construct_projection_20261212/audit1b.tsv,research/construct_projection_20261212/audit1c_rebuilt.tsv \
  --phase results/behavioral_masking/20261212_construct_revisit_public_n37_r01 results/behavioral_masking/20261212_construct_revisit_eval_n37_r01,results/behavioral_masking/20261212_construct_phase2_rebuilt_n1_r01 research/construct_projection_20261212/audit2a.tsv,research/construct_projection_20261212/audit2b.tsv,research/construct_projection_20261212/audit2c_rebuilt.tsv \
  --phase results/behavioral_masking/20261212_construct_pair_index_n37_r01 results/behavioral_masking/20261212_construct_pair_edit_eval_n37_r01 research/construct_projection_20261212/audit3a.tsv,research/construct_projection_20261212/audit3b.tsv,research/construct_projection_20261212/audit3c.tsv
