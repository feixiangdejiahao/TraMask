"""Measure lost React imports in .jsx/.tsx programs among the frozen Top10 and hand-selected pairs."""

import argparse
import re
from functools import cache
from pathlib import Path

from report import DOC, save

from eviweave.anchors import _parser
from eviweave.artifacts import read_json
from eviweave.blobs import BlobStore
from experiments.behavioral_masking.combination_pool_20261215.project import POOL, read


def jsx(node):
    return node.type in ("jsx_element", "jsx_self_closing_element") or any(
        jsx(n) for n in node.named_children
    )


def imports(root):
    return [
        x
        for x in root.named_children
        if x.type == "import_statement"
        and re.match(
            rb"import\s+(?:React\b|\*\s+as\s+React\b).*?from\s+['\"]react['\"]",
            x.text,
            re.DOTALL,
        )
    ]


def scan():
    cards = read_json(DOC / "cards.json")
    for path in sorted(POOL.glob("S*/pool.pkl.gz")):
        sid = path.parent.name
        pool = read(path)
        chosen = {i for pair in pool["selected"] for i in pair}
        targeted = set(cards[sid][:2]) if sid in cards else set()
        js = [
            i
            for i in sorted(chosen | targeted)
            if pool["material"][i]["path"].endswith((".jsx", ".tsx"))
        ]
        if not js:
            continue
        manifest = cache(read_json)
        for i in js:
            item = pool["material"][i]
            filename, k = item["source"].split("#/source_versions/")
            source = manifest(Path(filename))["source_versions"][int(k)]
            raw = BlobStore(Path(filename).parent / "blobs").read(source["sha256"])
            parse = _parser(Path(item["path"]).suffix).parse
            before = parse(raw).root_node
            after = parse(item["text"].encode()).root_node
            present = imports(before)
            kept = imports(after)
            yield {
                "case": sid,
                "index": i,
                "top10": int(i in chosen),
                "study": int(i in targeted),
                "path": item["path"],
                "sha256": source["sha256"],
                "kind": item["kind"],
                "source_errors": int(before.has_error),
                "fragment_errors": int(after.has_error),
                "jsx": int(jsx(after)),
                "original": len(present),
                "retained": len(kept),
                "start": item["ranges"][0][0],
                "imports": " ".join(n.text.decode() for n in present),
            }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    args = p.parse_args()
    args.out.mkdir()
    save(args.out / "imports.tsv", list(scan()))
