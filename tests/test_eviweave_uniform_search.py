import copy
import hashlib

import pytest

from eviweave.anchors import _parser
from eviweave.program_search import analyze_programs, search_program_pairs
from eviweave.program_ranking import public_guidance
from eviweave.rust_footprints import source_footprints
from eviweave.source_parameter_relations import source_parameter_model
from eviweave.validation_programs import recover_validation_programs


def material(identity, text):
    return {'id': identity, 'source': identity, 'path': '/tmp/probe.py',
            'sha256': hashlib.sha256(text.encode()).hexdigest(), 'name': 'probe',
            'text': text, 'ranges': [[0, len(text.encode())]],
            'body_range': [0, len(text.encode())], 'kind': 'direct_script',
            'carrier_ids': [identity], 'execution_actions': [], 'parts': [],
            'support_sources': [identity]}


def test_actual_program_recovery_search_honors_one_joint_material_budget():
    agent = material('a', 'r=target({"enabled": True})\nassert r.value == 1\n')
    other = material('b', 'r=target({"enabled": False})\nassert r.value == 0\n')
    issue = 'The `target` operation supports enabled inputs.'
    result = search_program_pairs([agent], [other], budget=1, selection='uniform_relations',
                                  guidance=public_guidance(issue, ''),
                                  source_effects=source_footprints({}, ''),
                                  parameter_relations=source_parameter_model(issue, '', {}),
                                  sources={}, submitted_sha={})
    assert len(result['candidates']) == 1
    assert result['candidates'][0]['A'] == 'a'
    assert result['summary']['candidate_AB'] == 1
    assert result['summary']['candidate_A_only'] == 1
    assert result['uniform_atom_table']


def test_called_go_definitions_enter_only_their_bound_agent_pairs():
    files = {
        '/app/go.mod': 'module example.org/sample\n',
        '/app/widget.go': 'package sample\ntype Widget struct{}\n'
                          'func Build() Widget { ping(); return Widget{} }\n'
                          'func ping() {}\n'
                          'func (w Widget) Attach() {}\n',
        '/app/check_test.go': 'package sample\nfunc check() { Build().Attach() }\n',
        '/tmp/other.go': 'package other\nfunc other() { ping() }\n',
    }
    sources = {path: {'path': path, 'text': text,
                      'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for path, text in files.items()}
    agents = []
    for identity, path in [('a', '/app/check_test.go'), ('other', '/tmp/other.go')]:
        agents.append({**material(identity, files[path]), 'source': path, 'path': path,
                       'support_sources': [path]})
    issue = 'The `Attach` operation preserves its receiver.'
    options = dict(budget=10, selection='uniform_relations', guidance=public_guidance(issue, ''),
                   source_effects=source_footprints({}, ''),
                   parameter_relations=source_parameter_model(issue, '', {}), sources=sources,
                   submitted_sha={path: row['sha256'] for path, row in sources.items()
                                  if not path.endswith('_test.go') and not path.startswith('/tmp/')})
    old = search_program_pairs(agents, [], **options)
    new = search_program_pairs(agents, [], include_called_definitions=True, **options)
    assert old['source_declaration_relations']['go']['connections'] == []
    connections = new['source_declaration_relations']['go']['connections']
    assert len(connections) == 2 and {row['A'] for row in connections} == {'a'}
    # The other A shares ping with Build's closed body, but its call has no
    # binding to this package. New donors must not enter global peer postings.
    assert new['summary']['connected_AB_domain'] == old['summary']['connected_AB_domain'] + 2
    assert {p['name'] for p in new['programs'] if p['kind'] == 'production_declaration_caller'} == {'Build', 'Attach'}


@pytest.mark.parametrize('suffix,entry_path,files,expected_part,required,excluded,link_kind', [
    ('.rs', '/app/tests/check.rs', {
        '/app/tests/check.rs': 'mod helper; use crate::helper::consume;\n#[test]\nfn check() { consume(9); }\n',
        '/app/tests/helper.rs': 'pub fn consume(value: i32) { println!("{}", value); }\n'
                               'pub fn unrelated() { panic!("outside material"); }\n',
    }, '/app/tests/helper.rs', 'fn consume', 'fn unrelated', 'rust'),
    ('.go', '/app/check_test.go', {
        '/app/go.mod': 'module example.org/sample\n',
        '/app/check_test.go': 'package sample\nimport dep "example.org/sample/kinds"\n'
                              'func check() { if observe(dep.Second) == 0 { panic("zero") } }\n'
                              'func observe(value int) int { return value }\n',
        '/app/kinds/kinds.go': 'package kinds\nconst (\n First = iota + 1\n Second\n Third\n)\n'
                               'const Unrelated = "outside material"\n',
    }, '/app/kinds/kinds.go', 'Third', 'Unrelated', 'go_constants'),
])
def test_search_delivers_imported_source_material(suffix, entry_path, files, expected_part,
                                                 required, excluded, link_kind):
    sources = {path: {'path': path, 'text': text,
                      'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for path, text in files.items()}
    raw = files[entry_path].encode()
    tree = _parser(suffix).parse(raw).root_node
    declaration = next(node for node in tree.named_children
                       if node.type in {'function_item', 'function_declaration'}
                       and node.child_by_field_name('name').text == b'check')
    carriers = [{'id': 'entry', 'source': entry_path, 'name': 'check',
                 'start': declaration.start_byte, 'end': declaration.end_byte,
                 'kind': 'formal_test', 'execution_actions': []}]
    programs = recover_validation_programs(carriers, {
        path: {'path': path, 'raw': text.encode()} for path, text in files.items()})['programs']
    issue = 'The `consume` and `observe` operations must preserve their input value.'
    result = search_program_pairs(programs, [], budget=1, selection='uniform_relations',
                                  guidance=public_guidance(issue, ''),
                                  source_effects=source_footprints({}, ''),
                                  parameter_relations=source_parameter_model(issue, '', {}),
                                  sources=sources,
                                  submitted_sha={path: row['sha256'] for path, row in sources.items()})
    candidate, = result['candidates']
    material = next(program for program in result['programs'] if program['id'] == candidate['A'])
    assert material['id'] == programs[0]['id']
    assert material['body_range'] == programs[0]['body_range']
    attachment = next(part for part in material['parts'] if part['source'] == expected_part)
    text = '\n'.join(files[expected_part].encode()[a:b].decode() for a, b in attachment['ranges'])
    assert required in text and excluded not in text
    assert result['source_material_links'][link_kind]['connections']


def test_analysis_cache_reuses_text_but_invalidates_edits_and_material_role():
    agent = {**material('old', 'value = target(enabled=True)\nassert value == 1\n'),
             'agent_eligible': True}
    peer = {**material('peer', 'other(4)\n'), 'agent_eligible': False}
    cache = {}
    first, relations, stats = analyze_programs([agent, peer], cache=cache)
    assert stats['computed'] == 2
    snapshot = copy.deepcopy((first, relations))
    newer_identity = {**agent, 'id': 'new', 'source': 'new-source',
                      'ranges': [[100, 100 + len(agent['text'])]]}
    repeated = analyze_programs([newer_identity], cache=cache)
    assert repeated[:2] == ([first[0]], [relations[0]])
    assert repeated[2] == {'computed': 0, 'reused': 1, 'retained_keys': 1}
    edited = {**newer_identity, 'text': agent['text'].replace('True', 'False')}
    changed = analyze_programs([edited], cache=cache)
    assert changed[2]['computed'] == 1
    assert changed[:2] == analyze_programs([edited])[:2]
    assert changed[0] != repeated[0]
    repository_role = {**edited, 'agent_eligible': False}
    reclassified = analyze_programs([repository_role], cache=cache)
    assert reclassified[2]['computed'] == 1
    assert 'material_source_facts' not in reclassified[0][0]
    assert (first, relations) == snapshot


def test_cached_search_rebinds_current_material_identity_and_recomputes_selection():
    text = 'r = target({"enabled": True})\nassert r.value == 1\n'
    agent = material('old-agent', text)
    other = material('other', text.replace('True', 'False'))
    issue = 'The `target` operation supports enabled inputs.'
    options = dict(budget=1, selection='uniform_relations',
                   guidance=public_guidance(issue, ''),
                   source_effects=source_footprints({}, ''),
                   parameter_relations=source_parameter_model(issue, '', {}),
                   sources={}, submitted_sha={})
    cache = {}
    search_program_pairs([agent], [other], analysis_cache=cache, **options)
    stored = copy.deepcopy(cache)
    current = material('current-agent', text)
    updated = search_program_pairs([current], [other], analysis_cache=cache, **options)
    cold = search_program_pairs([current], [other], **options)
    assert updated['summary']['analysis_reuse']['computed'] == 0
    assert updated['summary']['analysis_reuse']['reused'] == 2
    assert cache == stored
    for field in ('programs', 'program_profiles', 'candidates', 'ranking_evidence', 'uniform_atom_table'):
        assert updated[field] == cold[field]
    assert updated['candidates'][0]['A'] == 'current-agent'


def source_field_pair(selection):
    files = {
        'tree': 'use std::cell::Cell; pub struct Node { pub link: Cell<u32> }',
        'reader': 'use crate::tree::Node; pub struct Reader; impl Reader { '
                  'pub fn run(&self,n:&Node) { n.link.get(); } }',
        'writer': 'use crate::tree::Node; pub struct Writer; impl Writer { '
                  'pub fn run(&self,n:&Node) { n.link.set(1); n.link.set(2); } }',
        'config': '''use crate::{tree::Node, reader::Reader, writer::Writer};
#[derive(serde::Deserialize)] struct Options { measure: Reader, edit: Writer }
impl Options { fn drive(&self,n:&Node) { self.measure.run(n); self.edit.run(n); } }
''',
    }
    sources = {name: {'path': '/app/src/' + name + '.rs', 'text': text,
                      'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for name, text in files.items()}
    raw = files['reader'].encode()
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    patch = ('diff --git a/src/reader.rs b/src/reader.rs\nindex 0000000..' + blob +
             '\n--- a/src/reader.rs\n+++ b/src/reader.rs\n@@ -0,0 +1 @@\n+' + files['reader'])
    issue = 'The `run` operation preserves relationships.'
    effects = source_footprints(sources, patch)
    a, b = material('reader-input', 'run(\'{"measure":true}\')\n'), material('writer-input', 'run(\'{"edit":true}\')\n')
    result = search_program_pairs([a], [b], budget=1, selection=selection,
                                  guidance=public_guidance(issue, patch),
                                  source_effects=effects,
                                  parameter_relations=source_parameter_model(issue, '', {}),
                                  sources={}, submitted_sha={})
    return result, effects


def test_source_field_adapter_emits_each_write_access_event():
    result, effects = source_field_pair('uniform_relations')
    rows = [row for row in result['uniform_atom_table'] if row[0] == 'state_read_write']
    assert len(rows) == 2
    assert len({tuple(row[3]) for row in rows}) == 2
    source_rows = [relation for evidence in result['ranking_evidence']
                   for relation in evidence['external_relations']
                   if relation['atom'][0] == 'state_read_write']
    assert len(source_rows) == 2
    for row in source_rows:
        receipt = row['receipt']
        assert 'write_event' not in receipt
        assert effects['events'][receipt['write_event_id']]['access'] == receipt['write_access']


def test_validation_ranks_contexts_without_expanding_writes_or_repeating_the_match():
    from cProfile import Profile

    from eviweave.program_ranking import pair_effect_guidance
    from eviweave.uniform_search import state_write_relations

    with Profile() as calls:
        result, _ = source_field_pair('validation_usage')
    counts = {entry.code: entry.callcount for entry in calls.getstats()}
    assert counts[pair_effect_guidance.__code__] == 1
    assert state_write_relations.__code__ not in counts
    (choice,) = result['candidates']
    assert (choice['A'], choice['B']) == ('reader-input', 'writer-input')
    (relation,) = choice['source_relations']
    assert relation['atom'][0] == 'state_consumer_plan'
    receipt = relation['receipt']
    assert receipt['material']['shared_typed_fields'] == ['app.tree.Node.link']
    assert receipt['host_operation_ranges'] and receipt['donor_operation_ranges']


def test_state_plan_keeps_nominal_consumer_and_context_without_counting_write_sites():
    from eviweave.uniform_search import prepare_port_sources, state_plan_relations
    programs = [material('a', 'r=process(\'{"measure":true}\', \'<root><item/></root>\')\nassert r == 1\n'),
                material('b', 'r=process(\'{"edit":true}\', \'<root><group><item/></group></root>\')\nassert r == 2\n'),
                material('c', 'r=process(\'{"edit":true}\', \'<root><item/></root>\')\nassert r == 2\n')]
    programs = [{**program, 'agent_eligible': True} for program in programs]
    analyses, rows, _ = analyze_programs(programs)
    prepared = prepare_port_sources(programs, analyses, public_guidance('Support `process`.', ''),
                                    relation_rows=rows)
    input_row = {'api': 'process', 'profile': 0, 'literal_ranges': [], 'predicates': []}
    match = {'target_configuration': 'measure', 'donor_configuration': 'edit',
             'source_consumer': 'sample.Editor', 'shared_typed_fields': ['Node.link'],
             'A_inputs': [input_row], 'B_inputs': [input_row]}
    whole, = state_plan_relations(prepared[0], prepared[1], match, donor_context=False)
    repeated, = state_plan_relations(prepared[0], prepared[1],
        {**match, 'shared_typed_fields': ['Node.link', 'Node.other']}, donor_context=False)
    different, = state_plan_relations(prepared[0], prepared[1],
        {**match, 'source_consumer': 'sample.OtherEditor'}, donor_context=False)
    assert whole['atom'] == repeated['atom'] != different['atom']
    left, = state_plan_relations(prepared[0], prepared[1], match, donor_context=True)
    right, = state_plan_relations(prepared[0], prepared[2], match, donor_context=True)
    assert left['atom'] != right['atom']
    assert left['receipt']['host_operation_ranges'] == rows[0]['process'][0]['operation_ranges']
    assert left['receipt']['donor_operation_ranges'] == rows[1]['process'][0]['operation_ranges']

    # A checker input cannot become the native fixed host, including when
    # this public generator is called directly by the experiment driver.
    programs[0]['kind'] = 'validation_input'
    input_host = prepare_port_sources(programs, analyses, public_guidance('Support `process`.', ''),
                                      relation_rows=rows)
    assert list(state_plan_relations(input_host[0], input_host[1], match, donor_context=True)) == []
    # A real fixed validation can still borrow a static B code template.
    programs[0]['kind'] = 'direct_script'
    programs[1]['kind'] = 'validation_input'
    static_donor = prepare_port_sources(programs, analyses, public_guidance('Support `process`.', ''),
                                       relation_rows=rows)
    supplied, = state_plan_relations(static_donor[0], static_donor[1], match, donor_context=True)
    assert supplied['atom'] == left['atom']
