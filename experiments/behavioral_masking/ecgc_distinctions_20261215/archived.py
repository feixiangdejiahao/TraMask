"""Apply the same frozen algorithm to completed responses in a partial batch."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_paths_20261215.rank import run


def project(panel, out, drafts):
    out.mkdir()
    manifests = Path(read_json(panel / "batch.json")["manifests"])
    pools = read_json(panel / "sources.json")
    requests = {}
    for folder in drafts:
        for path in sorted(folder.glob("*/choices.json")):
            sid = path.parent.name
            assert sid not in requests
            manifest = Path(read_json(manifests / sid / "timings.json")["manifest"])
            run((sid, pools[sid], panel, None, out, folder, manifest, drafts[0]))
            requests[sid] = str(folder)
    write_json(out / "requests.json", requests)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("panel", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("drafts", type=Path, nargs="+")
    project(**vars(p.parse_args()))
