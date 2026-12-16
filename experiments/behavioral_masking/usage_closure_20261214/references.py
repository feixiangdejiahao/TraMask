"""Archive public documents cited by the frozen trials and replay local retrieval."""

import argparse
import gzip
import hashlib
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from eviweave.artifacts import read_json, write_json
from eviweave.cited_examples import BUDGET, choose, citations, passages
from eviweave.program_ranking import _terms
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    TASKS,
    TRIALS,
    read,
)

COHORT = ROOT.with_name("20261214_usage_closure_snapshot_r01")


def inputs():
    # Only the snapshot names identify trials. Source text comes from HEAD.
    names = {p.name.removesuffix(".json.gz") for p in COHORT.glob("*.json.gz")}
    rows = [c for c in read_json(TRIALS / "trials.json") if c["trial"] in names]
    assert len(rows) == len(names) == 93
    for case in sorted(rows, key=lambda c: c["trial"]):
        trial = case["trial"]
        issue = (TASKS / case["task"] / "instruction.md").read_text()
        state = read(TRIALS / case["model"] / (trial + ".json.gz"))["state"]
        initial = state["initial"]
        yield trial, issue, initial, citations(issue, initial)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fetch(url, out):
    response = httpx.get(url, timeout=30)
    response.raise_for_status()
    data = response.content
    name = digest(data) + ".html.gz"
    (out / name).write_bytes(gzip.compress(data, mtime=0))
    return {
        "url": url,
        "html": name,
        "bytes": len(data),
        "sha256": digest(data),
        "retrieved": datetime.now(timezone.utc).isoformat(),
        "last_modified": response.headers.get("Last-Modified"),
    }


def archive(urls, out):
    with ThreadPoolExecutor(4) as pool:
        docs = list(pool.map(lambda u: fetch(u, out), sorted(urls)))
    write_json(out / "archive.json", docs)
    return docs


def normalize(raw):
    """Archive visible article blocks with headings and indented, unwrapped code."""
    soup = BeautifulSoup(raw.decode(), "lxml")
    body = (
        soup.find("article")
        or soup.select_one("main, [role=main]")
        or soup.find("h1").parent
    )
    for element in body.select(
        "nav, aside, footer, script, style, details:not([open])"
    ):
        element.decompose()
    blocks = []
    for element in body.select("h1,h2,h3,h4,h5,h6,p,li,pre,tr"):
        tag = element.name
        if tag == "li" and element.find(["p", "li", "pre"]):
            continue
        if tag == "pre":
            text = "\n".join(
                "    " + line for line in element.get_text().strip("\n").splitlines()
            )
        elif tag == "tr":
            text = " | ".join(
                " ".join(c.get_text().split()) for c in element.find_all(["td", "th"])
            )
        else:
            if element.find_parent(["tr", "pre"]):
                continue
            text = " ".join(element.get_text().split())
            if tag.startswith("h"):
                text = "#" * int(tag[1]) + " " + text.rstrip("¶").strip()
        if text:
            blocks.append(text)
    return "\n\n".join(blocks)


def select(out, docs, cohort):
    papers = {}
    manifest = []
    for doc in docs:
        raw = gzip.decompress((out / doc["html"]).read_bytes())
        assert digest(raw) == doc["sha256"]
        body = normalize(raw)
        papers[doc["url"]] = body
        manifest.append(
            dict(
                **doc,
                normalized_sha256=digest(body.encode()),
                normalized_bytes=len(body.encode()),
            )
        )
    write_json(out / "papers.json", papers)
    write_json(out / "manifest.json", manifest)

    trials = {}
    for trial, issue, initial, refs in cohort:
        evidence = {
            url: {
                "terms": sorted(_terms(issue) & _terms(urlsplit(url).path)),
                "locations": {
                    p: [
                        n
                        for n, line in enumerate(initial[p].splitlines(), 1)
                        if url in line
                    ]
                    for p in files
                },
            }
            for url, files in refs.items()
        }
        ranked = passages(issue, refs, papers)
        candidate = choose(ranked)
        selected = None
        if candidate:
            url, spans = candidate
            raw = papers[url].encode()
            excerpt = "\n".join(raw[a:b].decode() for a, b in spans)
            assert len(excerpt.encode()) <= BUDGET
            selected = {
                "url": url,
                "spans": spans,
                "bytes": len(excerpt.encode()),
                "sha256": digest(excerpt.encode()),
            }
            (out / (trial + ".txt")).write_text(excerpt)
            print(trial, selected["bytes"], url)
        trials[trial] = {
            "issue_sha256": digest(issue.encode()),
            "citations": evidence,
            "candidates": ranked,
            "selected": selected,
        }
    write_json(out / "trials.json", trials)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("out", type=Path)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--archive", type=Path, help="offline replay using a prior HTML archive"
    )
    mode.add_argument(
        "--fetch", action="store_true", help="create a new archive using HTTPS GET"
    )
    args = cli.parse_args()
    cohort = list(inputs())
    urls = {url for _, _, _, refs in cohort for url in refs}
    args.out.mkdir()
    if args.fetch:
        docs = archive(urls, args.out)
    else:
        docs = read_json(args.archive / "archive.json")
        assert {doc["url"] for doc in docs} == urls
        for doc in docs:
            shutil.copyfile(args.archive / doc["html"], args.out / doc["html"])
        write_json(args.out / "archive.json", docs)
    select(args.out, docs, cohort)
