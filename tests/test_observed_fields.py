"""A read of an overwritten result cannot support a read at return time."""

import pytest

from eviweave.behavior_paths import Uses, direct_paths
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile


def fields(text, path="sample.ts"):
    p = {"label": "U1", "path": path, "text": text}
    ws = {"uses": [p], "indices": [0], "neighbors": []}
    sites = operation_sites(program_profile(p))
    index = Uses(ws, [p], [sites], [], "", {})
    (at,) = index.by_api["decode"]
    return direct_paths(index, at)


@pytest.mark.parametrize(
    "source",
    ["x", "(x)", "(/*a*/x)", "x as any", "<Node>x", "(x as Node)!", "x satisfies Node"],
)
def test_wrapped_alias_is_the_same_object_for_reads_and_writes(source):
    setup = f"const x=decode('A') as Node; const y={source}; "
    assert fields(setup + "print((y as Node).items[0].id);") == ("x.items[0].id",)
    assert fields(setup + "y.value=7; print(x.value);") == ()


@pytest.mark.parametrize(
    "write",
    [
        "delete x.value;",
        "delete (y as Node).value;",
        "delete y['value'];",
        "y.value++;",
        "y.value+=1;",
        "(y!).update();",
    ],
)
def test_stop_at_a_possible_change_through_any_alias(write):
    setup = "const x=decode(7);const y=x; print(y.first);"
    assert fields(setup + write + "print(x.value);") == ("x.first",)


def test_python_delete_and_unrelated_writes():
    setup = "x=decode(7)\ny=(x)\n"
    assert fields(setup + "del y.value\nprint(x.value)", "test.py") == ()
    assert fields(setup + "del z.value\nprint(y.value)", "test.py") == ("x.value",)


def test_projected_value_is_not_an_alias_of_its_parent():
    assert fields("const x=decode(7);const y=x.first;print(y.unrelated);") == (
        "x.first",
    )
