"""Report origins for a new panel. Frozen ablations require their matching source revision."""

from pathlib import Path

from experiments.behavioral_masking.ecgc_joint_20261216.provenance import main

ROOT = Path("results/behavioral_masking")
PANEL = ROOT / "20261216_ecgc_routes_checked_01_r02"


if __name__ == "__main__":
    main()
