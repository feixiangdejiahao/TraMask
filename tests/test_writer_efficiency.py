from test_grounded import materials

from eviweave.experiment_input import ROW_FORMAT, order_context, reuse_inputs
from eviweave.grounded import REUSE_PROGRAM, experiments
from eviweave.usage_projection import sibling_examples


def test_reuse_writers_keep_their_own_inputs_gates_and_ranks():
    evidence = dict(materials(), cross="grounded_reuse", changes={})
    first = {
        "variant": "altered",
        "keep": "openAlpha",
        "control": "original",
        "read": "public result",
        "sources": {"variant": ["P1.B"], "keep": ["P1.A"], "control": [], "read": []},
    }
    last = dict(
        first,
        keep="openBeta",
        sources=dict(first["sources"], variant=["P2.B"], keep=["P2.A"]),
    )
    items = experiments({"selected": [first, {}, last]}, evidence)
    local = {
        "a.py": "openAlpha('数据')",
        "b.py": "openBeta('other')",
    }
    result = reuse_inputs(
        items,
        "/app/test_demo.py",
        evidence,
        [local, {}, {}],
        [],
        {1: ["gate one"], 3: ["gate three"]},
    )
    assert list(result) == [1, 3]
    assert "gate one" in result[1] and "gate three" not in result[1]
    assert "gate three" in result[3] and "gate one" not in result[3]
    assert local["a.py"] in result[1] and local["a.py"] not in result[3]
    assert local["b.py"] in result[3] and local["b.py"] not in result[1]
    assert "read(altered)" in result[1] and "read(altered)" not in result[3]
    assert "show(value)" in result[3] and "show(value)" not in result[1]
    assert reuse_inputs([items[1]], "/app/test_demo.py", evidence, [], [], {}) == {}


def test_multiple_queries_select_their_own_call_even_within_one_file():
    source = "// header\n" * 5 + "alpha('雪')\n" + "// context\n" * 30 + "beta(123)\n"
    a, b, neither = sibling_examples(
        {"file.ts": source}, ["alpha", "beta", "other"], budget=90
    )
    assert "alpha('雪')" in a and "beta(123)" not in a
    assert "beta(123)" in b and "alpha('雪')" not in b
    assert neither == ""


def test_shared_material_moves_ahead_of_diverging_evidence_without_copying_it():
    shared = "IMPORT PATHS\n./src/data"
    rows = [([f"CITED USES\n{i}", "", shared], [f"READ\n{i}"]) for i in (1, 2)]
    assert order_context(rows) == [
        f"{shared}\n\nCITED USES\n{i}\n\nREAD\n{i}" for i in (1, 2)
    ]
    # When the cited uses are common, moving distinct paths first would lose reuse.
    rows = [(["CITED USES\nshared", f"{i}.ts"], [f"READ\n{i}"]) for i in (1, 2)]
    assert all(p.startswith("CITED USES\nshared\n") for p in order_context(rows))


def test_reuse_has_one_observation_format():
    assert REUSE_PROGRAM.count(ROW_FORMAT) == 1
    assert REUSE_PROGRAM.count('"rows"') == 1
    assert "actualInput" not in REUSE_PROGRAM
