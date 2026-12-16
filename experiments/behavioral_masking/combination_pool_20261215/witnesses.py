"""Manual, post-selection checks. No examples here are available to ranking."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from project import POOL, ROOT, read

from eviweave.execution import run_in_checkpoint


def examples(sid, contrast):
    material = read(POOL / sid / "pool.pkl.gz")["material"]
    if sid == "S005":
        host = (
            material[14]["text"]
            .split("const t = jsonSchemaToType(", 1)[1]
            .split(")\n", 1)[0]
        )
        history = [material[i]["text"].split('test("', 1)[1] for i in (38, 46)]
        return (
            """import {jsonSchemaToType} from '@ark/json-schema'
function test(name,fn) {
    try { fn() } catch(e) { console.log(name, e.name, e.message) }
}
it("recursive edge", () => {
    const schema = """
            + host
            + """
    const props = schema.$defs.tree.properties
    const ref = props.child
    for (const literal of [1, 2, 'a']) {
        props.child = {anyOf: [ref, {enum: [literal]}]}
        test(String(literal), () => {
            const t = jsonSchemaToType(schema)
            console.log('recursive edge', literal, t.allows({name:'x',child:literal}))
        })
    }
"""
            + "\n".join('test("' + h for h in history)
            + "\n})\n"
        )
    if sid == "S007":
        return """import subprocess, sys
def test_eviweave_oracle_pilot(tmp_path):
    a = tmp_path / 'a.py'
    a.write_text('import os\\nos.system("ls")\\n')
    r = subprocess.run([sys.executable, "-m", "bandit", str(a), "--warm-cache",
                        "--cache-dir", str(tmp_path / ".cache"), "-f", "json"],
                       cwd=tmp_path, capture_output=True, timeout=60)
    print("warm",r.returncode,len(r.stdout),r.stdout[:80],r.stderr[:100])
"""
    if sid == "S013":
        return (
            material[72]["text"].split("assert partial_structure")[0]
            + """
def test_eviweave_oracle_pilot():
    print("partial",r.value,r.is_complete)
"""
        )
    if sid == "S020":
        host = material[17]["text"].split("        assert.deepStrictEqual")[0]
        host = host.replace(
            'it.effect("maps', 'for (const label of ["x","a"]) it.effect(label+" maps'
        )
        return (
            host.replace('new A({ a: "x" })', "new A({ a: label })")
            + """
        console.log("elements",label,Chunk.toReadonlyArray(values).map(x => [typeof x, x instanceof Uint8Array]))
      }))
})
})
"""
        )
    if sid == "S030":
        code = material[21]["text"].split("# empty streaming body")[0]
        return (
            code
            + r"""
def test_eviweave_oracle_pilot():
    for body in [b"",b"--BOUNDARY\r\n\r\nx\r\n"]:
        r = httpx.Response(200,headers={"Content-Type":"multipart/mixed; boundary=BOUNDARY"},
                           stream=IteratorByteStream(iter([body])))
        try:
            list(r.iter_multipart())
        except httpx.DecodingError:
            print("decode",len(body),"closed",r.is_closed)
        else:
            print("ok",len(body),"closed",r.is_closed)
"""
        )
    if sid == "S066":
        a = material[45]["text"]
        call = next(line for line in a.splitlines() if "const result" in line)
        changed = call.replace("'preserve'", "'upper'").replace(
            "const result", "const changed"
        )
        return a.replace(
            call, call + "\n" + changed + "\n    console.log('upper',changed);"
        )
    if sid == "S072" and contrast:
        chunks = ["import { it } from 'vitest';", "import SuperJSON from './index.js';"]
        for run, rank in (("r01", 5), ("r02", 3)):
            path = (
                ROOT
                / f"20261215_combination_pool_fieldorder_{run}"
                / sid
                / "mixed.json"
            )
            row = json.loads(path.read_text())[rank - 1]
            setup = (
                material[row["a"]]["text"]
                .split("    const sj = ", 1)[1]
                .split("    expect(")[0]
            )
            assert setup.startswith(row["original"])
            for part in ("original", "edited"):
                code = setup.replace(row["original"], row[part], 1)
                chunks.extend([f"it('{run} {part}',()=>{{", "    const sj = " + code])
                if run == "r01":
                    chunks.append("""let threw=false
                    try { sj.parse(sj.stringify(a)) } catch { threw=true }
                    console.log("threw",threw)""")
                else:
                    chunks.append('console.log("message",out.cause?.cause?.message)')
                chunks.append("})")
        return "\n".join(chunks)
    if sid == "S072":
        chunks = ["import { it } from 'vitest';", "import SuperJSON from './index.js';"]
        for i, readout in [(8, "out.cause?.cause?.message"), (29, "depth")]:
            host = (
                material[i]["text"]
                .split("    const sj = ", 1)[1]
                .split("    expect(")[0]
            )
            for mode in ("deep", "direct"):
                chunks.extend(
                    [
                        f"it('{i} {mode}',()=>{{",
                        "    const sj = " + host.replace("'deep'", "'" + mode + "'"),
                        f"    console.log('depth {i} {mode}',{readout})",
                        "})",
                    ]
                )
        return "\n".join(chunks)
    if sid == "S038":
        return """import {kea, resetContext} from '../../src'
for(const enable of [false,true]) {
  test('mounted after config change '+enable,()=>{
    resetContext({createStore:true})
    const logic = kea({reducers:{value:['x',{}]}})
    resetContext(enable ? {createStore:true,atomicSelectors:true} : {createStore:true})
    logic.mount()
    console.log("health", enable, typeof logic.selectorHealth)
    logic.unmount()
  })
}
"""
    if sid == "S083":
        src = material[14]["text"].split("      hooks.done")[0]
        if contrast:
            src = src.replace(
                "require('../public/testem/qunit_adapter');",
                """require('vm').runInThisContext(
            require('fs').readFileSync(require.resolve('../public/testem/qunit_adapter'),'utf8')
            + '\\n;qunitAdapter;');""",
            )
        return (
            src
            + """      const count = () => global.emit.getCalls().filter(c=>c.args[0]==='all-test-results').length;
      console.log("testDone",count());
      hooks.done({runtime:1});
      console.log("done",count());
      hooks.done({runtime:1});
      console.log("done twice",count());
    })
})
})
"""
        )
    if sid == "S034":
        code = material[8]["text"].split("t.is(output")[0]
        nested = next(
            line
            for line in material[5]["text"].splitlines()
            if "['nested grid'" in line
        )
        node = nested.split(", ", 1)[1].rsplit(", 20]", 1)[0]
        if contrast:
            code = code.replace("minmax(5, 10) 1fr", "minmax(5, 10) 5")
        return (
            code.replace(
                "test from 'ava';", "test from 'ava';\nimport React from 'react';"
            ).replace("maximum', t =>", "maximum', async t =>")
            + f"""console.log("fixed",JSON.stringify(output))
        const nested = await renderToStringAsync({node}, {{columns:20}})
        console.log("nested",JSON.stringify(nested))
        t.pass()
}})
"""
        )
    if sid == "S041":
        source = material[61]["text"].replace(
            "./packages/core/src/index", "../src/index"
        )
        imports, body = source.split("const Position =")
        return (
            imports
            + """import {it} from 'vitest'
it('two snapshots', () => {
const Position ="""
            + body.replace("console.log('registry', registry);", "")
            + "\n})\n"
        )
    if sid == "S042":
        original = (
            material[11]["text"]
            .replace(
                "expect(world.query(Removed(Likes(apple)))).toHaveLength(0);",
                "console.log('before',Array.from(world.query(Removed(Likes(apple)))));",
            )
            .replace(
                "expect(world.query(Removed(Likes(apple)))).toContain(player);",
                "console.log('after',player,Array.from(world.query(Removed(Likes(apple)))));",
            )
        )
        before = (
            original.split("describe(", 1)[1]
            .replace("  const Removed = createRemoved();", "")
            .replace(
                "  const apple =", "  const Removed = createRemoved();\n  const apple ="
            )
        )
        if contrast:
            return original.split("describe(", 1)[0] + "describe(" + before
        return (
            original
            + "\ndescribe("
            + before.replace("'debug'", "'register before spawn'")
        )
    if sid == "S043" and contrast:
        return examples(sid, False).replace(
            "console.log('after', joint, person, observe())",
            "const fresh=world.spawn(); fresh.add(Likes(alice)); console.log('after',joint,person,fresh,observe())",
        )
    if sid == "S043":
        host = material[3]["text"].split("        person.add(Likes(bob));")[0]
        return (
            host.replace(
                "it('detects",
                "for (const joint of [false,true]) it(String(joint)+' detects",
            )
            + """
        person.add(Likes(bob))
        const observe = () => joint
          ? Array.from(world.query(Added(Likes(alice)), Added(Likes)))
          : [Array.from(world.query(Added(Likes(alice)))), Array.from(world.query(Added(Likes)))]
        console.log('before', joint, observe())
        person.add(Likes(alice))
        console.log('after', joint, person, observe())
    })
})
"""
        )
    if sid == "S045":
        return (
            material[74]["text"].replace(
                "    pos0, pos1",
                "    print('indices',idxs,'calls',calls)\n    pos0, pos1",
            )
            + """
def test_eviweave_oracle_pilot():
    asyncio.run(test_abatch_as_completed_consecutive())
"""
        )
    raise ValueError(sid)


def replay(job):
    sid, arm, path = job
    slot = (
        ROOT
        / "20261214_construct_reuse_reuse01/eval/cases"
        / sid
        / "01"
        / ("native_" + arm)
    )
    plan = json.loads((slot / "plan.json").read_text())
    (target,) = plan.pop("files")
    result = run_in_checkpoint(
        **plan, files=[(path, target["destination"])], out=path.parent / arm
    )
    return sid, arm, result["status"], result["execution"]["returncode"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("cases", nargs="+")
    parser.add_argument("--contrast", action="store_true")
    args = parser.parse_args()
    args.out.mkdir()
    jobs = []
    for sid in args.cases:
        folder = args.out / sid
        folder.mkdir()
        path = folder / "read.txt"
        path.write_text(examples(sid, args.contrast))
        for arm in ("delivered", "reference"):
            jobs.append((sid, arm, path))
    with ThreadPoolExecutor(max_workers=4) as workers:
        for row in workers.map(replay, jobs):
            print(*row)
