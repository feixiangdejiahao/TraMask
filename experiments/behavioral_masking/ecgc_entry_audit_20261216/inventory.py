"""Conservative literal-name scan and exact function comparisons, excluding archives."""

import ast
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path


def main(out):
    out.mkdir()
    roots = ["src", "scripts", "experiments", "research", "tests"]
    names = {k: Counter() for k in roots}
    defs = []
    bodies = defaultdict(list)
    for root in roots:
        for f in sorted(Path(root).rglob("*.py")):
            text = f.read_text()
            names[root].update(re.findall(r"\b[A-Za-z_]\w*\b", text))
            if root != "src" or f.parts[1] != "eviweave":
                continue
            for node in ast.parse(text).body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                info = {
                    "path": str(f),
                    "line": node.lineno,
                    "name": node.name,
                    "lines": node.end_lineno - node.lineno + 1,
                }
                defs.append(info)
                doc = ast.get_docstring(node)
                body = node.body[1:] if doc is not None else node.body
                key = (ast.dump(node.args), tuple(map(ast.dump, body)))
                if node.end_lineno - body[0].lineno >= 4:
                    bodies[key].append(info)
    for row in defs:
        for k in roots:
            row[k] = names[k][row["name"]] - int(k == "src")
    # A clean inventory has no findings but retains the same table schema.
    columns = ["path", "line", "name", "lines", *roots]

    def save(path, rows, fields=columns):
        with path.open("x") as target:
            writer = csv.DictWriter(target, fields, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)

    save(out / "definitions.tsv", defs)
    save(out / "unreferenced.tsv", [r for r in defs if not any(r[k] for k in roots)])
    save(
        out / "only_tests.tsv",
        [r for r in defs if r["tests"] and not any(r[k] for k in roots[:-1])],
    )
    save(
        out / "same_body.tsv",
        [
            {"group": i, **r}
            for i, group in enumerate((g for g in bodies.values() if len(g) > 1), 1)
            for r in group
        ],
        ["group", *columns],
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
