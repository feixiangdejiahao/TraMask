"""Local result identities in real Go and Rust source programs."""

import os
import shutil
import subprocess

import pytest

from eviweave.behavior_paths import (
    Uses,
    direct_paths,
    native_whole_result,
    unchanged_at,
)
from tests.path_fixtures import call_sites


def analyze(text, suffix):
    program = {"path": f"demo.{suffix}", "text": text, "label": "U1"}
    workspace = {"uses": [program], "indices": [0], "neighbors": []}
    index = Uses(workspace, [program], call_sites([program]), (), "", {})
    assert not index.roots["U1"].has_error
    return index


def at(index, text):
    (result,) = (a for a in index.calls if index.call(a) == text)
    return result


def paths(index, text):
    return direct_paths(index, at(index, text))


GO = """package main
import "fmt"
type Record struct { ID int }
func pair() (Record,Record) { return Record{7},Record{11} }
func main(){
 a,b := pair()
 alias := a
 a = Record{13}
 fmt.Println(alias.ID, b.ID, a.ID)
}"""

RUST = """struct Row { id: usize }
fn load(id: usize) -> Result<Row, ()> { Ok(Row{id}) }
fn main() -> Result<(), ()> {
 let a = load(7)?;
 let b = load(11).unwrap();
 let Ok(c) = load(13) else { return Err(()); };
 println!("{} {} {}", a.id, b.id, c.id);
 Ok(())
}"""


@pytest.mark.parametrize("suffix,text,tool", [("go", GO, "go"), ("rs", RUST, "rustc")])
def test_executed_results_retain_their_actual_owners(tmp_path, suffix, text, tool):
    index = analyze(text, suffix)
    if suffix == "go":
        assert paths(index, "pair()") == ("alias.ID", "b.ID")
    else:
        for number, owner in zip((7, 11, 13), "abc", strict=True):
            assert paths(index, f"load({number})") == (owner + ".id",)
    if not shutil.which(tool):
        pytest.skip(f"{tool} is unavailable")
    src = tmp_path / f"demo.{suffix}"
    src.write_text(text)
    binary = tmp_path / "probe"
    command = ["go", "build"] if suffix == "go" else ["rustc", "--edition=2021"]
    subprocess.run(
        [*command, "-o", binary, src],
        check=True,
        cwd=tmp_path,
        env=os.environ | {"GOPROXY": "off", "GOSUMDB": "off"},
    )
    assert subprocess.check_output([binary], text=True).strip() == "7 11 13"


def test_go_tuple_and_parallel_assignments_are_distinct():
    index = analyze(
        """package p
func f(){
 var a,b = pair()
 alias:=a
 take(alias,b)
 a.change()
 show(alias.ID,b.Message)
 x,y:=first(),second()
 take(x,y)
 show(x.Items[0].Name,y.Code)
}
""",
        "go",
    )
    assert paths(index, "pair()") == ("b.Message",)
    take = index.events[at(index, "take(alias,b)")]
    start = at(index, "pair()")[1]
    assert take["components"] == {"arg0": [start, 0], "arg1": [start, 1]}
    assert not take["direct"]
    assert not native_whole_result(index, at(index, "pair()"))
    assert paths(index, "first()") == ("x.Items[0].Name",)
    assert paths(index, "second()") == ("y.Code",)
    assert index.events[at(index, "take(x,y)")]["direct"] == {
        "arg0": at(index, "first()")[1],
        "arg1": at(index, "second()")[1],
    }


def test_go_shadow_and_conditional_rebinding_do_not_revive_the_original():
    index = analyze(
        """package p
func f(){
 x:=first()
 if x,err:=second();err==nil{show(x.Second)}
 show(x.First)
 if flag { x=third() }
 show(x.Ambiguous)
}""",
        "go",
    )
    assert paths(index, "first()") == ("x.First",)
    assert paths(index, "second()") == ("x.Second",)
    assert not paths(index, "third()")


def test_rust_question_mark_and_unwrap_only_follow_the_consumed_instance():
    index = analyze(
        """fn f(){
 let x=load(1);
 let a=x.expect("row");
 let x=load(2);
 let b=x?;
 observe(a.first,b.second);
 if let Ok(c)=load(3){observe(c.third);}
 let (_,d)=pair();
 take(d);
}""",
        "rs",
    )
    assert paths(index, "load(1)") == ("a.first",)
    assert paths(index, "load(2)") == ("b.second",)
    assert paths(index, "load(3)") == ("c.third",)
    assert index.events[at(index, "take(d)")]["components"] == {
        "arg0": [at(index, "pair()")[1], 1]
    }


@pytest.mark.parametrize("action", ["alias.id = 20;", "alias.change();"])
def test_rust_alias_mutation_stops_observation(action):
    index = analyze(
        f"fn f(){{let a=load(); let mut alias=a; {action} show(alias.id);}}", "rs"
    )
    assert not paths(index, "load()")
    assert not unchanged_at(index, at(index, "load()"), index.raw["U1"].index(b"show"))


def test_rust_macro_tokens_keep_fields_apart_from_whole_arguments():
    index = analyze(
        """fn f(){
 let x=first();
 assert_eq!(x, 3);
 let y=second();
 assert_eq!(y.value, 4);
 let z=third();
 assert_eq!(z.convert(), 5);
}""",
        "rs",
    )
    assert native_whole_result(index, at(index, "first()"))
    assert not native_whole_result(index, at(index, "second()"))
    assert not native_whole_result(index, at(index, "third()"))
    assert paths(index, "second()") == ("y.value",)
    assert not paths(index, "third()")
