"""A line-reading consumer can distinguish placement with identical input vocabulary."""

import subprocess
import sys

import pytest
from test_eviweave_python_consumer_ports import LIBRARY, example

from eviweave.consumed_input_positions import consumed_input_positions
from eviweave.python_consumer_ports import python_consumer_ports


def case(tmp_path, text, consumer_body):
    original = 'self.results.append(stream.read().decode("utf-8").strip())'
    library = LIBRARY.replace(original, consumer_body)
    programs, *rest = example(tmp_path, input_text=text, library=library)
    model = python_consumer_ports(programs, *rest)
    inventory = [{**p, "agent_eligible": p["id"] == "driver"} for p in programs]
    return inventory, model


def test_bound_position_survives_renaming_and_is_observed(tmp_path):
    text = "result = (\n    'delta',\n    'ω',\n)\n"
    body = (
        "data = stream.read()\n        lines = data.splitlines()\n"
        '        self.results.append(next((n for n, line in enumerate(lines, 1) if b"delta" in line), 0))'
    )
    inventory, model = case(tmp_path, text, body)
    issue = 'Report the physical line of "delta" in the layout.'
    (result,) = consumed_input_positions(inventory, model, issue)
    assert (result["A"], result["B"], result["observer"]) == (
        "driver",
        "input",
        "driver",
    )
    assert result["binding"]["reads"] == ["file-read"]
    (position,) = result["positions"]
    assert position["relation"] == "inside"
    start, end = position["marker_range"]
    assert text.encode()[start:end] == b"delta"
    analysis = LIBRARY.replace(
        'self.results.append(stream.read().decode("utf-8").strip())', body
    )
    start, end = result["line_read"]["range"]
    assert analysis.encode()[start:end] == b"data.splitlines()"
    assert result["observations"][0]["fields"] == [("results", ())]
    output = subprocess.check_output(
        [sys.executable, "-m", "fixturelib", "specimen.py"], cwd=tmp_path
    )
    assert output.strip() == b"2"
    assert (
        subprocess.check_output([sys.executable, "driver.py"], cwd=tmp_path).strip()
        == b"0"
    )

    # Identical tokens, different physical position.
    moved = tmp_path / "moved"
    moved.mkdir()
    inventory, model = case(moved, text.replace("    'delta',", "\n    'delta',"), body)
    (changed,) = consumed_input_positions(inventory, model, issue)
    assert changed["relation_group"][1] != result["relation_group"][1]
    assert changed["positions"][0]["line_distance"] == position["line_distance"] + 1
    moved_output = subprocess.check_output(
        [sys.executable, "-m", "fixturelib", "specimen.py"], cwd=moved
    )
    assert moved_output.strip() == b"3"

    indented = tmp_path / "indented"
    indented.mkdir()
    inventory, model = case(indented, text.replace("\n)\n", "\n    )\n"), body)
    (shifted,) = consumed_input_positions(inventory, model, issue)
    assert shifted["positions"][0]["end_column"] == position["end_column"] + 4
    assert shifted["relation_group"][1] != result["relation_group"][1]
    assert (
        subprocess.check_output(
            [sys.executable, "-m", "fixturelib", "specimen.py"], cwd=indented
        ).strip()
        == b"2"
    )


@pytest.mark.parametrize(
    "body",
    [
        "data = stream.read()\n        lines = filename.splitlines()\n        self.results.append(len(lines))",
        "data = stream.read()\n        data = filename\n        self.results.append(data.splitlines())",
        "self.results.append(len(stream.read()))",
    ],
)
def test_other_value_or_position_independent_reader_has_no_match(tmp_path, body):
    inventory, model = case(tmp_path, "x = (\n # separator\n 1,\n)\n", body)
    assert consumed_input_positions(inventory, model, "Use # separator") == []


def test_unbound_argv_other_port_and_unmentioned_marker_do_not_match(tmp_path):
    text = "x = (\n # fence\n 1,\n)\n"
    body = "self.results.append(len(stream.read().splitlines()))"
    inventory, model = case(tmp_path, text, body)
    assert consumed_input_positions(inventory, model, "Use # elsewhere") == []
    (result,) = consumed_input_positions(inventory, model, "Use # fence")
    (pos,) = result["positions"]
    assert text.encode()[slice(*pos["marker_range"])] == b"# fence"
    ops = model["projection"]["programs"][1]
    receipt = next(iter(ops.values()))[0]["receipt"]
    binding = receipt["consumer_input"]["input_bindings"][0]
    arguments = binding["argument_bindings"]
    binding["argument_bindings"] = []
    assert consumed_input_positions(inventory, model, "Use # fence") == []
    binding["argument_bindings"] = arguments
    receipt["canonical_stream_slot"] = {
        **receipt["canonical_stream_slot"],
        "slot": "different_parameter",
    }
    assert consumed_input_positions(inventory, model, "Use # fence") == []
