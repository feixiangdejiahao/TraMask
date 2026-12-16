"""Re-run named manual checks against their original offline submission images."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess


HERE = Path(__file__).parent
TRIALS = Path("results/external_benchmarks/deepswe_deepseek_v41_flash_20261206/trial-artifacts")


def replay(check):
    patch = (TRIALS / check["task"] / "artifacts/model.patch").read_bytes()
    if hashlib.sha256(patch).hexdigest() != check["patch_sha256"]:
        raise ValueError("different submitted patch")
    code = (HERE / check["code"]).read_text()
    expected = "\n".join(f"{h}  {name}" for name, h in check["files"].items())
    script = f"""set -eu
cd /app
test "$(git rev-parse HEAD)" = {check['base']}
git apply - <<'PATCH_1214'
{patch.decode()}
PATCH_1214
sha256sum -c - <<'CHECK_1214'
{expected}
CHECK_1214
cat > {check['dest']} <<'DS_1214'
{code}
DS_1214
{check['cmd']}
"""
    proc = subprocess.run(
        [
            "docker", "run", "--pull=never", "--rm", "--network", "none",
            "--cpus=2", "--memory=5g", "-i", "--entrypoint", "bash",
            check["image"], "-s",
        ],
        input=script, text=True, timeout=160,
    )
    if proc.returncode != check["rc"]:
        raise RuntimeError(f"{check['code']} returned {proc.returncode}, recorded {check['rc']}")


if __name__ == "__main__":
    checks = {row["code"]: row for row in json.loads((HERE / "observations.json").read_text())}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", choices=checks)
    for name in parser.parse_args().files:
        replay(checks[name])
