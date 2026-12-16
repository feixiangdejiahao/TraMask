"""Before scoring, freeze a balanced sample of archived calls from other projects."""

import argparse
import csv
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import (
    ACCEPTANCE,
    bind,
    message,
)
from experiments.behavioral_masking.ecgc_distinctions_20261215.transfer import (
    INDEX,
    materials,
)


def sample(cohort):
    root = Path("research/observation_ranking_20261214")
    eligible = read_json(cohort / "trials.json")
    for model, label in [
        ("deepseek-v4.1-flash-1017", "deepseek"),
        ("glm-5-3-flash", "glm"),
        ("gpt-6-luna", "luna"),
    ]:
        with (root / label / "criteria.tsv").open() as f:
            clear = {
                r["patch_sha256"]
                for r in csv.DictReader(f, delimiter="\t")
                if r["status"] == "clear"
            }
        for active in (True, False):
            cells = [
                r
                for r in eligible
                if r["model"] == model
                and r["group"] == "new_repository"
                and r["patch"] in clear
                and bool(r["contrasts"]) == active
            ]
            for r in sorted(cells, key=lambda r: r["patch"])[:2]:
                yield r["trial"]


def run(cohort, out, responses):
    out.mkdir()
    by_trial = {i["trial"]: i for i in read_json(INDEX)}
    mapping = {}
    for trial in sample(cohort):
        _, _, programs, sites, prior, ws, issue, _ = materials(by_trial[trial])
        text = ACCEPTANCE + "\n\n" + redact(message(issue, ws))
        key = sha256(text.encode()).hexdigest()[:9]
        mapping[key] = trial
        folder = out / key
        folder.mkdir()
        if responses is None:
            (folder / "input.txt").write_text(text)
            print(key, len(text))
        else:
            assert (responses / key / "input.txt").read_text() == text
            draft = bind(ws, read_json(responses / key / "proposals.json"))
            issues = []
            # This historical pool has no additional checked-out interface files.
            rows = select(
                ws,
                programs,
                sites,
                prior,
                issue,
                (),
                lambda draft=draft: draft,
                issues=issues,
                observed={},
            )
            write_json(folder / "choices.json", rows)
            write_json(folder / "issues.json", issues)
            write_json(folder / "uses.json", ws["uses"])
            write_json(folder / "draft.json", draft)
    write_json(out / "batch.json", {"mapping": mapping, "cohort": str(cohort)})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cohort", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--responses", type=Path)
    run(**vars(p.parse_args()))
