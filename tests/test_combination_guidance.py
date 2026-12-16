"""Source extraction, real operation positions, frozen ranking and delivery."""

import hashlib

from eviweave.combination_guidance import writer_input
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile
from eviweave.relation_probe import OBSERVE
from experiments.behavioral_masking.ecgc_20261215.interaction_basis import (
    completion_material,
    context,
    extend,
    interleave,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import bind, message, panel

PATCH = """diff --git a/lib.ts b/lib.ts
--- a/lib.ts
+++ b/lib.ts
@@ -9,2 +9,3 @@
 function run(opts) {
-  return call(opts.count)
+  const n = opts?.count ?? 1
+  return call(n)
diff --git a/tests/other.ts b/tests/other.ts
--- a/tests/other.ts
+++ b/tests/other.ts
@@ -1 +1 @@
-old()
+unrelated()
"""


def workspace(*texts, limit=46000):
    programs, profiles = [], []
    for i, text in enumerate(texts):
        sha = hashlib.sha256(text.encode()).hexdigest()
        row = {
            "id": sha,
            "source": sha,
            "path": f"/app/{i}.ts",
            "sha256": sha,
            "name": f"use{i}",
            "ranges": [[0, len(text.encode())]],
            "parts": [],
            "text": text,
            "agent_eligible": i == 0,
            "kind": "formal_test" if i == 0 else "repository_test",
        }
        programs.append(row)
        profiles.append(
            operation_sites(program_profile(row, collect_material_facts=True))
        )
    edges = [{"a": 0, "b": j} for j in range(1, len(texts))]
    return panel(
        programs, profiles, edges, [(0, 1)], "Support run count", PATCH, limit=limit
    )


def test_nested_port_and_omitted_argument_use_source_bytes():
    w = workspace(
        'check("é", () => { const r=run({count: 3}); read(r); });',
        "const r=run(); read(r);",
        "const r=run({count: 5}); read(r);",
    )
    assert "run arg0 count" in w["ports"]
    assert "count: 3" in w["ports"] and "(no arguments)" in w["ports"]
    assert "check arg1 count" not in w["ports"]
    assert "unrelated()" not in message("Support run count", w)
    assert w["uses"][-1]["name"] == "L9-11"


def comparison(host="U1", donor="D1"):
    return {
        "host": host,
        "donor": donor,
        "keep": "the same data",
        "control": "run({count:3})",
        "variant": "omit options",
        "read": "read the count on return",
    }


def test_rejected_and_duplicate_slots_are_not_backfilled_and_writer_only_gets_bound_pair():
    w = workspace('const x="α"; run({count:3});', "other_setup(); run();")
    rows = bind(
        w,
        {
            "selected": [
                comparison("D1", "U1"),
                comparison(),
                comparison(),
                comparison("U1", "U1"),
                comparison("U1", "X999"),
            ]
            + [None] * 5
            + [comparison("U2")]
        },
    )
    assert len(rows) == 10
    assert [row["rank"] for row in rows if "invalid" not in row] == [2]
    chosen = rows[1]
    system, text = writer_input(w["uses"], chosen, "/x.ts", "ts")
    assert "run(opts)" in text and w["uses"][0]["text"] in text
    assert w["uses"][1]["text"] not in text and "unrelated()" not in text
    assert "KEEP" in text and "CHANGE" in text and "READ" in text
    assert system == OBSERVE
    assert text.endswith(
        "STATIC MATCH\nKEEP  the same data\nCONTROL  run({count:3})\nCHANGE  omit options\nREAD  read the count on return"
    )


def test_unseen_argument_shape_can_be_donated_without_cutting_the_author_evidence():
    first = "run({count:2}); observe();"
    long = "const description = '" + "β" * 1800 + "';\nrun(1, 2, 3);"
    w = workspace(first, long, limit=900)
    assert w["indices"] == [0]
    assert w["neighbors"] == [1]
    text = message("Request", w)
    assert "run(1, 2, 3)" in text and "β" * 100 not in text
    (row,) = bind(w, {"selected": [comparison("U1", "X1")]})
    assert row["b"] == 1
    assert long in writer_input(w["uses"], row, "out.ts", "ts")[1]


def test_outer_operation_preserves_each_nested_operand_and_scope():
    w = workspace(
        "function a() { store.run(select(x)); store.run(select(x(y))); }",
        "function b() { store.run(select(y), filter); }",
        "function c() { store.run(select(z)); }",
    )
    profiles = [None] * len(w["indices"])
    for use, key in zip(w["uses"], w["indices"]):
        profiles[key] = operation_sites(
            program_profile(dict(use, parts=[]), collect_material_facts=True)
        )
    candidates = context(w, profiles, "run select on the store")
    assert "store.run(select(x), select(x(y)))" in candidates
    assert "select(z)" not in candidates
    label = {i: u["label"] for i, u in zip(w["indices"], w["uses"])}
    joint = "store.run(select(x), select(x(y)))"
    separate = "store.run(select(x, x(y)))"
    extra = bind(
        w,
        {
            "selected": [
                dict(comparison(label[0], label[2]), keep=joint),
                dict(comparison(label[0], label[1]), keep=separate),
                dict(comparison(label[0], label[1]), keep=joint),
            ]
        },
    )
    independent = bind(w, {"selected": [comparison()]})
    ranked = interleave(
        w, profiles, "run select", extra, independent, prioritize_joins=True
    )
    assert [r["join"] for r in ranked] == [joint, None, None, None]
    assert [r["proposal_rank"] for r in ranked] == [3, 1, 1, 2]
    ordinary = interleave(
        w, profiles, "run select", extra, independent, prioritize_joins=False
    )
    assert [r["proposal_rank"] for r in ordinary] == [1, 1, 2, 3]


def test_fixed_half_and_search_have_separate_budgets():
    w = workspace("run({count:1});", "run();")
    fixed = bind(
        w, {"selected": [dict(comparison(), variant=f"old {i}") for i in range(10)]}
    )
    rest = bind(
        w,
        {
            "selected": [comparison("U1", "U1"), fixed[0]]
            + [dict(comparison(), variant=f"new {i}") for i in range(6)]
        },
    )
    rows = extend(fixed, rest)
    assert len(rows) == 10 and rows[:5] == fixed[:5]
    assert all("invalid" in r for r in rows[5:7])
    assert rows[-1]["rank"] == 10 and rows[-1]["variant"] == "new 2"
    prior, other = completion_material("", fixed, []).split("UNVERIFIED DRAFT")
    assert "old 4" in prior and "old 5" not in prior and "old 5" in other


def test_unchanged_consumer_connects_explicit_settings_to_guards(tmp_path):
    from eviweave.blobs import BlobStore
    from experiments.behavioral_masking.ecgc_20261215.consumer_context import consumers

    w = workspace("run({refreshEnabled: false});", "run();")
    store = BlobStore(tmp_path)
    store.create()
    digest = store.put(b"function check() {\n if (refreshEnabled) load()\n}")
    source = {
        "sha256": digest,
        "path": "/app/service.ts",
        "kind": "interface_projection",
    }
    body = consumers(w, [source, source], "count", store)
    assert body.count("if (refreshEnabled)") == 1
    assert "service.ts L1" in body
    assert not consumers(w, [source], "count", store, budget=10)


def test_activation_preserves_host_setup_and_actual_factory_values():
    from eviweave.activation import preserve_activation
    from eviweave.validation_programs import repository_test_programs

    source = b"""
import Driver from './outside';
import Unrelated from './unused';
function matrix(args: any) {
  const service = args.driver.open();
  for(const item of args.items) {it(item.name,()=>service.use(item));}
}
matrix({driver:Driver,items:[{name:'a'}]});
"""
    (factory,) = repository_test_programs(
        {"f": {"path": "/app/driver.test.ts", "raw": source}}
    )["programs"]
    history = """
const session = initialize('é');
beforeEach(() => session.begin());
afterEach(() => session.close());
it('a', () => session.use(1));
it('b', () => session.use(2));
"""
    a, b = repository_test_programs(
        {"f": {"path": "/app/cases.test.ts", "raw": history.encode()}}
    )["programs"]
    rows = [dict(comparison(), a=0, b=1), dict(comparison(), a=0, b=2)]
    shared, registered = preserve_activation(rows, [a, b, factory])
    assert (
        "session.begin()" in shared["keep"] and "session.close()" not in shared["keep"]
    )
    assert "Driver from ./outside" in registered["keep"]
    assert (
        "Unrelated" not in registered["keep"] and "session.begin" in registered["keep"]
    )
    assert shared["variant"] == registered["variant"] == rows[0]["variant"]


def test_empty_argument_list_is_a_distinct_client_shape():
    w = workspace(
        "run({count:2});",
        "const description='" + "x" * 900 + "'; run();",
        limit=500,
    )
    assert w["excerpts"] == ["run()"]


def test_shorthand_registration_reuses_the_imported_value():
    from eviweave.activation import _activation
    from eviweave.validation_programs import repository_test_programs

    source = b"""
import { Driver as driver, items } from './outside';
function matrix(args: any) {
  const service = args.driver.open();
  for(const item of args.items) {it(item.name,()=>service.use(item));}
}
matrix({driver, items:[{name:'a'}]});
"""
    (factory,) = repository_test_programs(
        {"f": {"path": "/app/driver.test.ts", "raw": source}}
    )["programs"]
    assert _activation(factory)[1] == ("driver from ./outside",)


def test_source_discovery_outlives_prompt_limits_and_preserves_origin():
    from eviweave.behavior_paths import Uses
    from eviweave.combination_guidance import program_workspace
    from eviweave.value_routes import value_routes
    from experiments.behavioral_masking.ecgc_20261215.transcript import _review_panel
    from tests.path_fixtures import call_sites
    from tests.test_value_routes import PROVIDER, READER

    programs = []
    for i, text in enumerate(
        ("print(5)", PROVIDER, READER, READER.replace("widget", "other"), "notify(2)")
    ):
        sha = hashlib.sha256(text.encode()).hexdigest()
        programs.append(
            {
                "id": sha,
                "source": sha,
                "path": f"/app/{i}.ts",
                "sha256": sha,
                "name": f"use{i}",
                "ranges": [[0, len(text.encode())]],
                "parts": [],
                "text": text,
                "agent_eligible": i in (0, 1),
                "kind": (
                    "formal_test",
                    "direct_script",
                    "repository_test",
                    "repository_test",
                    "production_callback",
                )[i],
            }
        )
    sites = call_sites(programs)
    original = {
        "indices": [0],
        "neighbors": [1],
        "uses": [dict(programs[0], label="U1"), dict(programs[1], label="X1")],
        "excerpts": ["compact"],
        "ports": "",
    }
    expanded = program_workspace(original, programs, sites)
    assert expanded["indices"] == [0, 1]
    assert expanded["neighbors"] == [4, 2]
    index = Uses(expanded, programs, sites, [], "", {})
    (edit,) = value_routes(index)
    assert (edit.at[0], edit.donor[0]) == ("U2", "X2")
    view = _review_panel(original, expanded, [{"host": "U2", "donor": "X2"}])
    assert [p["label"] for p in view["uses"]] == ["U1", "U2", "X2"]
    assert view["excerpts"] == [READER]
    assert "notify(2)" not in message("check value", view)
    assert original["neighbors"] == [1]


def test_issue_and_changed_call_coverage_does_not_multiply_by_agent_role():
    first = "run({count:1})"
    second = "run({count:2}); run({count:3})"
    w = workspace(first, second, limit=len(second))
    assert w["indices"] == [1]
    assert w["uses"][0]["text"] == second
