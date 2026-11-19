import hashlib
from pathlib import Path
import runpy
import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.requirement_material_selection import (
    RequirementMaterials, scoped_requirements, select_requirement_materials,
)
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources


def prepare(texts, issue, path='probe.py'):
    programs, sources = [], {}
    for index, text in enumerate(texts):
        source = f'original:{index}'
        sources[source] = {'text': text}
        programs.append({'id': hashlib.sha256(text.encode()).hexdigest(), 'path': path,
            'name': 'probe', 'text': text, 'source': source, 'ranges': [(0, len(text.encode()))],
            'parts': [], 'agent_eligible': index == 0})
    guidance = public_guidance(issue, '')
    analyses = [program_profile(program, collect_material_facts=program['agent_eligible']) for program in programs]
    prepared = prepare_port_sources(programs, analyses, guidance)
    projection = project_material_ports(programs, analyses, guidance, prepared=prepared)
    return RequirementMaterials(programs, projection, sources, {'issue': issue, 'patch': ''}, {})


def test_markdown_title_and_parent_bullet_stay_with_leaf_code():
    issue = 'Catalogue:\n\n- `classify(value)` returns:\n  - `"kind"` for `a.b; c`.\n\nOutput:\n\n`render` retains the value.\n'
    rows = scoped_requirements(issue)
    assert len(rows) == 2
    assert [scope['text'] for scope in rows[0]['scope']] == ['Catalogue', '`classify(value)` returns:']
    assert '`a.b; c`' in rows[0]['body']
    assert [scope['text'] for scope in rows[1]['scope']] == ['Output']


def test_unrelated_donor_call_cannot_supply_rooted_query_word():
    material = prepare([
        "x = target('base')\nprint(x)\n",
        "x = target('other')\nprint(x)\ny = noise('needle')\nprint(y)\n",
        "x = target('needle')\nprint(x)\n",
    ], '`target` accepts needle.')
    pairs = [{'a': 0, 'b': b, 'common': ['target', 'print']} for b in [1, 2]]
    result = select_requirement_materials(material, [0], pairs, {}, budget=1)
    selected = result['arms']['scoped_witness']['candidates'][0]
    assert selected['b'] == 2
    sources = [source['text'] for witness in selected['witnesses'].values()
               for row in witness['source_rows'] for source in row['sources']]
    assert not any('noise' in text for text in sources)


def test_heading_needs_actual_interface_not_import_only():
    material = prepare([
        "import Catalogue\nx = target('special')\nprint(x)\n",
        "x = target('special')\ny = Catalogue.consume(x)\nprint(y)\n",
    ], '`Catalogue`:\n\n`target` accepts special.')
    result = select_requirement_materials(material, [0, 1], [], {}, budget=1)
    selected = result['arms']['scoped_witness']['candidates'][0]
    assert selected['a'] == 1 and selected['b'] is None
    assert result['arms']['scoped_witness']['queries'][0]['scope_names'] == ['Catalogue']


def test_prose_heading_does_not_require_unrelated_same_spelled_interfaces():
    material = prepare([
        "x = target('special')\nprint(x)\n",
        "x = Add('ordinary')\ny = first(x)\nprint(y)\n",
    ], 'Add these methods (first argument is context):\n\n`target` accepts special.')
    query, = material.queries['scoped_witness']
    assert query['scope_names'] == []
    result = select_requirement_materials(material, [0], [], {}, budget=1)
    selected, = result['arms']['scoped_witness']['candidates']
    assert selected['a'] == 0


def test_qualified_heading_keeps_the_namespace_of_the_interface():
    material = prepare([
        "x = target('special')\ny = Other.consume(x)\nprint(y)\n",
        "x = target('special')\ny = Catalogue.consume(x)\nprint(y)\n",
    ], '`Catalogue.consume`:\n\n`target` accepts special.')
    assert all(query['scope_names'] == ['Catalogue.consume']
               for query in material.queries['scoped_witness'])
    result = select_requirement_materials(material, [0, 1], [], {}, budget=1)
    assert result['arms']['scoped_witness']['candidates'][0]['a'] == 1


def test_input_literal_behind_local_definition_is_retained_with_source():
    material = prepare([
        "fixture = ['file007', 'file7']\nx = target(fixture)\nprint(x)\n",
    ], '`target` compares file007 and file7.')
    result = select_requirement_materials(material, [0], [], {}, budget=1)
    witness = next(iter(result['arms']['scoped_witness']['candidates'][0]['witnesses'].values()))
    sources = [source['text'] for row in witness['source_rows'] for source in row['sources']]
    assert all(any(name in source for source in sources) for name in ['file007', 'file7'])


def test_local_support_never_takes_same_name_from_other_function():
    material = prepare([
        "def unrelated():\n    fixture = 'needle'\n    return fixture\n\ndef check(fixture):\n    x = target(fixture)\n    print(x)\n",
    ], '`target` accepts needle.')
    sources = [source['text'] for offer in material.local(0)
               for row in material.evidence(offer)['source_rows'] for source in row['sources']]
    assert not any('needle' in text for text in sources)


@pytest.mark.parametrize('path,text', [
    ('probe.go', 'package main\nfunc check(){ fixture := []string{"file007", "file7"}; x := target(fixture); print(x) }'),
    ('probe.rs', 'fn check(){ let fixture = ["file007", "file7"]; let x = target(fixture); assert!(x); }'),
    ('probe.js', 'const fixture = ["file007", "file7"]; const x = target(fixture); console.log(x);'),
])
def test_local_literal_support_uses_real_language_bindings(path, text):
    material = prepare([text], '`target` compares file007 and file7.', path)
    result = select_requirement_materials(material, [0], [], {}, budget=1)
    witness = next(iter(result['arms']['scoped_witness']['candidates'][0]['witnesses'].values()))
    sources = [source['text'] for row in witness['source_rows'] for source in row['sources']]
    assert all(any(name in source for source in sources) for name in ['file007', 'file7'])


@pytest.mark.parametrize('path,text', [
    ('probe.js', "let fixture = 'needle()'; fixture = 'other()'; const x = target(fixture); console.log(x);"),
    ('probe.rs', 'fn check(){ let mut fixture = "needle()"; fixture = "other()"; let x = target(fixture); assert!(x); }'),
    ('probe.py', "def check():\n    fixture = 'needle()'\n    for fixture in ['other()']:\n        x = target(fixture)\n        print(x)\n"),
])
@pytest.mark.parametrize('opaque', [True, False])
def test_current_provider_is_the_only_rhs_in_the_source_cone(path, text, opaque):
    if not opaque:
        text = text.replace('needle()', 'needle').replace('other()', 'other')
    material = prepare([text], '`target` accepts needle and other.', path)
    row, = [row for row in material.rows if row['api'] == 'target']
    raw = text.encode()
    evidence = [raw[start:end].decode() for start, end in row['spans']]
    assert any('other' in source for source in evidence)
    assert not any('needle' in source for source in evidence)
    # Both literal kinds follow the same parser-owned provider. Scalar source
    # positions are additional receipts and never require a second resolver.
    analysis = program_profile(material.programs[0])
    occurrence, = [row for row in analysis['occurrences'] if row['api'] == 'target']
    kind = 'literals' if opaque else 'scalar_literals'
    original = analysis['operation_sources']['target'][occurrence['profile']][kind]
    assert all('other' in raw[slice(*original[i])].decode()
               for i in occurrence['source_indices'][kind])


def test_option_root_and_atoms_belong_to_the_actual_call():
    text = "run('--watch', 'alpha', 'alpha')\nrun('--other', 'needle', 'needle')\n"
    material = prepare([text], '--watch accepts needle.')
    first, second = [row for row in material.rows if row['api'] == 'run']
    assert first['profile'] == second['profile']
    assert first['targets'] == (('public_option', '--watch'),)
    assert ('option_argument', '--watch', 0, 'alpha') in first['ports']['arg1']
    assert second['targets'] == () and second['target_bindings'] == []
    assert all(atom[0] == 'value' for atoms in second['ports'].values() for atom in atoms)
    result = select_requirement_materials(material, [0], [], {}, budget=1)
    assert result['arms']['scoped_witness']['summary']['objective'] < result['arms']['scoped_union']['summary']['objective']
    assert all('needle' not in source['text'] for offer in material.local(0)
               for row in material.evidence(offer)['source_rows'] for source in row['sources'])


def test_provider_binding_names_only_the_consumer_of_that_occurrence():
    text = "a=build('first')\ntarget(a)\nb=build('second')\ntarget(b)\n"
    material = prepare([text], '`target` handles input.')
    providers = [row for row in material.rows if row['api'] == 'build']
    assert len(providers) == 2 and providers[0]['profile'] == providers[1]['profile']
    for row, consumer_text in zip(providers, ['target(a)', 'target(b)'], strict=True):
        binding, = row['target_bindings']
        assert binding['provider_ranges'] == [('build', *row['occurrence']['range'])]
        assert [text[start:end] for start, end in binding['target_ranges']] == [consumer_text]
        assert row['targets'] == ('target',)


def test_input_relations_follow_each_occurrence_in_a_shared_profile():
    text = "const first={mode:'column',width:10}; render(first); const second={mode:'row',width:20}; render(second);"
    material = prepare([text], '`render` handles mode and width.', 'probe.js')
    first, second = [row for row in material.rows if row['api'] == 'render']
    assert first['profile'] == second['profile']
    for row, mode, width, other in [(first, 'column', '10', 'row'), (second, 'row', '20', 'column')]:
        facts = [atom[1] for atom in row['ports']['arg0'] if atom[0] == 'condition']
        assert ('field_choice', 'mode', ('string', mode)) in facts
        assert ('field_choice', 'width', ('number', width)) in facts
        assert ('field_choice', 'mode', ('string', other)) not in facts
        sources = [text[start:end] for start, end in row['spans']]
        assert f"mode:'{mode}'" in sources and f'width:{width}' in sources
        assert f"mode:'{other}'" not in sources


def test_destructured_input_keeps_existing_field_receipts_without_a_second_resolver():
    text = '''const tests = [[<Box direction="column" width={10}><Box width={5}/></Box>, 10]];
for (const [node, columns] of tests) {
    const output = render(node, {columns});
    console.log(output);
}'''
    material = prepare([text], '`render` handles direction and width.', 'probe.tsx')
    row, = [row for row in material.rows if row['api'] == 'render']
    sources = [text[start:end] for start, end in row['spans']]
    assert 'direction="column"' in sources and 'width={10}' in sources and 'width={5}' in sources


def test_occurrence_projection_keeps_configuration_and_declaration_sources():
    material = prepare(["render({tracks: 'clamp(1, 2)', width: 4});"], 'Support `tracks`.', 'probe.js')
    row, = [row for row in material.rows if row['api'] == 'render']
    assert row['targets'] == (('public_field', 'tracks'),)
    assert any(atom[0] == 'configuration_expression' for atom in row['ports']['arg0'])
    assert row['target_bindings'][0]['source_ranges']
    material = prepare(["class Record:\n value: int\nconvert({'value': 'bad'}, Record)\n"], '`convert` accepts a declared record.')
    row, = [row for row in material.rows if row['api'] == 'convert']
    assert any(atom[0] == 'declaration_argument' for atom in row['ports']['arg0'])


def test_repeated_occurrences_do_not_multiply_requirement_gain():
    single = prepare(["x = target('needle')\nprint(x)\n"], '`target` accepts needle.')
    repeated = prepare(["x = target('needle')\nprint(x)\nx = target('needle')\nprint(x)\n"], '`target` accepts needle.')
    left = select_requirement_materials(single, [0], [], {}, budget=10)
    right = select_requirement_materials(repeated, [0], [], {}, budget=10)
    assert left['arms']['scoped_witness']['summary']['objective'] == right['arms']['scoped_witness']['summary']['objective']
    assert left['arms']['scoped_witness']['summary']['selected_packages'] == right['arms']['scoped_witness']['summary']['selected_packages'] == 1


def test_export_reads_attachment_path_from_actual_source_record():
    exporter = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/pilot_requirement_material_selection.py'))['material_sections']
    program = {'id': 'p', 'source': 'main', 'path': 'main.py', 'text': 'target(x)',
               'ranges': [[0, 9]], 'parts': [{'source': 'helper', 'ranges': [[0, 5]]}]}
    sections = exporter(program, {'main': {'text': 'target(x)', 'path': 'main.py'},
                                 'helper': {'text': 'x = 1\n', 'path': 'helper.py'}})
    assert sections[1]['path'] == 'helper.py' and sections[1]['text'] == 'x = 1'
