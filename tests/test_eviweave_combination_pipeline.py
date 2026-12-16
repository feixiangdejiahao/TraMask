import json
import shutil
from hashlib import sha256

import pytest

from eviweave.anchors import _parser
from eviweave.guest_evidence import language
from eviweave.guest_evidence.cold_inputs import decode_literals
from eviweave.guest_evidence.extensions import direct_ranges
from eviweave.history import materials_from_manifest
from eviweave.material_combinations import write_combination_evidence
from eviweave.slice_behavior import read_behavior_graph
from eviweave.source_text import decode_material


def test_recovery_can_index_file_versions_before_opening_the_content_store(tmp_path):
    (tmp_path / "plan.json").write_text(json.dumps({"action_ids": []}))
    version = {"path": "/app/input.js", "sha256": sha256(b"\xff").hexdigest()}
    manifest = {"replay": str(tmp_path), "source_versions": [version], "unobserved_source_candidates": []}
    rows = materials_from_manifest(tmp_path / "manifest.json", manifest, None, read_files=False)
    assert [(row["path"], row["sha256"]) for row in rows] == [(version["path"], version["sha256"])]
    assert rows[0]["text"] is None
    text, reason = decode_material(version["path"], b"\xff")
    assert text is None
    assert "invalid start byte" in reason


def test_selected_program_context_can_be_resolved_from_the_written_files(tmp_path):
    raw = "func consume() { read() }"
    part = {"source": "consumer", "ranges": [[0, len(raw)]]}
    context = {"execution": "s12:1", "parts": [part]}
    program = {"id": "A", "parts": [part], "consumer_source_contexts": ["used"]}
    result = {"rankings": {}, "choices": [], "packages": {"pair": [program, {"id": "B", "parts": []}]},
              "match_relations": {"pair": [{"origin": "state", "relation": {"A": "A", "B": "B"}}]},
              "consumer_contexts": {"used": context},
              "sources": {"consumer": {"path": "/app/check.go", "sha256": sha256(raw.encode()).hexdigest(),
                                       "text": raw}}}
    write_combination_evidence(tmp_path, result)
    package = read_behavior_graph(tmp_path / "packages.json.gz")["pair"][0]
    assert read_behavior_graph(tmp_path / "match_relations.json.gz") == result["match_relations"]
    [reference] = package["consumer_source_contexts"]
    assert read_behavior_graph(tmp_path / "consumer_source_contexts.json.gz")[reference] == context
    assert read_behavior_graph(tmp_path / "source_parts.json.gz")["consumer"]["excerpts"] == [
        {"range": [0, len(raw)], "text": raw}]


@pytest.mark.parametrize("statement,scan", [
    ('for _, value := range []string{"example"} { CALL(value) }', "direct"),
        ('table := []struct { value string }{{`example`}}; for _, row := range table { CALL(row.value) }', "table"),
])
def test_guest_loop_pays_attention_to_which_object_owns_the_call(statement, scan):
    prefix = 'package m\nimport "example.org/engine"\nfunc TestGuest() {\n'
    ports = {"input": {"logical": {"module_package": "example.org/engine", "formal_position": 0}}}
    declarations = {"Run": ["input"]}

    def lookup(call):
        body = prefix + "_ = engine.Run\n" + statement.replace("CALL", call) + "\n}\n"
        root = _parser(".go").parse(body.encode()).root_node
        node = next(n for n in root.named_children if n.type == "function_declaration")
        program = {"id": "test", "source": "source", "body_range": [node.start_byte, node.end_byte],
                   "text": body}
        source = {"text": body}
        if scan == "direct":
            return direct_ranges(program, source, ports, declarations, language)
        return language.table_payloads(program, source, ports, declarations)

    assert len(lookup("engine.Run")) == 1
    assert lookup("engine := fakeEngine{}; engine.Run") == []


@pytest.mark.skipif(shutil.which("go") is None, reason="Go literal decoding uses the host Go compiler")
def test_non_utf8_go_literal_keeps_a_reason_and_other_literals(tmp_path, monkeypatch):
    monkeypatch.setenv("GOCACHE", str(tmp_path))
    values = decode_literals([r'"\xff"', '"usable"'])
    assert values[r'"\xff"']["reason"] == "guest_input_not_utf8"
    assert values['"usable"'] == {"text": "usable", "reason": ""}
