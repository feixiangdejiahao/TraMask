from test_grounded import materials

from eviweave.trajectory_suite import design_input, experiments


def test_whole_programs_have_the_consumers_paths_and_only_production_diff():
    source = dict(materials(), cross="grounded_suite", changes={})
    source["pairs"][1]["B"]["text"] = "import {run} from './demo.js'\nrun()"
    task = {
        "issue": "Support an optional argument",
        "submitted_patch": (
            "diff --git a/src/demo.ts b/src/demo.ts\n+export function run(arg?) {}\n"
            "diff --git a/tests/demo.test.ts b/tests/demo.test.ts\n+hidden_test()"
        ),
        "patch_added_files": {"src/private.ts"},
        "internal_symbols": ["dispatchInternal"],
    }
    _, request = design_input(task, source, "/app/tests/demo.test.ts", ["src/demo.ts"])
    assert "export function run(arg?)" in request and "hidden_test" not in request
    assert "../src/demo.js" in request and "src/private.ts" in request
    assert "dispatchInternal" in request
    assert "call to consumer" in request
    assert "read(original)" in request and "read(altered)" in request
    assert "-old()" in request and "+new()" in request


def test_invalid_program_keeps_its_slot_without_promoting_an_eleventh():
    row = {
        "interaction": "P1.A on a changed value",
        "inputs": [0, 1],
        "imports": "",
        "body": "return {}",
    }
    items = experiments(
        {
            "selected": [row, dict(row, imports=[])]
            + [dict(row, body=f"return {i}") for i in range(3, 12)]
        },
        "/app/tests/probe.py",
    )
    assert len(items) == 10 and "invalid" in items[1]
    assert items[9]["rank"] == 10 and "return 10" in items[9]["probe"]["body"]


def test_one_shared_fragment_keeps_both_links_and_is_not_repeated():
    source = dict(materials(), cross="grounded_suite", changes={})
    source["pairs"][1]["A"] = source["pairs"][0]["B"]
    _, text = design_input(
        {
            "issue": "compare",
            "patch_added_files": set(),
            "submitted_patch": "",
            "internal_symbols": [],
        },
        source,
        "/app/tests/probe.py",
        [],
    )
    assert "P1.B = P2.A" in text
    assert text.count("read(altered)") == 1
    assert text.index("P1 alternate settings") < text.index("read(original)")
    assert (
        text.index("read(altered)")
        < text.index("P2 call to consumer")
        < text.index("run()")
    )
