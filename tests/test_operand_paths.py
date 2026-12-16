"""Coverage is one observation of a fixed setup with the alternative value."""

import pytest

from tests.path_fixtures import proposals

HOST = """session = codec(level=2)
r = session.convert({'payload': {'rate': 1, 'tag': 'abc'}}, 5)
print(r.data, r.meta)"""
DONOR = """example = codec()
example.convert({'payload': {'rate': 1}}, 12)
example.convert({'payload': {'rate': 0}}, 12)"""
PRIOR = """client = codec(level=2)
alias = client
out = alias.convert({'payload':{'rate':0,'tag':'abc'}},5)
print(out.meta, out.data)"""


def edits(*prior):
    return [
        r
        for r in proposals(HOST, DONOR, *prior, issue="convert rate", suffix="py")
        if r["path"]["slot"] == "rate"
    ]


@pytest.mark.parametrize(
    "prior",
    [
        PRIOR.replace("level=2", "level=1"),
        PRIOR.replace("codec(", "decoder("),
        PRIOR.replace(",'tag':'abc'", ""),
        PRIOR.replace("'abc'", "'a bc'"),
        PRIOR.replace("},5", "},6"),
        PRIOR.replace("out.meta, ", ""),
        PRIOR.replace("print(out.meta, out.data)", ""),
    ],
)
def test_partial_match_does_not_settle_a_joint_read(prior):
    (row,) = edits(prior)
    assert "'rate': 0, 'tag': 'abc'" in row["variant"]
    assert "r.data, r.meta" in row["read"]


def test_do_not_combine_separate_observations_to_establish_coverage():
    assert edits(PRIOR.replace("out.meta, ", ""), PRIOR.replace(", out.data", ""))
    assert not edits(PRIOR)
    assert not edits(PRIOR.replace("out.data", "out.data, out.stats"))


def test_region_change_keeps_the_ambient_literal_and_borrowed_read():
    host = 'const h = parse("outer(a b c d)"); print(h.node.kind);'
    donor = 'parse("inner(a b c)"); parse("inner(a x c)");'
    extra = 'const e = parse("sample"); print(e.node.kind, e.node.size);'
    prior = 'const r = parse("outer(a x c)"); print(r.node.kind);'
    (row,) = proposals(host, donor, extra, prior)
    assert "h.node.size" in row["read"]
    assert not proposals(
        host, donor, extra, prior.replace("r.node.kind", "r.node.kind, r.node.size")
    )
