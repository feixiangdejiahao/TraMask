"""Observable transfer requires both source fidelity and the final rendered excerpt."""

from eviweave.cited_examples import citations, example
from eviweave.context_material import grounded_evidence
from eviweave.grounded_uses import uses
from eviweave.usage_closure import UsageContext, complete


def test_schema_fields_link_a_lab_sample_to_a_reader_without_case_conventions():
    sample = {
        "path": "run.py",
        "kind": "direct_script",
        "text": 'read("hue:42, depth=5")',
    }
    other = {"path": "check.py", "kind": "formal_test", "text": "count = 10"}
    reader = {
        "kind": "interface_projection",
        "path": "parser.py",
        "novelty": [],
        "symbols": ["parse_record"],
        "text": 'return record["hue"], record["depth"]',
    }
    pairs = [(0, 1)]
    programs = [sample, other, reader]
    args = programs, pairs, {}, "Return hue and depth", "", UsageContext({}, {})
    links = complete(*args)
    assert pairs == [(0, 1), (0, 2)]
    assert set(links[0, 2]["anchors"]) == {"hue", "depth"}
    pairs.pop()
    sample["text"] = 'print("hue and depth")'
    assert not complete(*args)
    sample["text"] = "hue = 42\ndepth = 5"
    assert not complete(*args)


def test_read_declared_in_the_issue_survives_declaration_shortening():
    pad = "    # sample debug output\n" * 320
    payload = f'def report():\n{pad}    return {{"pressure": read()}}\n{pad}'
    pick = {"rank": 1, "complete_identity": "x", "A": "a", "B": "b"}
    docs = {
        "x": [
            {
                "id": "a",
                "name": "call",
                "kind": "direct_script",
                "text": "print(report())",
                "path": "call.py",
                "ranges": [[0, 15]],
            },
            {
                "id": "b",
                "name": "report",
                "kind": "source_declaration",
                "text": payload,
                "path": "lib.py",
                "ranges": [[0, len(payload)]],
            },
        ]
    }
    ev = grounded_evidence('Produce {"pressure": 42}.', [pick], docs, {"x": []})
    assert '"pressure": read()' in uses(ev["pairs"], ev["relations"])
    assert '"pressure": read()' not in uses(ev["pairs"], {})


def test_render_later_bound_helper_in_a_long_test():
    pad = "// unrelated statement\n" * 350
    code = f"func TestRead() {{\n    show(row)\n}}\n{pad}func show[T any](row T) {{\n    fmt.Println(row)\n}}\n{pad}"
    pair = {
        "rank": 1,
        "A": {
            "path": "a.go",
            "name": "TestRead",
            "kind": "repository_test",
            "text": code,
        },
        "B": {"path": "b.go", "name": "test", "kind": "formal_test", "text": "other()"},
    }
    prompt = uses([pair], {"1": "P1.A L2 show(row)"})
    assert "fmt.Println(row)" in prompt
    assert len(prompt) < len(code)


def test_citation_requires_two_files_and_includes_only_whole_blocks():
    uri = "https://docs.example.org/painting/layers"
    issue = "Painting layers"
    files = {"unit.py": f"# {uri}\n# {uri}"}
    assert not citations(issue, files)
    files["other.py"] = f"# {uri}."
    assert not citations("painting", files)
    assert citations(issue, files) == {uri: ["other.py", "unit.py"]}
    wanted = "# Painting layers\n\n    layers(紫色)"
    paper = "无关" * 4500 + "\n\n" + wanted
    path, spans = example(issue, files, {uri: paper})
    assert path == uri
    ((start, end),) = spans
    assert paper.encode()[start:end].decode() == wanted
