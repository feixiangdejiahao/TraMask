from hashlib import sha256
from pathlib import Path

import pytest

from eviweave.go_dispatch_registry import registry


def resolve(files):
    sources = {
        k: {"path": k, "text": s, "sha256": sha256(s.encode()).hexdigest()}
        for k, s in files.items()
    }
    return registry(sources, {v["path"]: v["sha256"] for v in sources.values()})


TABLE = """package catalog
type Entry struct { Word string; Exec func(any) string }
var items = []Entry{{Word:"convert", Exec:render}}
func render(x any) string { return "" }
"""
INDEX = """package catalog
var byWord = map[string]func(any)string{}
func init() { for i, row := range items { byWord[row.Word] = row.Exec; _ = i } }
"""


def test_dispatch_reads_field_roles_from_the_index_and_retains_its_source():
    original = resolve({"table.go": TABLE, "index.go": INDEX})["convert"]
    renamed_table = TABLE.replace(
        'Word:"convert", Exec:render', 'Exec:render, Word:"convert"'
    )

    def rename(s):
        return (
            s.replace("Word", "Label")
            .replace("Exec", "Apply")
            .replace("items", "commands")
        )

    renamed = resolve({"table.go": rename(renamed_table), "index.go": rename(INDEX)})[
        "convert"
    ]
    assert original["result"] == renamed["result"] == "string"
    assert renamed["key_field"] == "Label" and renamed["handler_field"] == "Apply"
    assert renamed["index_uses"][0]["assignment"] == "byLabel[row.Label] = row.Apply"
    assert renamed["handler_check"]["source"] == "table.go"


@pytest.mark.parametrize(
    "index",
    [
        INDEX.replace("byWord[row.Word] = row.Exec", "println(row.Word, i)"),
        INDEX.replace(
            "byWord[row.Word] = row.Exec", "_ = func() { byWord[row.Word] = row.Exec }"
        ),
        INDEX.replace("for i, row", "items := []Entry{}; for i, row"),
        INDEX.replace(
            "byWord[row.Word] = row.Exec",
            "other := Entry{}; byWord[other.Word] = row.Exec",
        ),
        INDEX.replace(
            "byWord[row.Word] = row.Exec",
            "other := Entry{}; byWord[row.Word] = other.Exec",
        ),
        INDEX.replace("package catalog", "package unrelated"),
    ],
)
def test_logging_shadowing_other_rows_and_other_packages_cannot_identify_the_key(index):
    assert resolve({"table.go": TABLE, "index.go": index}) == {}


def test_index_must_belong_to_same_go_package_directory_and_have_a_single_handler():
    assert resolve({"a/table.go": TABLE, "b/index.go": INDEX}) == {}
    combined = {
        str(Path(folder) / name): value
        for folder in ("a", "b")
        for name, value in {"table.go": TABLE, "index.go": INDEX}.items()
    }
    assert resolve(combined) == {}


@pytest.mark.parametrize(
    "handler",
    [
        'func render(x, y any) string { return "" }',
        'func other(x any) string { return "" }',
        'func render(xs ...any) string { /* if len(xs) != 1 {return */ return "" }',
        'func render(xs ...any) string { if len(xs) != 2 { return "" }; return "" }',
        'func render(xs ...any) string { if len(xs) == 1 { return "" }; return "" }',
    ],
)
def test_only_the_indexed_handler_can_supply_a_verified_unary_signature(handler):
    tbl = TABLE.replace('func render(x any) string { return "" }', handler)
    tbl = tbl.replace("Word string;", "Word string; Other func(any)string;")
    tbl = tbl.replace("Exec:render", "Exec:render, Other:unary")
    tbl += '\nfunc unary(x any) string { return "" }\n'
    assert resolve({"table.go": tbl, "index.go": INDEX}) == {}


def test_indirect_registration_links_exact_receiver_key_and_ordinal_to_the_map_write():
    register = """package catalog
type Bucket struct { rows map[string]Record }
type Record struct { Index int }
func (b *Bucket) add(key string, pos int) {
    item := Record{Index:pos}
    b.rows[key] = item
}
func attach(b *Bucket) { for i, row := range items { b.add(row.Word, i) } }
"""
    entry = resolve({"table.go": TABLE, "index.go": register})["convert"]
    assert entry["index_uses"][0]["assignment"] == "b.rows[key] = item"
    for failed in [
        register.replace("Index:pos", "Index:0"),
        register.replace("b.rows[key]", 'b.rows["constant"]'),
        register.replace("attach(b *Bucket)", "attach(b *Other)"),
        register.replace("b.rows[key] = item", "println(key, pos); _ = item"),
    ]:
        assert resolve({"table.go": TABLE, "index.go": failed}) == {}


@pytest.mark.parametrize(
    "guard",
    [
        'if len(xs) != 1 {return ""}',
        'n:=len(xs); if !(n == 2 || n == 1) {return ""}',
    ],
)
def test_variadic_handler_has_a_real_arity_guard_and_ignores_unrelated_annotation(
    guard,
):
    tbl = TABLE.replace("Exec func(any) string", "Exec func(...any) string; Info any")
    tbl = tbl.replace("Exec:render", "Exec:render, Info:new(func(any) bool)")
    tbl = tbl.replace(
        'func render(x any) string { return "" }',
        "func render(xs ...any) string {" + guard + '; return "" }',
    )
    rows = resolve(
        {"table.go": tbl, "index.go": INDEX.replace("func(any)", "func(...any)")}
    )
    assert rows["convert"]["result"] == ""
    overload = "package catalog\nfunc len(xs []any) int { return 1 }"
    assert resolve({"table.go": tbl, "index.go": INDEX, "length.go": overload}) == {}
