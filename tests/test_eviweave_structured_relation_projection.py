"""The fresh structured path preserves serialized profiles and source ranking."""
import hashlib
import json

import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources


@pytest.mark.parametrize('path,text,issue', [
    ('probe.py', 'x = build(1)\ny = target(x)\nassert y == 2\n', 'Support `target`.'),
    ('probe.go', 'package p\nfunc f(){ x := Run(`a := 1; f(a)`); if ok { x.Clone() }; x.Close() }', 'Support `Clone`.'),
    ('probe.tsx', 'const x = render(<Box width={2}/>); if (x) { assert.equal(x, 1); }', 'Support `render` and `width`.'),
    ('probe.rs', 'fn f(){ let x = build(1); assert_eq!(target(x), 2); }', 'Support `target`.'),
    ('probe.rs', 'fn f(){ run_test_actions([TestAction::run(indoc! {r#"f()"#}), TestAction::assert_eq("x", 2)]); }', 'Support `run`.'),
])
def test_preseeded_projection_keeps_all_source_fields_and_choices(path, text, issue):
    # Equal primary text is still two distinct real source/part identities.
    materials = [dict(id=hashlib.sha256(str(i).encode()).hexdigest(), path=path,
                      text=text, name='probe', kind='repository_test',
                      source=f'version:{i}', ranges=[[0, len(text.encode())]],
                      parts=[{'source': f'helper:{i}', 'ranges': [[i, i + 1]]}]) for i in range(2)]
    cache = {}
    plain = [program_profile(p, collect_material_facts=True) for p in materials]
    structured = [program_profile(p, collect_material_facts=True, relation_projections=cache) for p in materials]
    assert structured == plain
    assert json.dumps(structured) == json.dumps(plain)
    guidance = public_guidance(issue, '')
    expected = prepare_port_sources(materials, plain, guidance)
    keys_before = set(cache)
    actual = prepare_port_sources(materials, structured, guidance, projections=cache)
    assert set(cache) == keys_before
    assert actual == expected
    old_projection = project_material_ports(materials, plain, guidance, prepared=expected)
    new_projection = project_material_ports(materials, structured, guidance, prepared=actual)
    assert new_projection == old_projection
    pairs = [{'a': 0, 'b': 1, 'common': sorted(plain[0]['operations']), 'bytes': 2 * len(text.encode())}]
    assert rank_uniform_materials(materials, [0], pairs, new_projection, budget=10) == \
           rank_uniform_materials(materials, [0], pairs, old_projection, budget=10)
    assert materials[0]['source'] != materials[1]['source']
    assert materials[0]['parts'] != materials[1]['parts']
