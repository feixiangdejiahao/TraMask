from eviweave.activation import preserve_activation
from eviweave.validation_programs import repository_test_programs
from tests.path_fixtures import proposals


def programs(text, suffix="ts"):
    return repository_test_programs(
        {"a": {"path": "/app/run.test." + suffix, "raw": text.encode()}}
    )["programs"]


def test_host_fixture_survives_different_donor_scope_and_declaration():
    (a,) = programs("""const unit = start();
beforeEach(() => unit.begin());
it('reads', () => unit.read());
""")
    (b,) = programs("""const unit = start();
beforeEach(() => unit.begin( ));
it('other', () => unit.read(2));
""")
    rows = [
        {
            "a": 0,
            "b": d,
            "host": "U1",
            "donor": "U2" if d == 1 else "D1",
            "keep": "keep",
        }
        for d in (1, "D1")
    ]
    for row in preserve_activation(rows, [a, b]):
        assert row["keep"].count("unit.begin()") == 1
        assert "unit.begin( )" not in row["keep"]


def test_factory_is_an_execution_dependency_even_if_not_named_by_test():
    (a,) = programs(
        """import React from 'react';
import {render} from 'x';
it('a', () => render(<i/>));
""",
        "tsx",
    )
    row = {"a": 0, "b": "D1", "host": "U1", "donor": "D1", "keep": "keep"}
    (result,) = preserve_activation([row], [a])
    assert "React from react" in result["keep"]


def test_do_not_treat_unconsumed_handle_as_field_data():
    host = """const Tag=define({size:1});
const scene=make();
scene.attach(Tag({size:2}));
const cursor=scene.select(Tag);
cursor.each(item=>print(item.size));"""
    rows = proposals(host, "define({size:1,weight:0});", issue="define size")
    assert not any(r["path"]["slot"] == "field weight" for r in rows)


def test_setup_uses_lexical_scope_even_if_adjacent_or_registered_later():
    for text in [
        "let unit;beforeEach(()=>unit=make());it('test',()=>unit.read());",
        "let unit; it('test',()=>unit.read()); beforeEach(()=>unit=make());",
    ]:
        (p,) = programs(text)
        row = {"a": 0, "b": "D1", "keep": "base", "host": "U1", "donor": "D1"}
        (result,) = preserve_activation([row], [p])
        assert "unit=make()" in result["keep"]


def test_name_shared_and_local_call_results_separately():
    (p,) = programs("""describe('test', () => {
    const owner = start();
    beforeEach(() => owner.clear());
    it('runs', () => {
        const worker = owner.open();
        worker.visit(x => { const unrelated = f(x); });
    });
});""")
    row = {"a": 0, "b": "D1", "keep": "base", "host": "U1", "donor": "D1"}
    (result,) = preserve_activation([row], [p])
    assert "outside the rows: owner." in result["keep"]
    assert "inside each row after setup: worker." in result["keep"]
    assert "unrelated" not in result["keep"]


def test_later_host_settings_follow_hooks_and_live_object_is_local():
    (p,) = programs("""const owner = suite();
beforeEach(() => owner.configure(true));
it('uses the instance', () => {
    owner.configure(false);
    const client = owner.start();
    client.read();
});""")
    row = {
        "a": 0,
        "b": "D1",
        "keep": "owner.configure(false);",
        "host": "U1",
        "donor": "D1",
    }
    (result,) = preserve_activation([row], [p])
    text = result["keep"]
    assert text.index("owner.configure(true)") < text.index("owner.configure(false)")
    assert "outside the rows: owner." in text
    assert "inside each row after setup: client." in text
