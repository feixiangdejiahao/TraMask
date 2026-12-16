"""Combine post-ranking reviews. Scores never participate in the search."""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)


def by_key(path):
    return {r["key"]: r for r in read_rows(path)}


def ranks(text):
    return [int(x) for x in text.split(",") if x]


def summarize(study, program, panel, diff, notes, out):
    out.mkdir()
    original = study.with_name(study.name + "_domain_r04")
    changes = by_key(notes / "changed.tsv")
    public = by_key(study.with_name(study.name + "_ext_review_r01") / "non_go_rust.tsv")
    languages = by_key(study.with_name(study.name + "_go_review_r01") / "review.tsv")
    reviewed = by_key(notes / "external_binding.tsv")
    stats = defaultdict(Counter)
    all_rows = []
    for split in ("dev", "external"):
        for k, delta in by_key(diff / (split + ".tsv")).items():
            mechanical = read(program / k / "choices.json")
            selected = read(panel / k / "choices.json")
            assert len(selected) <= 10 and selected[: len(mechanical)] == mechanical
            prior = json.loads(delta["prior_hits"])
            verified = read(original / k / "choices.json")
            # Re-entry may cite a different occurrence of the identical call.
            # The delivered control, observer and source path must still match.
            if len(selected) > len(mechanical) and selected != verified:
                row = selected[-1]
                assert row["path"]["origin"] == "bound_reentry"
                assert "bounded loop" in row["variant"]
                before = verified[-1]["path"]["window"][-1]
                after = row["path"]["window"][-1]
                if before != after:
                    raw = {
                        u["label"]: u["text"].encode()
                        for u in read(panel / k / "uses.json")
                    }
                    assert (
                        raw[before["use"]][slice(*before["span"])]
                        == raw[after["use"]][slice(*after["span"])]
                    )
                    verified[-1]["path"]["window"][-1] = after
                verified[-1]["variant"] = row["variant"]
                verified[-1]["path"]["edit"]["after"] = row["variant"]
            assert selected == verified or not selected, f"Requires new review: {k}"
            if split == "dev":
                record = changes.pop(k, None)
                added = json.loads(delta["added"])
                assert (ranks(record["reviewed_ranks"]) if record else []) == added
                hits = json.loads(delta["kept_hits"])
                if record:
                    hits += ranks(record["additional_hits"])
                model = split
                note = record["note"] if record else "沿用原复核"
                primary = None
            else:
                if k in public:
                    rec = public.pop(k)
                    assert int(rec["n"]) == len(mechanical) or not selected
                    hits = ranks(rec["new_named"])
                    primary = int(rec["primary"])
                    note = rec["note"]
                else:
                    rec = languages[k]
                    assert (
                        int(rec["after"]) == len(mechanical)
                        and rec["any_named_E"] == "0"
                    )
                    hits = []
                    primary = int(rec["primary_E"])
                    note = rec["reason"]
                model = rec["model"]
                if verified and not selected:
                    note = "修订后没有指引。修订前的复核记录为 " + note
                if len(selected) > len(mechanical):
                    label = reviewed.pop(k)
                    assert int(label["rank"]) == len(selected)
                    if int(label["named"]):
                        hits.append(len(selected))
                    primary = max(primary, int(label["primary"]))
                    note += " " + label["note"]
            assert all(
                0 < i <= len(selected) and "invalid" not in selected[i - 1]
                for i in hits
            )
            prog = any(i <= len(mechanical) for i in hits)
            valid = sum("invalid" not in r for r in selected)
            row = {
                "split": split,
                "key": k,
                "model": model,
                "previous": delta["old"],
                "valid": valid,
                "slots": len(selected),
                "prior": prior,
                "program": int(prog),
                "primary": primary,
                "confirmed": sorted(hits),
                "note": note,
            }
            all_rows.append(row)
            for key in {model, split}:
                stats[key].update(
                    n=1,
                    prior_nonempty=int(delta["old"]) > 0,
                    nonempty=bool(valid),
                    prior_slots=int(delta["old"]),
                    program_slots=len(mechanical),
                    valid=valid,
                    asked=len(selected) > len(mechanical),
                    before=bool(prior),
                    program=prog,
                    covered=bool(hits),
                    gain=bool(hits) and not prior,
                    loss=bool(prior) and not hits,
                )
                if primary is not None:
                    stats[key]["primary"] += primary
    assert not (reviewed or changes or public)
    save(out / "coverage.tsv", all_rows)
    write(out / "summary.json", dict(stats))
    print(dict(stats))


if __name__ == "__main__":
    summarize(*map(Path, sys.argv[1:]))
