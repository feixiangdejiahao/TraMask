"""Source fragments must keep the side and source version of each selected use."""

from hashlib import sha256

from eviweave.usage_projection import project_source_excerpts


def test_shared_attachment_is_not_attributed_to_every_pair_or_version():
    def evidence(text):
        raw = text.encode()
        return {
            "excerpts": [
                {
                    "path": "lib/read.ts",
                    "sha256": sha256(raw).hexdigest(),
                    "spans": [{"bytes": [0, len(raw)], "text": text}],
                }
            ]
        }

    old, new = evidence("read(a)"), evidence("read(b)")
    result = project_source_excerpts(
        [
            {"rank": 1, "A": {"excerpts": []}, "B": old},
            {"rank": 4, "A": old, "B": new},
        ]
    )
    first, second = result.split("--- ")[1:]
    assert first.startswith("P1.B, P4.A ") and first.count("read(a)") == 1
    assert second.startswith("P4.B ") and second.endswith("read(b)")
    assert "P1.A" not in result
