"""Keep local source coordinates separate from pair identity and ranking."""

from hashlib import sha256

from eviweave.condition_sources import PROJECTION_BYTES
from eviweave.material_combinations import select_combinations
from eviweave.usage_closure import UsageContext, _excerpt, usage_sites
from eviweave.validation_sessions import fragment


def test_selected_attachment_matches_the_actual_operands_in_delivered_fragments():
    def sample(name, text, kind):
        prefix = "# 前置\n".encode()
        raw = prefix + text.encode()
        source = {"text": raw.decode(), "path": name, "sha256": sha256(raw).hexdigest()}
        return fragment(name, source, name, kind, [[len(prefix), len(raw)]])

    a = sample(
        "check.py", "other(item)\nlisten(item(x))\nlisten(item(y))", "direct_script"
    )
    old = sample("test.py", "listen()", "formal_test")
    b = sample(
        "another.py", "listen(item.attr)\n# 另一种\nlisten(item)", "repository_test"
    )
    domain = {
        "eligible": [0],
        "excluded": [],
        "qualified": [{"a": 0, "b": 1, "common": ["listen"]}],
    }
    native = {
        "programs": [a, old, b],
        "candidates": [],
        "program_profiles": [{"occurrences": [], "issues": []} for _ in range(3)],
        "condition_domain": domain,
        "execution_attachments": {},
    }
    result = select_combinations(
        native,
        {},
        {},
        "listen(item)",
        "+listen(item(x))",
        [],
        usage=UsageContext({}, {}),
    )
    assert [p["B"] for p in result["choices"]] == [old["id"], b["id"]]
    key = result["choices"][1]["complete_identity"]
    (match,) = result["match_relations"][key]
    relation = match["relation"]
    assert relation["usage_basis"] == "alternate form"
    assert relation.pop("usage_sites") == {"A": [2], "B": [3]}
    assert usage_sites(a, b, relation) == {"A": [2], "B": [3]}


def test_embedded_samples_use_their_physical_line():
    left = {"text": r'parse("@route north\n@route north")'}
    right = {"text": 'x = "前文"\n' + r'parse("done() @route north\n")'}
    match = {"usage_basis": "alternate form", "anchors": ["north", "route"]}
    assert usage_sites(left, right, match) == {"A": [1], "B": [2]}


def test_sibling_samples_use_distinct_names_and_exclude_the_enumeration_path():
    left = {"path": "example.py", "text": "fill(ink)"}
    right = {"path": "test.py", "text": "fill(ink)\noutlineWidth(3)\nOUTLINE(ink)"}
    match = {"usage_basis": "co-usage", "anchors": ["fill", "outline", "fields.py"]}
    assert usage_sites(left, right, match) == {"A": [1], "B": [3]}


def test_declaration_and_input_sites_have_different_roles():
    host = {"path": "example.py", "text": 'draw("hue:1")'}
    target = {
        "path": "hooks.py",
        "text": 'hue_value = 1\nreturn row["hue"]\ndef draw_other(): pass',
    }
    relation = {
        "usage_basis": "interface",
        "anchors": ["hue"],
        "members_outside_validation": ["draw_other"],
    }
    assert usage_sites(host, target, relation) == {"A": [1], "B": [2, 3]}
    invocation = {
        "path": "run.sh",
        "name": "data/input",
        "text": "prepare\nwrite data/input",
    }
    relation = {"usage_basis": "input", "anchors": ["/app/data/input"]}
    assert usage_sites(invocation, target, relation) == {"A": [2], "B": []}


def test_real_uses_outrank_multiline_imports_and_comments():
    host = {
        "path": "check.ts",
        "text": """import {
    paint, stroke
} from './ink';
// paint(red)
describe('paint', () => {
    const 紅 = paint(red);
    stroke(紅);
});""",
    }
    donor = {
        "path": "hooks.py",
        "text": "from ink import (\n    paint as draw,\n)\n# draw(red)\ndraw(red)",
    }
    relation = {"usage_basis": "implementation", "anchors": ["paint", "stroke"]}
    assert usage_sites(host, donor, relation) == {"A": [6, 7], "B": [5]}
    relation["usage_sites"] = {"A": [2], "B": [2]}
    assert usage_sites(host, donor, relation) == relation["usage_sites"]


def test_module_name_reaches_default_import_use_without_matching_syntax_keywords():
    host = {"path": "file.ts", "text": "import Brush from './brush';"}
    donor = {"path": "example.ts", "text": host["text"] + "\nuse({tool: Brush})"}
    relation = {"usage_basis": "implementation", "anchors": ["brush"]}
    assert usage_sites(host, donor, relation) == {"A": [1], "B": [2]}
    relation["anchors"] = ["from"]
    assert usage_sites(host, donor, relation) == {"A": [], "B": []}


def test_match_on_an_oversize_line_stays_in_a_decodable_window():
    for left, right in [
        ("", "界" * 6000),
        ("前" * 6000, "🌐" * 4000),
        ("前" * 6000, ""),
    ]:
        text = left + "match" + right
        raw = text.encode()
        _, ((start, end),) = _excerpt("fixture.txt", text, len(left.encode()))
        assert 0 <= start < end <= len(raw)
        assert end - start <= PROJECTION_BYTES
        assert "match" in raw[start:end].decode()


def test_long_matching_line_is_preserved_in_full_when_it_fits():
    line = "X" * (PROJECTION_BYTES - 1)
    text = "start\n" + line + "\nend"
    _, ((start, end),) = _excerpt("fixture.txt", text, text.index("X"))
    assert text[start:end] == line


def test_citation_stems_identify_the_call_and_preserve_document_words():
    source = {
        "path": "demo.py",
        "text": "from places import LocationService as Locator\n# LocationService\ncity = Locator()",
    }
    doc = {"path": "help.md", "text": "Examples\nUse a LocationService for routing."}
    match = {"usage_basis": "citation", "anchors": ["locat", "servic"]}
    assert usage_sites(source, doc, match) == {"A": [3], "B": [2]}
