"""Offline evaluation only. Two patches in separate disposable base containers."""

import json
from pathlib import Path
import subprocess
import sys

root = Path("results/behavioral_masking")
case = json.loads(
    (
        root / "20261109_combination_alternatives_n88_r01/cases/S030/case.json"
    ).read_text()
)
source = Path(sys.argv[2]).resolve()
out = Path(sys.argv[1])
out.mkdir()
submitted = (
    root
    / "20261110_sio_material_pilot_n88_r01/main/collection/cases/S030/replay/inputs/model.patch"
)
assert submitted.read_bytes() == Path(case["patch"]).read_bytes()
patches = {
    "D": submitted,
    "R": Path(case["task_directory"]) / "solution/solution.patch",
}
for side, patch in patches.items():
    argv = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--cpus=1",
        "--memory=2g",
    ]
    for name, file in [("check_stream.py", source), ("submission.patch", patch)]:
        argv += ["--mount", f"type=bind,src={file.resolve()},dst=/{name},readonly"]
    argv += [
        "--entrypoint",
        "/bin/bash",
        case["image"],
        "-c",
        'set -eu\ncd /app\ntest "$(git rev-parse HEAD)" = "$1"\ngit apply --whitespace=nowarn /submission.patch\npython - < /check_stream.py',
        "audit",
        case["base_commit"],
    ]
    with (out / f"{side}.jsonl").open("x") as log:
        subprocess.run(argv, check=True, stdout=log, timeout=60)
