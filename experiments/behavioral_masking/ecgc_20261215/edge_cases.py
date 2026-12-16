"""Offline edge audits, never imported by proposal or ranking.

S062 is inventoried *only* from the seven approved in-memory Buffer projections.
S044's public compiler probe is derived from its issue and submitted typing
examples before opening any verifier evidence. Compilation diagnostics belong
to source sites, not to the runtime tests skipped because the build failed.
"""

import argparse
import csv
import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BM = Path("results/behavioral_masking")
PROJECTION = BM / "20261120_oracle_cohort_n88_r01/model_inputs/S062"
PUBLIC = (
    BM / "20261110_sio_material_pilot_n88_r01/main/collection/cases/S044/replay/inputs"
)
META = BM / "20261109_combination_alternatives_n88_r01/cases/S044/case.json"
EVAL = Path("results/failure_analysis/20261021_counterfactual_gap_n211_r01")
TS_DIAG = re.compile(
    r"^test/node/src/([\w.-]+)\((\d+),(\d+)\): error (TS\d+): (.+)$", re.MULTILINE
)


def read(path):
    return json.loads(path.read_text())


def table(path, rows):
    with path.open("x", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=rows[0], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def inventory(destination):
    rows = []
    for file in sorted(PROJECTION.glob("rank_*.json")):
        doc = read(file)
        assert doc["submitted_patch"] == "" and doc["input_scope"]
        for side in ("A", "B"):
            text = doc[side]["text"]
            names = (
                "Buffer",
                "set_watermarks",
                "add",
                "get",
                "high_water",
                "low_water",
                "over_high_water",
                "under_low_water",
            )
            apis = [name for name in names if re.search(rf"\b{name}\b", text)]
            rows.append(
                {
                    "pair": f"P{doc['rank']}.{side}",
                    "source": str(file),
                    "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
                    "buffer_names": ",".join(apis),
                    "bytes": len(text.encode()),
                }
            )
    table(destination / "S062.tsv", rows)
    return {
        "pairs": len(rows) // 2,
        "distinct_projected_texts": len({r["content_sha256"] for r in rows}),
        "scope": "Only approved projections for isolated in-memory Buffer properties. No additional repository material recovered.",
    }


def public_typing_probe(out):
    issue = (PUBLIC / "instruction.md").read_text()
    patch = (PUBLIC / "model.patch").read_text()
    names = re.findall(
        r"`(\w+)`", re.search(r"ranking accessors \(([^)]+)\)", issue)[1]
    )
    # The request explicitly names sum<O> as the donor. Select the argument
    # type and the ranking calls from examples in the submitted patch.
    assert "`sum<O>`" in issue
    donor = re.search(r"eb\.fn\.sum(<\w+>)\('age'\)", patch)
    lines = [
        "import { Kysely } from '../../..'",
        "declare const db: Kysely<{person: {age: number}}>",
        "",
    ]
    calls = [donor[0]]
    for name in names:
        call = re.search(rf"eb\.fn\.{name}(\(\d*\))", patch)[0]
        calls.extend([call, call.replace("(", donor[1] + "(")])
    for expr in calls:
        lines.append(f"db.selectFrom('person').select(eb => {expr}.as('result'))")
    path = out / "public-types.ts"
    path.write_text("\n".join(lines) + "\n")
    return path, names


# In independent, disposable base-image containers. Do not run JavaScript
# emitted by a failed TypeScript build. Do not read the reference patch text.
COMMAND = """
set -eu
cd /app
test "$(git rev-parse HEAD)" = "$1"
git apply --whitespace=nowarn /submission.patch
pnpm build
cp /public-types.ts test/node/src/public-types.ts
for mode in public verifier; do
    if [ "$mode" = verifier ]; then
        mv test/node/src/public-types.ts /tmp/public-types.ts
        git apply --whitespace=nowarn /verifier.patch
    fi
    echo "== start $mode =="
    status=0
    pnpm test:node:build || status=$?
    echo "== exit $status =="
done
"""


def compile_side(meta, test, probe, side, patch):
    cmd = [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "--network=none",
        "--cpus=2",
        "--memory=8g",
    ]
    for name, src in (
        ("submission.patch", patch),
        ("public-types.ts", probe),
        ("verifier.patch", test),
    ):
        cmd.extend(["--mount", f"type=bind,src={src.resolve()},dst=/{name},readonly"])
    cmd.extend(
        [
            "--entrypoint",
            "/bin/bash",
            meta["image"],
            "-c",
            COMMAND,
            "audit",
            meta["base_commit"],
        ]
    )
    log = probe.parent / f"{side}.log"
    with log.open("x") as stream:
        subprocess.run(
            cmd, check=True, stdout=stream, stderr=subprocess.STDOUT, timeout=360
        )
    runs = re.findall(
        r"== start (\w+) ==\n(.*?)== exit (\d+) ==", log.read_text(), re.DOTALL
    )
    assert [name for name, _, _ in runs] == ["public", "verifier"]
    results = {}
    for name, raw, rc in runs:
        diagnostics = TS_DIAG.findall(raw)
        assert int(rc) == (2 if diagnostics else 0), (log, name, rc)
        results[name] = diagnostics
    return results


def audit(out):
    out.mkdir()
    scoped = inventory(out)
    probe, names = public_typing_probe(out)
    meta = read(META)
    test_dir = EVAL / "evaluation_tests" / meta["task"]
    test = test_dir / "test.patch"
    actual = EVAL / "evaluation" / meta["trial"]
    assert (PUBLIC / "model.patch").read_bytes() == Path(meta["patch"]).read_bytes()
    assert (PUBLIC / "instruction.md").read_bytes() == Path(meta["issue"]).read_bytes()
    assert test.read_bytes() == Path(meta["verifier_patch"]).read_bytes()
    patches = {
        "D": PUBLIC / "model.patch",
        "R": Path(meta["task_directory"]) / "solution/solution.patch",
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            s: pool.submit(compile_side, meta, test, probe, s, patch)
            for s, patch in patches.items()
        }
        reports = {s: f.result() for s, f in futures.items()}

    named = read(test_dir / "config.json")["f2p_node_ids"]
    ctrf = read(actual / "ctrf.json")["results"]["tests"]
    missing = [
        t["name"].removeprefix("[f2p] ")
        for t in ctrf
        if t["status"] == "failed" and t["message"].startswith("missing from report")
    ]
    assert sorted(named) == sorted(missing)
    original = TS_DIAG.findall((actual / "test-stdout.txt").read_text())
    assert original and original == reports["D"]["verifier"]
    assert reports["R"] == {"public": [], "verifier": []}

    # This verifier creates a new source file in a single hunk.
    src = (
        test.read_text()
        .split("+++ b/test/node/src/window-frame.test.ts\n")[1]
        .splitlines()
    )
    assert src[0].startswith("@@ -0,0 +1,") and all(x.startswith("+") for x in src[1:])
    lines = [x[1:] for x in src[1:]]
    mappings = []
    for file, line, col, code, message in original:
        assert file == "window-frame.test.ts" and code == "TS2558"
        i = int(line) - 1
        site = lines[i]
        function = re.search(r"eb\.fn\.(\w+)<$", site[: int(col) - 1])[1]
        assert function in names
        # Require the reported line to fall inside this test's body.
        start = max(j for j in range(i) if lines[j].lstrip().startswith("it('"))
        indent, title = re.match(r"^( *)it\('(.+?)',", lines[start]).groups()
        assert all(
            line.startswith(indent + "  ") for line in lines[start + 1 : i + 1] if line
        )
        ids = [name for name in named if name.endswith(" " + title)]
        assert ids and lines.count(lines[start]) == 1
        mappings.append(
            {
                "line": line,
                "column": col,
                "diagnostic": code,
                "method": function,
                "test": title,
                "associated_ids": len(ids),
                "ids": " | ".join(ids),
            }
        )
    table(out / "S044.tsv", mappings)

    public = probe.read_text().splitlines()
    reproduction = []
    for file, line, col, code, message in reports["D"]["public"]:
        assert file == probe.name and code == "TS2558"
        reproduction.append(
            re.search(r"eb\.fn\.(\w+)<$", public[int(line) - 1][: int(col) - 1])[1]
        )
    assert sorted(reproduction) == sorted(names)
    summary = {
        "S062": scoped,
        "S044": {
            "verifier": str(actual),
            "f2p_missing": len(missing),
            "runtime_failures_observed": 0,
            "compiler_diagnostics_reproduced": len(original),
            "associated_ids_not_individual_failures": sum(
                m["associated_ids"] for m in mappings
            ),
            "compiled_public_controls": 1 + len(names),
            "public_explicit_type_argument_errors": reproduction,
            "reference_compile_errors": 0,
            "scope": "TypeScript compilation only. No runtime or SQL-behavior inference. The hand-authored public probe is not a ranked candidate.",
        },
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    audit(parser.parse_args().out)
