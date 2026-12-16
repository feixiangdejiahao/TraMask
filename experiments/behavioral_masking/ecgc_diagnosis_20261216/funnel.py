"""Report origins for a new panel. Frozen ablations require their matching source revision."""

from pathlib import Path

from experiments.behavioral_masking.ecgc_joint_20261216.provenance import main

ROOT = Path("results/behavioral_masking")
STUDY = ROOT / "20261216_ecgc_paths_domain_r06"
BASE = ROOT / "20261216_ecgc_paths_coverage_r02/coverage.tsv"


if __name__ == "__main__":
    main()
