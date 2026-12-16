"""Trace edits before coalescing and measure the marginal effect of prior pair edges."""

import json
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

from eviweave import path_selection as ps
from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs
from experiments.behavioral_masking.ecgc_enumeration_20261216.report import signature


def replay(job):
    key, folder, output = job
    before = folder / key
    stats = read_json(before / "stats.json")
    expected = read_json(before / "choices.json")
    args, manifest, observations = inputs(key, True)
    assert not observations and manifest is None
    keep = ps._representatives
    edits = []
    pairs = []
    prior = args[3]

    def trace(index, proposals):
        names = {index.programs[i]["id"]: label for label, i in index.ids.items()}
        flows = {
            (at[0], b[0])
            for at, links in index.joins.items()
            for _, others in links
            for b in others
        }
        for p in prior:
            a, b = names.get(p["A"]), names.get(p["B"])
            pairs.append([a, b, int((a, b) in flows)])
        edits.extend(proposals)
        return keep(index, proposals)

    questions = []

    def snap(system, text):
        questions.append(dict(system=system, text=text))

    study = {}
    with patch.object(ps, "_representatives", trace):
        selected = ps.select(
            *args,
            observed=observations,
            issues=[],
            study=study,
            callback_check=CallbackCheck(None),
            prepare=snap,
        )
    assert len(edits) == stats["candidates"]
    assert json.loads(json.dumps(selected)) == expected
    assert json.loads(json.dumps(study["program"])) == read_json(
        before / "program.json"
    )
    assert json.loads(json.dumps(args[0]["uses"])) == read_json(before / "uses.json")
    assert questions == (
        [read_json(before / "question.json")] if stats["question"] else []
    )
    text = questions[0]["text"] if questions else ""
    visible = [
        u["label"]
        for u in args[0]["uses"]
        if f"\n{u['label']} {u['path']} {u['name']}\n" in text
        or f"[{u['label']}] {u['path']} " in text
    ]
    ranks = {ps._experiment(c): c["rank"] for c in selected}
    pool = {ps._experiment(c): i for i, c in enumerate(study["program"], 1)}
    unique = {ps._experiment(c): c for c in edits}
    assert ranks.keys() <= pool.keys() <= unique.keys()
    flat = []
    for item, c in unique.items():
        p = c["path"]
        d = p["decision"]
        flat.append(
            dict(
                key=key,
                stage="top" if item in ranks else "tail" if item in pool else "merged",
                pool=pool.get(item),
                rank=ranks.get(item),
                generator=c["generator"],
                host=c["host"],
                donor=c["donor"],
                operation=d["operation"],
                slot=p["slot"],
                consumer=d["consumer"],
                change=json.dumps(c["joint"]["change"][2:], ensure_ascii=False),
                observer=d["observer"],
                variant=c["variant"],
                read=c["read"],
            )
        )
    alt = {}
    changed = ps.select(
        *args[:3],
        [],
        *args[4:],
        observed=observations,
        issues=[],
        study=alt,
        callback_check=CallbackCheck(None),
    )
    ordered = [signature(c) for c in selected]
    test = [signature(c) for c in changed]
    write_json(
        output / key / "ablation.json",
        dict(
            pairs=pairs,
            visible=visible,
            preserved=[i for i, t in enumerate(ordered, 1) if t in test],
            changed=changed,
        ),
    )
    return dict(
        key=key,
        raw=len(edits),
        experiments=len(unique),
        pool=len(pool),
        top=len(selected),
        prior=len(pairs),
        aligned=sum(bool(a and b) for a, b, _ in pairs),
        flows=sum(f for _, _, f in pairs),
        visible_pairs=sum(a in visible and b in visible for a, b, _ in pairs),
        visible_flows=sum(a in visible and b in visible and f for a, b, f in pairs),
        question=int(stats["question"]),
        cards=len(visible),
        paths=len(re.findall(r"^R\d+ ", text, re.M)),
        no_prior_raw=alt["raw"],
        no_prior_pool=len(alt["program"]),
        no_prior_n=len(changed),
        pool_change=int(pool.keys() != {ps._experiment(c) for c in alt["program"]}),
        changed_order=int(ordered != test),
        changed_members=int(set(ordered) != set(test)),
        common=len(set(ordered) & set(test)),
    ), flat


if __name__ == "__main__":
    folder, output = map(Path, sys.argv[1:])
    output.mkdir()
    jobs = [
        (k, folder, output)
        for k, st in read_json(folder / "summary.json").items()
        if st["external"]
    ]
    with ProcessPoolExecutor(5) as pool:
        results = list(pool.map(replay, jobs))
    save(output / "trace.tsv", [c for c, _ in results])
    save(output / "edits.tsv", [e for _, r in results for e in r])
