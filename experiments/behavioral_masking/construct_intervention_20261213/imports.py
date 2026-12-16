"""One ES module diagnostic per native D0 attempt, with first-request line numbers.

same_binding means the exact failing export and path occurred in the request.
possible_recombination requires the named export on another module and the
target module with a different binding. Neither category implies causation.
"""

import argparse
import csv
import posixpath
import re
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json

MISSING = (
    re.compile(
        r"""The requested module ['"](?P<module>[^'"]+)['"] does not provide an export named ['"](?P<name>[^'"]+)['"]"""
    ),
    re.compile(
        r"""Named export ['"](?P<name>[^'"]+)['"] not found\. The requested module ['"](?P<module>[^'"]+)['"]"""
    ),
    re.compile(
        r"""No matching export in ['"](?P<module>[^'"]+)['"] for import ['"](?P<name>[^'"]+)['"]"""
    ),
)
# Match literal imports in incomplete excerpts as well as executable JS/TS.
IMPORT = re.compile(
    r"""^[ \t]*[-+]?[ \t]*import\s+(?P<spec>[\w$]*(?:\s*,)?\s*(?:\{[^}]*\}|\*\s+as\s+[\w$]+)?)\s*from\s*['"](?P<module>[^'"]+)['"]""",
    re.MULTILINE,
)
DYNAMIC = re.compile(r"""\b(?:import|require)\(\s*['"](?P<module>[^'"]+)['"]""")
BLOCK = re.compile(
    r"^(?:--- (?:(?:U\d+|P\d+\.[AB](?: = P\d+\.[AB])*) \w+ )?(?P<file>\S+).*"
    r"|\[step \d+,.*|[A-Z][A-Z ]+(?:\(.*\))?)$",
    re.MULTILINE,
)


def resolve(path, filename):
    if path.startswith(".") and filename:
        return posixpath.normpath(posixpath.join(posixpath.dirname(filename), path))
    return path


def bindings(text, filename):
    for m in IMPORT.finditer(text):
        spec = m["spec"].strip()
        path = resolve(m["module"], filename)
        if not spec.startswith(("{", "*")):
            yield path, "default", m
        if "{" in spec:
            for field in spec.split("{")[1].split("}")[0].split(","):
                if field.strip():
                    yield path, field.strip().split()[0], m
        elif "*" in spec:
            yield path, "*", m


def precedents(prompt, module, name):
    seen = {"same_binding": [], "other_module": [], "other_binding": []}
    blocks = list(BLOCK.finditer(prompt))
    for i, block in enumerate(blocks):
        end = blocks[i + 1].start() if i + 1 < len(blocks) else len(prompt)
        src = prompt[block.end() : end]
        filename = posixpath.join("/app", block["file"]) if block["file"] else ""
        examples = list(bindings(src, filename))
        examples.extend(
            (resolve(m["module"], filename), "dynamic", m)
            for m in DYNAMIC.finditer(src)
        )
        for path, symbol, match in examples:
            if path != module and (symbol != name or symbol == "default"):
                continue
            kind = (
                "other_module"
                if path != module
                else ("same_binding" if symbol == name else "other_binding")
            )
            line = 1 + prompt.count("\n", 0, block.end() + match.start())
            seen[kind].append(f"L{line} {block[0][:65]} | {symbol} from {path}")
    return seen


def analyze(run):
    suite = read_json(run / "plan/plan.json").get("method") == "grounded_suite"
    results = sorted(
        (run / "gen/cases").glob(
            "*/agentic_construct/exec/slot_*/exec/*/native_delivered/result.json"
        )
    )
    if not results:
        raise ValueError(f"no D0 results in {run}")
    rows, n_output = [], 0
    for result in results:
        native = result.parent
        if read_json(result)["execution"] is None:
            continue
        output = (native / "container/calls/test/output.bin").read_text(
            errors="replace"
        )
        n_output += 1
        failure = next((m for regex in MISSING if (m := regex.search(output))), None)
        if not failure:
            continue
        slot = native.parents[2]
        dest = read_json(native / "plan.json")["files"][0]["destination"]
        code = (native.parent / "probe_run.txt").read_text()
        sid = slot.parents[2].name
        req = (
            run / "plan/cases" / sid / "design/request.json"
            if suite
            else slot / "agent/turn_01_request.json"
        )
        prompt = read_json(req)["messages"][1]["content"]
        module, name = resolve(failure["module"], dest), failure["name"]
        stmt = next(
            (
                m[0].strip()
                for p, n, m in bindings(code, dest)
                if (p, n) == (module, name)
            ),
            "",
        )
        seen = precedents(prompt, module, name)
        if not stmt:
            tag = "not_matched_in_probe"
        elif seen["same_binding"]:
            tag = "same_binding"
        elif seen["other_module"] and seen["other_binding"]:
            tag = "possible_recombination"
        elif seen["other_module"]:
            tag = "name_only"
        elif seen["other_binding"]:
            tag = "module_only"
        else:
            tag = "no_import_precedent"
        rows.append(
            {
                "run": run.name,
                "case": sid,
                "slot": int(slot.name[5:]),
                "category": tag,
                "module": module,
                "symbol": name,
                "statement": stmt,
                **{k: " | ".join(v) for k, v in seen.items()},
                "probe": str(native.parent / "probe_run.txt"),
                "request": str(req),
                "diagnostic": failure[0],
                "result": str(result),
            }
        )
    return rows, {
        "attempts": len(results),
        "test_outputs": n_output,
        "diagnostics": len(rows),
        "categories": dict(Counter(r["category"] for r in rows)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    summaries, rows = {}, []
    for run in args.runs:
        records, summary = analyze(run)
        summaries[str(run)] = summary
        rows.extend(records)
    args.out.mkdir(parents=True)
    write_json(args.out / "summary.json", summaries)
    if rows:
        with (args.out / "imports.tsv").open("w") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0], delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
