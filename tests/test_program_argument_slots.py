"""The same executable inputs must occupy the same slots in both source fragments."""

import pytest

from eviweave.context_material import _reuse_locations
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile


def contrast(path, a, b):
    pair = {"rank": 1}
    sites = {}
    operands = []
    for side, source in zip("AB", (a, b), strict=True):
        pair[side] = {"text": source, "path": path}
        profile = program_profile(pair[side])
        assert not profile["issues"]
        sites[side] = operation_sites(profile)["sites"]
        (target,) = [c for c in sites[side] if c["api"] == "target"]
        operands.append(
            [
                (item["slot"], source.encode()[slice(*item["range"])].decode())
                for item in target["inputs"]
            ]
        )
    hints = list(_reuse_locations(pair, {"common": ["target"]}, sites, ""))
    return operands, hints


@pytest.mark.parametrize(
    ("path", "template", "comment"),
    [
        ("example.py", "target(1, %s2)", "# 说明\n"),
        ("example.js", "target(1, %s2)", "// 说明\n"),
        ("example.ts", "target(1, %s2)", "/* 说明 */"),
        ("example.go", "package p\nfunc f(){target(1, %s2)}", "/* 说明 */"),
        ("example.rs", "fn main(){target(1, %s2);}", "/* 说明 */"),
        ("example.rs", "fn main(){target(1, %s2);}", "// 说明\n"),
    ],
)
def test_comment_cannot_move_a_real_argument(path, template, comment):
    a, b = template % comment, template % ""
    operands, hints = contrast(path, a, b)
    assert operands == [[("arg0", "1"), ("arg1", "2")]] * 2
    assert not hints
    _, hints = contrast(path, a, b.replace("2)", "3)"))
    assert "(arg1)" in hints[0]


def test_generator_body_and_clauses_belong_to_one_argument():
    a = "target(x for x in xs if x)"
    b = "target((x for x in xs if x))"
    operands, hints = contrast("example.py", a, b)
    assert operands == [[("arg0", "(x for x in xs if x)")]] * 2
    assert not hints
    _, hints = contrast("example.py", a, "target(x for x in xs if not x)")
    assert "(arg0)" in hints[0]


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("x.py", "def use(x, mode):\n    target(mode)\nuse(0, # mode\n    'source()')"),
        (
            "x.rs",
            'fn run(x: i32, /* mode */ mode: &str) {target(mode);} fn main(){run(0, "source()");}',
        ),
    ],
)
def test_helper_parameter_receives_the_correct_actual_input(path, source):
    profile = program_profile({"text": source, "path": path})
    assert not profile["issues"]
    (target,) = profile["operations"]["target"]
    assert ("input_call", "source") in target[2]
