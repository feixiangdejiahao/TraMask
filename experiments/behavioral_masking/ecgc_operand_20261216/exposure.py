"""Frozen evidence transfer. No benchmark labels are used to pack the old cards."""

import ast
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs
from experiments.behavioral_masking.construct_format_20261215.report import (
    ROOT,
    read_rows,
    save,
)
from experiments.behavioral_masking.usage_closure_20261214.evaluate import (
    delivered,
    excerpts,
)

LOCAL = ROOT / "20261214_usage_closure_local_r02"
OLD = ROOT / "20261214_usage_closure_evaluation_r04"
PANEL = ROOT / "20261216_ecgc_reverse_panel_r12"
BOUNDARY = ROOT / "20261216_ecgc_boundary_r01"
LIMIT = 46000


def pack(folder):
    """Keep every original heading, admit complete bodies in original order."""
    raw = (folder / "uses.txt").read_text()
    headers = list(
        re.finditer(r"^--- (P\d+\.[AB](?: = P\d+\.[AB])*) [^\n]*\n", raw, re.M)
    )
    assert headers[0].start() == 0
    spare = LIMIT - sum(len(h[0]) for h in headers)
    assert spare >= 0
    kept = set()
    for header, end in zip(
        headers, [h.start() for h in headers[1:]] + [len(raw)], strict=True
    ):
        cost = end - header.end()
        if cost <= spare:
            kept.update(t.replace(".", "") for t in header[1].split(" = "))
            spare -= cost
    return kept, len(raw), spare


def visible(key, uses):
    """Recover displayed source text only, excluding any occurrence in the issue or route list."""
    folder = PANEL / key
    if not read_json(folder / "stats.json")["question"]:
        return {}
    text = read_json(folder / "question.json")["text"]
    if "CLIENT SLICES AND SOURCE LINES" not in text:
        # The dedicated reentry request labels the two entire fragments A/B.
        return {
            u["label"]: u["text"]
            for u in uses
            if f"[{u['label']}] {u['path']} " in text and u["text"] in text
        }
    body = text.split("CLIENT SLICES AND SOURCE LINES\n", 1)[1].rsplit(
        "\n\nAt most ", 1
    )[0]
    cards = []
    for u in uses:
        label = u["label"]
        header = f"\n{label} {u['path']} {u['name']}\n"
        if header in body:
            i = body.index(header)
            cards.append((i, i + len(header), label))
    cards.sort()
    return {
        label: body[begin:end]
        for (_, begin, label), end in zip(
            cards, [i for i, _, _ in cards[1:]] + [len(body)], strict=True
        )
    }


def retained(text, actual):
    """A conservative line-subsequence check. Missing lines can be irrelevant."""
    # Declaration cards prefix each printed source line with its citeable ID.
    lines = iter(
        re.sub(r"^[UX]\d+\.L\d+ ", "", line).strip()
        for line in actual.splitlines()
        if not line.startswith("  @ ") and not re.fullmatch(r"… L\d+", line)
    )
    required = [
        s.strip()
        for s in text.splitlines()
        if s.strip() and not re.fullmatch(r"\[excerpt from L\d+\]", s.strip())
    ]
    assert required
    return all(line in lines for line in required)


def cohort(output):
    folders = {p.parent.name: p.parent for p in LOCAL.glob("*/*/uses.txt")}
    packed = {t: pack(f) for t, f in folders.items()}
    targets = {
        v["trial"]: v
        for v in read_rows(ROOT / "20261215_ecgc_all_outcomes_r03/targets.tsv")
    }
    current = {v["key"]: v for v in read_rows(BOUNDARY / "adjudicated/deliveries.tsv")}
    criteria = {
        (m, v["task_name"]): v
        for m in ["deepseek", "luna", "glm"]
        for v in read_rows(
            Path("research/observation_ranking_20261214") / m / "criteria.tsv"
        )
    }
    refs = defaultdict(list)
    for w in read_rows(OLD / "witnesses.tsv"):
        refs[w["trial"]].append(w)
    study, detail = [], []
    for case in read_rows(OLD / "paired.tsv"):
        t = case["trial"]
        kept, length, spare = packed[t]
        support = int(case["local"])
        slots = delivered(folders[t])
        rendered = excerpts(folders[t])
        assert set(slots) == set(rendered) and len(slots) <= 20
        points = refs[t] if support else []
        ranks = {v["local"][:-1] for v in points}
        row = dict(
            trial=t,
            model=case["model"],
            prior=int(case["prior"]),
            local=support,
            full=int(case["full"]),
            fragments=len(points),
            pairs=len(ranks),
            chars=length,
            spare=spare,
            packed=int(support and all(w["local"] in kept for w in points)),
            key="",
            pool="",
            primary="",
            any="",
            catalog="",
            native="",
            sites="",
            workspace="",
            card="",
            lines="",
        )
        study.append(row)
        if t not in targets or targets[t]["key"] not in current:
            continue
        target = targets[t]
        k = target["key"]
        new = current[k]
        old = criteria[case["model"], case["task"]]
        assert old["patch_sha256"] == new["patch_sha256"] == target["patch_sha256"]
        assert old["failed_test"] == new["failed"] == target["failed_test"]
        assert target["task"] == new["task"] == case["task"]
        row.update(
            key=k,
            pool=new["pool_group"],
            primary=int(int(new["rank"]) > 0),
            any=int(bool(ast.literal_eval(new["any_ranks"]))),
        )
        if not points:
            continue
        uses = read_json(PANEL / k / "uses.json")
        cards = visible(k, uses)
        args, manifest, observations = inputs(k, True)
        ws, programs, locations, prior, _, _ = args
        assert manifest is None and not observations
        assert [u["label"] for u in ws["uses"]] == [u["label"] for u in uses]
        material = {u["id"]: i for i, u in enumerate(programs)}
        native = {p[side] for p in prior for side in ("A", "B")}
        attached = []
        for w in points:
            ref = w["local"]
            entry = slots[ref]
            assert w["id"] == entry["id"]
            labels = [
                u["label"]
                for u in uses
                if u["kind"] != "implementation_change"
                and u["id"] == entry["id"]
                and u["path"] == entry["path"]
                and u["text"] == entry["text"]
            ]
            shown = [label for label in labels if label in cards]
            i = material.get(w["id"])
            if i is not None:
                assert all(
                    programs[i][key] == entry[key] for key in ("path", "text", "kind")
                )
            else:
                assert not labels
            attached.append(
                dict(
                    key=k,
                    trial=t,
                    ref=ref,
                    id=w["id"],
                    kind=w["kind"],
                    path=w["path"],
                    labels=labels,
                    catalog=int(i is not None),
                    native=int(w["id"] in native),
                    sites=int(i is not None and bool(locations[i]["sites"])),
                    workspace=int(bool(labels)),
                    card=int(bool(shown)),
                    lines=int(
                        any(retained(rendered[ref], cards[label]) for label in shown)
                    ),
                    packed=int(ref in kept),
                )
            )
        detail.extend(attached)
        row.update(
            {
                m: int(all(a[m] for a in attached))
                for m in ("catalog", "native", "sites", "workspace", "card", "lines")
            }
        )
    assert len(folders) == len(study) == 93
    save(output / "trials.tsv", study)
    save(output / "fragments.tsv", detail)
    matched = [r for r in study if r["key"]]
    aligned = [r for r in matched if r["local"]]

    def sums(rows, names):
        return {name: sum(r[name] for r in rows) for name in names.split()}

    def base(rows):
        return dict(
            n=len(rows),
            **sums(rows, "prior local full packed"),
            raw_fits=sum(r["chars"] <= LIMIT for r in rows),
            median_chars=median(r["chars"] for r in rows),
            pairs=Counter(r["pairs"] for r in rows if r["local"]),
        )

    return dict(
        all=base(study),
        matched=base(matched),
        support=dict(
            n=len(aligned),
            **sums(
                aligned, "catalog native sites workspace card lines packed primary any"
            ),
            pools=Counter(r["pool"] for r in aligned),
            catalog_and_packed=sum(r["packed"] and r["catalog"] for r in aligned),
            card_and_packed=sum(r["packed"] and r["card"] for r in aligned),
            card_or_packed=sum(r["packed"] or r["card"] for r in aligned),
        ),
        fragments=dict(
            n=len(detail),
            **sums(detail, "catalog native sites workspace card lines packed"),
        ),
    )


def historic(output):
    audit = ROOT / "20261216_ecgc_audit_visible_r01"
    rows = []
    for w in read_rows(audit / "witnesses.tsv"):
        key = w["key"]
        uses = read_json(PANEL / key / "uses.json")
        assert uses == read_json(
            ROOT / "20261216_ecgc_joint_final_r01" / key / "uses.json"
        )
        shown = visible(key, uses)
        hosts, donors = (set(ast.literal_eval(w[k])) for k in ("host", "donor"))
        row = dict(
            key=key,
            split=w["split"],
            origin=w["previous_origin"],
            workspace=int(bool(hosts and donors)),
            shown=int(bool(hosts & shown.keys() and donors & shown.keys())),
            ten_endpoints="",
            same_pair="",
        )
        if w["split"] == "dev":
            before = read_json(ROOT / "20261215_ew_replay_r03" / key / "delivery.json")
            old = {u["label"]: u for u in before["uses"]}
            ten = read_json(
                ROOT
                / "20261215_combination_pool_pool_r01"
                / key
                / "selection/choices.json"
            )
            pairs = [{p["A"], p["B"]} for p in ten]
            endpoints = [old[w[k]].get("id") for k in ("old_host", "old_donor")]
            assert all(None not in pair for pair in pairs)
            row.update(
                ten_endpoints=sum(v in set.union(*pairs) for v in endpoints),
                same_pair=int(set(endpoints) in pairs),
            )
        rows.append(row)
    save(output / "historic.tsv", rows)
    return {
        s: dict(
            n=len(group),
            workspace=sum(v["workspace"] for v in group),
            shown=sum(v["shown"] for v in group),
            endpoints=Counter(v["ten_endpoints"] for v in group),
            same_pair=sum(v["same_pair"] == 1 for v in group),
        )
        for s in ("dev", "external")
        if (group := [v for v in rows if v["split"] == s])
    }


if __name__ == "__main__":
    output = Path(sys.argv[1])
    output.mkdir()
    result = cohort(output)
    result["historic"] = historic(output)
    write_json(output / "summary.json", result)
    print(result)
