"""Offline perturbation of the upstream selector, separate from scoring.

The drafts remain frozen. Edited uses never inherit a process receipt. Compare
against a paired control with that use's receipt removed in both arms.
"""

import argparse
import csv
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile
from experiments.behavioral_masking.combination_pool_20261215.project import (
    read as load,
)
from experiments.behavioral_masking.ecgc_20261215.selection import select


@dataclass
class Inputs:
    workspace: dict
    programs: list
    sites: list
    prior: list
    issue: str
    sources: list
    draft: list
    observed: dict

    def run(self):
        study = {}
        issues = []
        rows = select(
            self.workspace,
            self.programs,
            self.sites,
            self.prior,
            self.issue,
            self.sources,
            lambda: self.draft,
            issues=issues,
            observed=self.observed,
            study=study,
        )
        return {
            "rows": rows,
            "issues": issues,
            "raw": study["raw"],
            "needs_contract": study["needs_contract"],
        }

    def edit_versions(self, labels, change):
        # Historical copies of the same body are interchangeable after deduplication.
        modified, edits = self, []
        for label in labels:
            _, modified, edit = modified.edit_body(label, change)
            edits.append(edit)
        return replace(self, observed=modified.observed), modified, edits

    def edit_body(self, label, change):
        ws = self.workspace
        j = int(label[1:]) - 1
        i = ws["indices"][j]
        assert ws["uses"][j]["label"] == label and not self.programs[i]["parts"]
        use = self.programs[i]
        original = use["text"]
        updated = change(original)
        assert original != updated
        delta = len(updated.encode()) - len(original.encode())
        start, end = use["body_range"]
        offset = 0
        ranges = []
        for lo, hi in use["ranges"]:
            if lo <= start and end <= hi:
                left = offset + start - lo
                right = offset + end - lo
                assert original.encode()[:left] == updated.encode()[:left]
                assert original.encode()[right:] == updated.encode()[right + delta :]
                hi += delta
            elif lo >= end:
                lo += delta
                hi += delta
            ranges.append([lo, hi])
            offset += hi - lo + 1
        assert offset - 1 == len(updated.encode())
        edited = dict(use, text=updated, ranges=ranges, body_range=[start, end + delta])
        programs, sites, entries = (
            self.programs.copy(),
            self.sites.copy(),
            ws["uses"].copy(),
        )
        programs[i] = edited
        entries[j] = dict(
            entries[j], text=updated, ranges=ranges, body_range=edited["body_range"]
        )
        sites[i] = operation_sites(program_profile(edited, collect_material_facts=True))
        assert not sites[i]["issues"]
        control = replace(
            self, observed={k: v for k, v in self.observed.items() if k != i}
        )
        modified = replace(
            control, workspace=dict(ws, uses=entries), programs=programs, sites=sites
        )
        return control, modified, {"label": label, "before": original, "after": updated}


def panel_case(panel, observed, sid):
    cfg = read(panel / "batch.json")
    pool = load(Path(read(panel / "sources.json")[sid]) / "pool.pkl.gz")
    programs = pool["material"]
    for k, uid in read(observed / sid / "ids.json").items():
        assert programs[int(k)]["id"] == uid
    manifest = Path(read(Path(cfg["manifests"]) / sid / "timings.json")["manifest"])
    return Inputs(
        read(panel / sid / "workspace.json"),
        programs,
        pool["sites"],
        pool["prior"],
        pool["issue"],
        list(interface_sources(programs, BlobStore(manifest.parent / "blobs"))),
        read(Path(cfg["fixed"]) / sid / "choices.json"),
        {int(k): v for k, v in read(observed / sid / "observed.json").items()},
    )


def changes(sid, case):
    if sid == "S043":
        yield (
            "temporary_filters",
            True,
            case.edit_versions(
                ("U7", "U16"),
                lambda s: s.replace(
                    "world.query(Added(Likes));",
                    "const beforeFilter = Added(Likes); world.query(beforeFilter);",
                    1,
                ).replace(
                    "const traitLevel = world.query(Added(Likes));",
                    "const afterFilter = Added(Likes); const traitLevel = world.query(afterFilter);",
                ),
            ),
        )
        yield (
            "receiver_alias",
            True,
            case.edit_versions(
                ("U7", "U16"),
                lambda s: s.replace(
                    "const Added = createAdded();",
                    "const Added = createAdded(); const db = world;",
                ).replace("world.query(", "db.query("),
            ),
        )
        yield (
            "no_event",
            False,
            case.edit_versions(
                ("U7", "U16"),
                lambda s: s.replace(
                    "person.add(Likes(alice)); // non-first addition", "const noOp = 0;"
                ),
            ),
        )
        yield (
            "comment_only",
            False,
            case.edit_versions(
                ("U7", "U16"),
                lambda s: s.replace(
                    "person.add(Likes(alice));", "// person.add(Likes(alice));"
                ),
            ),
        )
        yield (
            "no_grouping",
            False,
            case.edit_versions(
                ("U12", "U20"),
                lambda s: s.replace(
                    "world.query(Added(Likes(alice)), Position)",
                    "world.query(Added(Likes(alice)))",
                ),
            ),
        )
    if sid == "S047":
        yield (
            "extra_field",
            True,
            case.edit_body(
                "U2",
                lambda s: s.replace(
                    "a.body[0].await)",
                    "a.body[0].await,a.unrelatedFieldWithALongerNameThanTheIdentifierPath)",
                ),
            ),
        )
        yield (
            "observer_alias",
            True,
            case.edit_body(
                "U2",
                lambda s: s.replace(
                    "console.log('OK'", "const b=a;console.log('OK'"
                ).replace("a.body[0].left.declarations", "b.body[0].left.declarations"),
            ),
        )
        yield (
            "no_observer_field",
            False,
            case.edit_body(
                "U2",
                lambda s: s.replace(",a.body[0].left.declarations[0].id.name", ""),
            ),
        )
        yield (
            "observer_rebound",
            False,
            case.edit_body(
                "U2",
                lambda s: s.replace("const a=parseSource", "let a=parseSource").replace(
                    "console.log('OK'", "a={};console.log('OK'"
                ),
            ),
        )
        yield (
            "no_donor_delta",
            False,
            case.edit_body(
                "U113",
                lambda s: s.replace(
                    "parseSource('for await (await using of of [0,1,2])",
                    "parseSource('for await (using of of [0,1,2])",
                ),
            ),
        )
    if sid == "S064":
        draft = [
            dict(
                row,
                keep=row["keep"].replace(
                    "refetchOnRestore:false", "refetchOnRestore set to false"
                ),
            )
            for row in case.draft
        ]
        count = sum(row != other for row, other in zip(case.draft, draft, strict=True))
        assert count
        yield "reworded", True, (case, replace(case, draft=draft), {"changed": count})
        for name, target in (
            ("no_default", b"refetchOnRestore,"),
            ("opposite_default", b"refetchOnRestore = false,"),
        ):
            sources = [
                (p, b.replace(b"refetchOnRestore = true,", target))
                for p, b in case.sources
            ]
            altered = [
                p
                for (p, b), (_, c) in zip(case.sources, sources, strict=True)
                if b != c
            ]
            assert len(altered) == 1
            yield (
                name,
                False,
                (case, replace(case, sources=sources), {"changed": altered}),
            )
    if sid == "S038":
        prior = [
            dict(
                p,
                source_relations=[
                    r
                    for r in p["source_relations"]
                    if r["atom"][0] != "shared_state_wrapper_order"
                ],
            )
            for p in case.prior
        ]
        assert prior != case.prior
        yield (
            "no_order",
            False,
            (
                case,
                replace(case, prior=prior),
                {"removed": "shared_state_wrapper_order"},
            ),
        )


def focus(sid, result):
    matches = []
    for row in result["rows"]:
        if "invalid" in row:
            continue
        host, donor, origin = row["host"], row["donor"], row["path"]["origin"]
        if sid == "S043":
            hit = (
                host in {"U7", "U16"}
                and origin == "program"
                and "query(Added(Likes(alice)), Added(Likes))" in row["variant"]
            )
        elif sid == "S047":
            hit = (
                host == "U16"
                and origin == "program"
                and "for (using of of [0,1,2])" in row["variant"]
                and "left.declarations[0].id.name" in row["read"]
            )
        elif sid == "S064":
            hit = (
                host == "U21"
                and donor == "U12"
                and origin == "combined"
                and "refetchOnRestore option omitted" in row["keep"]
            )
        elif sid == "S038":
            hit = (
                host == "U20"
                and origin == "program"
                and "atomicSelectors" in row["variant"]
            )
        if hit:
            matches.append(row)
    return matches


def main(args):
    args.out.mkdir()
    result = []
    for sid in ("S043", "S047", "S064", "S038"):
        case = panel_case(args.panel, args.observed, sid)
        baseline = case.run()
        write(args.out / sid / "baseline.json", baseline)
        if args.ranked:
            assert read(args.out / sid / "baseline.json")["rows"] == read(
                args.ranked / sid / "choices.json"
            ), sid
        for name, should_remain, (control, modified, change) in changes(sid, case):
            before = control.run() if control is not case else baseline
            after = modified.run()
            a, b = focus(sid, before), focus(sid, after)
            write(
                args.out / sid / f"{name}.json",
                {"change": change, "before": before, "after": after},
            )
            result.append(
                {
                    "sid": sid,
                    "intervention": name,
                    "expected": should_remain,
                    "control_rank": a[0]["rank"] if a else None,
                    "variant_rank": b[0]["rank"] if b else None,
                    "matches": bool(a) and bool(b) == should_remain,
                    "contract_before": before["needs_contract"],
                    "contract_after": after["needs_contract"],
                    "raw_before": before["raw"],
                    "raw_after": after["raw"],
                    "comparable": len(a) == len(b) == 1
                    and all(
                        a[0][key] == b[0][key]
                        for key in (
                            "host",
                            "donor",
                            "keep",
                            "control",
                            "variant",
                            "read",
                        )
                    ),
                    "issues": len(after["issues"]),
                }
            )
            print(sid, name, result[-1]["matches"], flush=True)
    with (args.out / "summary.tsv").open("x") as fp:
        writer = csv.DictWriter(fp, fieldnames=result[0], delimiter="\t")
        writer.writeheader()
        writer.writerows(result)
    write(
        args.out / "inputs.json",
        {
            "paths": {k: str(v) for k, v in vars(args).items()},
            "digest": sha256(Path(__file__).read_bytes()).hexdigest(),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("panel", type=Path)
    parser.add_argument("observed", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--ranked", type=Path)
    main(parser.parse_args())
