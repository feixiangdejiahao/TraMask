import pytest
from test_eviweave_program_flow import analyzed, consumer

from eviweave.execution_input_ports import merge_execution_input_projection


def test_empty_projection_keeps_existing_rows_and_adds_unresolved_receipts():
    original = [
        {"use": [{"signature": 0, "ports": (("call", ("use",)),), "receipt": "source"}]}
    ]
    ordinary = {
        "programs": original,
        "port_signatures": 1,
        "unresolved": [{"reason": "source"}],
        "unresolved_ports": [],
        "lexical_targets": False,
    }
    supplement = {
        "programs": [{}],
        "port_signatures": 0,
        "unresolved": [{"reason": "consumer"}],
        "unresolved_ports": [{"reason": "absent_input"}],
        "lexical_targets": True,
    }
    merged = merge_execution_input_projection(ordinary, supplement)
    assert merged["programs"] is original
    assert merged["port_signatures"] == 1
    assert merged["unresolved"] == [{"reason": "source"}, {"reason": "consumer"}]
    assert merged["unresolved_ports"] == [{"reason": "absent_input"}]
    assert merged["lexical_targets"]
    with pytest.raises(ValueError, match="program indices"):
        merge_execution_input_projection(ordinary, dict(supplement, programs=[]))


def test_shared_scope_keeps_shadowed_calls_and_later_overwrites_separate():
    _, analysis = analyzed(
        """
        function run() {
          let item = target();
          const f = () => { const item = inner(); readInner(item); };
          const unrelated = other();
          const alias = item;
          readOuter(alias);
          item = reset();
          readNew(item);
        }
        """,
        "run.ts",
    )
    assert consumer(analysis, "target", "readOuter")
    assert consumer(analysis, "inner", "readInner")
    assert consumer(analysis, "reset", "readNew")
    assert not consumer(analysis, "target", "readInner")
    assert not consumer(analysis, "target", "readNew")
    assert not consumer(analysis, "inner", "readOuter")
