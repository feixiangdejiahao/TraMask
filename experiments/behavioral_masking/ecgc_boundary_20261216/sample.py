"""Choose one previously missed behavioral empty-pool delivery per author."""

import csv
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

root = Path("results/behavioral_masking")
stats = json.loads((root / "20261216_ecgc_reverse_panel_r12/summary.json").read_text())
groups = defaultdict(list)
with (root / "20261216_ecgc_audit_report_r03/cases.tsv").open() as fp:
    for row in csv.DictReader(fp, delimiter="\t"):
        key = row["key"]
        if (
            row["category"] == "behavioral"
            and row["old_any"] == "0"
            and stats[key]["candidates"] == 0
        ):
            groups[row["model"]].append(key)
sample = {
    m: sorted(keys, key=lambda k: hashlib.sha256(k.encode()).digest())
    for m, keys in sorted(groups.items())
}
with Path(sys.argv[1]).open("x") as out:
    json.dump(sample, out, indent=2)
print(*(keys[0] for keys in sample.values()))
