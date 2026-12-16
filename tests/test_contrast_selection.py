"""Exercise the final comparison budget with real source-level contrasts."""

import pytest

from tests.path_fixtures import proposals

EXPLICIT = 'start(user, {storage, enabled:false, note:"a b"});'
DEFAULT = 'start(user, {storage, note:"a b"});'
GUARD = (
    "export function start(user, {enabled = true}) { if (enabled === true) load(); }"
)
IDEA = {
    "host": "U1",
    "donor": "X1",
    "keep": "Use the same storage with enabled: false.",
    "control": "Store one item.",
    "variant": "Store two items.",
    "read": "Count items on the first load.",
}


def rank(sources, ideas, surrounding=GUARD, *, symbol="start"):
    declaration = f'import {{{symbol}}} from "./start.js";\n'
    return proposals(
        *(declaration + body for body in sources),
        sources=[("/app/start.ts", surrounding.encode())],
        ideas=ideas,
    )


@pytest.mark.parametrize(
    "body", [GUARD, GUARD.replace("if (enabled === true) load();", "return 1;")]
)
def test_declaration_is_not_permission_to_mutate_an_explicit_control(body):
    (row,) = rank([EXPLICIT, "storage.store(first, second);", DEFAULT], [IDEA], body)
    assert row["path"]["origin"] == "semantic"
    assert all(row[k] == v for k, v in IDEA.items())


@pytest.mark.parametrize(
    "explicit, omitted, guard",
    [
        (EXPLICIT, DEFAULT.replace("user", "another"), GUARD),
        (EXPLICIT, DEFAULT.replace("a b", "ab"), GUARD),
        (EXPLICIT, DEFAULT.replace("start", "restart"), GUARD),
        (EXPLICIT, DEFAULT, GUARD.replace("true", "false")),
        (EXPLICIT, DEFAULT, "// " + GUARD),
        (EXPLICIT, DEFAULT, 'const msg = "' + GUARD + '";'),
        (EXPLICIT, DEFAULT, GUARD.replace("start", "other")),
        (EXPLICIT, DEFAULT, GUARD.replace("user, ", "")),
        (EXPLICIT, DEFAULT, GUARD.replace(" = true", "")),
        (
            EXPLICIT.replace("storage", 'storage, "storage":other'),
            DEFAULT.replace("storage", 'storage, "storage":other'),
            GUARD,
        ),
        (
            EXPLICIT.replace("storage", "...base"),
            DEFAULT.replace("storage", "...base"),
            GUARD,
        ),
    ],
)
def test_require_a_unique_setting_same_other_arguments_and_opposite_guard(
    explicit, omitted, guard
):
    (row,) = rank([explicit, omitted], [IDEA], guard)
    assert row["keep"] == IDEA["keep"]
    assert row["path"]["origin"] == "semantic"


@pytest.mark.parametrize(
    "change",
    [
        {"control": "Start with enabled set to false."},
        {"variant": "Start with enabled set to true."},
        {"keep": EXPLICIT},
    ],
)
def test_leave_the_subject_of_a_contrast_and_literal_source_intact(change):
    idea = {**IDEA, **change}
    (row,) = rank([EXPLICIT, DEFAULT], [idea])
    assert all(row[k] == v for k, v in idea.items())


def test_static_transfer_displaces_last_hypothesis_but_preserves_invalid_rank():
    sources = [
        'store.refresh(key, "before");\nstore.refresh(key, "before");',
        'const r = store.refresh(key, "after");\nprint(r.count);',
    ]
    ideas = [dict(IDEA, variant=f"Store {n} items.") for n in range(1, 11)]
    ideas[1]["donor"] = "X99"
    rows = rank(sources, ideas, surrounding="")
    assert [r["rank"] for r in rows] == list(range(1, 11))
    assert rows[0]["path"]["origin"] == "program"
    assert rows[0]["path"]["window"][0]["api"] == "refresh"
    assert "invalid" in rows[1]
    assert [r["variant"] for r in rows[2:]] == [
        r["variant"] for r in [ideas[0], *ideas[2:-1]]
    ]


def test_only_exact_citations_bind_the_call_and_its_operand():
    idea = dict(IDEA, target="enabled:false", source="store(first")
    (row,) = rank([EXPLICIT, "storage.store(first, second);", DEFAULT], [idea])
    assert row["path"]["at"]["call"] == 0
    assert row["path"]["slot"] == "arg1"
    assert row["path"]["from_use"]["call"] == 0
    (row,) = rank(
        [EXPLICIT + EXPLICIT, "storage.store(first, second);", DEFAULT], [idea]
    )
    assert row["path"]["at"]["call"] is None
    assert row["path"]["slot"] == "unresolved"
