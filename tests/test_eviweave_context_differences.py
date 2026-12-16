import json
import time
from hashlib import sha256

from eviweave import grounded
from eviweave.artifacts import read_json, write_json
from eviweave.material_combinations import (
    search_combinations,
    write_combination_evidence,
)
from eviweave.material_io import pair_identity
from eviweave.operation_contexts import locate_contexts
from eviweave.slice_behavior import read_behavior_graph
from eviweave.validation_programs import recover_validation_programs
from eviweave.validation_use import context_differences


def selected(tmp_path, texts):
    sources = {
        key: {
            "path": f"/tmp/{key}.py",
            "text": text,
            "sha256": sha256(text.encode()).hexdigest(),
        }
        for key, text in texts.items()
    }
    carriers = [
        {
            "id": key,
            "source": key,
            "name": "probe",
            "start": 0,
            "end": len(text.encode()),
            "kind": "direct_script",
            "execution_actions": [],
        }
        for key, text in texts.items()
    ]
    programs = recover_validation_programs(
        carriers,
        {k: {"path": s["path"], "raw": s["text"].encode()} for k, s in sources.items()},
    )["programs"]
    result = search_combinations(
        programs[:1], programs[1:], sources, {}, [], "Support `target`.", "", tmp_path
    )
    write_combination_evidence(tmp_path, result)
    return programs


def test_selected_match_retains_static_contrast_outside_the_package(tmp_path):
    a, b = selected(
        tmp_path,
        {
            "a": "r = target({'enabled': True})\nprint(r.value)\n",
            "b": "r = target({'enabled': False})\nprint(r.size)\n",
        },
    )
    (choice,) = json.loads((tmp_path / "choices.json").read_text())
    identity = choice["complete_identity"]
    assert (choice["rank"], choice["A"], choice["B"]) == (1, a["id"], b["id"])
    assert identity == pair_identity(
        *read_behavior_graph(tmp_path / "packages.json.gz")[identity]
    )
    (match,) = read_behavior_graph(tmp_path / "match_relations.json.gz")[identity]
    relation = match["relation"]
    bound = locate_contexts(relation, relation["operation_sites"])
    assert {s["program"] for s in bound["sources"]} == {a["id"], b["id"]}
    assert all(s["sites"] and not s["unresolved_ranges"] for s in bound["sources"])
    assert all(c["varies"] == ["arg0", "result"] for c in bound["contrasts"])
    assert match["relation"]["context_differences"] == [
        {
            "operation": "target",
            "target": "target",
            "ports": [],
            "varies": ["arg0", "result"],
        }
    ]


def test_current_selection_reaches_planner_and_citing_writer(tmp_path, monkeypatch):
    from experiments.behavioral_masking.construct_default_20261213.schedule import Trial

    root = tmp_path / "selected"
    folder = root / "sample"
    folder.mkdir(parents=True)
    _, donor, _ = selected(
        folder,
        {
            "a": "configure('测试')\nv = make()\nassert v.target() == 1\ndef fixture():\n    configure('other')\n",
            "b": "q = make()\nconfigure('late')\nq.target(103)\n",
            "c": "obj=make()\nprint(obj.target(2))\n",
        },
    )
    (choice,) = [
        r for r in read_json(folder / "choices.json") if r["B"] == donor["id"]
    ]
    rank = choice["rank"]
    checks = tmp_path / "history"
    edit = "[step 2, edit 1 -> 2, runner exit 1]\n@@ -1 +1 @@\n-old()\n+new()"
    write_json(checks / "sample.json", {"text": edit})
    trial = Trial(
        time.monotonic(),
        tmp_path / "plan",
        checks,
        method="grounded_minimal",
        combinations=root,
    )
    task = {"issue": "Support `target`.", "submitted_patch": ""}
    row = {
        "keep": "target",
        "control": "enabled",
        "variant": "disabled",
        "read": "value",
        "pairs": [rank],
        "checks": [1],
    }
    prompts = []

    def plan(dst, stage, prompt):
        prompts.append(prompt[1])
        return {"selected": [row]}, None

    monkeypatch.setattr(trial, "ask", plan)
    trial.plan(None, "sample", task, [], {}, [], {})
    case = trial.out / "cases/sample"
    evidence = read_json(case / "evidence.json")
    (item,) = read_json(case / "selection.json")
    (pair,) = [p for p in evidence["pairs"] if p["rank"] == rank]
    assert pair["complete_identity"] == choice["complete_identity"]
    assert read_json(trial.out / "plan.json")["combinations"] == str(root)
    _, examples, history, _ = grounded.writer_context(item, evidence)
    assert edit in history
    links = evidence["relations"][str(rank)]
    assert links in prompts[0] and links in examples
    assert f"P{rank}.A L3 assert v.target() == 1" in links
    assert f"outside this sequence P{rank}.A L5 configure('other')" in links
    assert links.index(f"P{rank}.B L2 configure('late')") < links.index("Host P")
    assert "obj.target(2)" in prompts[0] and "obj.target(2)" not in examples


def test_changed_ports_are_local_to_the_target_and_independent_of_context_order():
    def cell(target, ports, left, right):
        return {"target": target, "atom": ("context_pair", "parse", ports, (left, right))}

    first = (("arg0", (1,)), ("result", (2,)))
    changed_input = (("arg0", (3,)), ("result", (2,)))
    only_input = (("arg0", (1,)),)
    field = ("public_fields", ("mode", "size"))
    supports = [
        {
            "new_relations": [
                cell(field, (), first, changed_input),
                cell("read", ("receiver",), first, only_input),
                {"target": "read", "atom": ("external", 9)},
            ]
        },
        {
            "new_relations": [
                cell(field, (), only_input, first),
                cell("read", ("arg1",), changed_input, first),
            ]
        },
    ]
    differences = context_differences(supports)
    assert differences == [
        {
            "operation": "parse",
            "target": "public_fields(mode,size)",
            "ports": [],
            "varies": ["arg0", "result"],
        },
        {
            "operation": "parse",
            "target": "read",
            "ports": ["receiver"],
            "varies": ["result"],
        },
        {"operation": "parse", "target": "read", "ports": ["arg1"], "varies": ["arg0"]},
    ]
    assert context_differences(json.loads(json.dumps(supports))) == differences
