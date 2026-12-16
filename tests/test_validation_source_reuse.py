"""A lexical analysis belongs to one source version within a single recovery."""

import json
from collections import Counter

from eviweave import test_units, validation_programs
from eviweave.anchors import _parser
from eviweave.validation_programs import repository_test_programs


def test_shared_factory_parses_each_source_version_once(monkeypatch):
    parsed = Counter()

    class CountingParser:
        def __init__(self, suffix):
            self.parser = _parser(suffix)

        def parse(self, raw):
            parsed[raw] += 1
            return self.parser.parse(raw)

    monkeypatch.setattr(test_units, "_parser", CountingParser)
    monkeypatch.setattr(validation_programs, "_parser", CountingParser)
    sources = {
        "support": {
            "path": "/app/support.ts",
            "raw": b'export function register(name) { test(name, () => verify("shared")); }',
        },
        "v1": {
            "path": "/app/run.test.ts",
            "raw": b'import {register} from "./support"; register("first");',
        },
        "v2": {
            "path": "/app/run.test.ts",
            "raw": b'import {register} from "./support"; register("second");',
        },
    }
    result = repository_test_programs(sources)
    assert parsed == Counter(source["raw"] for source in sources.values())
    assert result["unresolved"] == []
    cases = {
        program["source"]: program["factory_registration"]["cases"][0]
        for program in json.loads(json.dumps(result))["programs"]
    }
    assert {sid: case["name"] for sid, case in cases.items()} == {
        "v1": "first",
        "v2": "second",
    }
    assert all(case["template"]["source"] == "support" for case in cases.values())


def test_recovery_does_not_reuse_errors_across_runs():
    source = {"path": "/app/run.test.ts", "raw": b'it("broken",() => '}
    broken = repository_test_programs({"same_id": source})
    assert broken["unresolved"] == [
        {"source": "same_id", "reason": "source_parse_error:/app/run.test.ts"}
    ]
    source["raw"] = b'it("fixed", () => verify(1));'
    fixed = repository_test_programs({"same_id": source})
    assert fixed["unresolved"] == []
    (program,) = fixed["programs"]
    assert 'it("fixed"' in program["text"]
