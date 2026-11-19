from copy import deepcopy
import hashlib

from eviweave.context_graft_domain import admit_context_graft_pairs
from eviweave.input_contexts import extract_input_contexts
from eviweave.input_context_selection import context_frame_offers, project_context_inputs
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials


def prepare(materials):
    programs, profiles, sidecars = [], [], {}
    for index, (path, text) in enumerate(materials):
        identity = hashlib.sha256(text.encode()).hexdigest()
        p = {'id': identity, 'text': text, 'path': path, 'source': identity,
             'ranges': [[0, len(text.encode())]], 'name': 'probe', 'parts': []}
        profile = program_profile(p, collect_material_facts=True)
        sidecars[index] = extract_input_contexts(p, profile['occurrences'], {
            identity: {'text': text, 'sha256': identity}})
        programs.append(p)
        profiles.append(profile)
    projection = project_material_ports(programs, profiles,
                                        public_guidance('Support `tracks`.', ''))
    projection, hosts, _ = project_context_inputs(projection, sidecars)
    return programs, projection, sidecars, hosts


def host():
    return ('/app/example.tsx', "import {Unit} from './src/index.js';"
            "import {render} from './src/index.js';"
            "const r=render(<Unit tracks='1fr 1fr' quota={3}/>,{screen:11}); observe(r);")


def donor(body="<section><Unit/><aside>é</aside></section>", *, module='../src/index.js'):
    return ('/app/test/example.tsx', f"import {{Unit,Mark}} from '{module}';"
            "import {render} from './helpers/render.js';"
            f"const r=render({body}); observe(r);")


def test_different_renderer_pair_uses_real_nominal_hole_and_preserves_old_prefix():
    programs, projection, sidecars, hosts = prepare([
        host(), donor(), donor("<article><Unit/></article>"),
    ])
    old = [{'a': 0, 'b': 2, 'common': [], 'bytes': 17}]
    before = deepcopy((programs, projection, sidecars, hosts, old))
    pairs, frames, census = admit_context_graft_pairs(
        sidecars, hosts, old, programs, agent_indices=[0])
    assert pairs[:1] == old
    assert pairs[1] == {'a': 0, 'b': 1, 'common': [],
                        'bytes': sum(len(p['text'].encode()) for p in programs[:2])}
    assert (programs, projection, sidecars, hosts, old) == before
    assert frames[0] == context_frame_offers(sidecars, hosts, old)[0][0]
    frame, = frames[1]
    receipt = frame['receipt']
    proposal = receipt['proposal']
    assert proposal['host_operation']['api'] != proposal['donor_operation']['api']
    assert proposal['pair'] == {'pair_index': 1}
    assert proposal['host_program'] == programs[0]['id']
    assert proposal['donor_program'] == programs[1]['id']
    assert receipt['host'] == hosts[0, proposal['host_input']]['receipt']
    host_row = hosts[0, proposal['host_input']]
    assert frame['api'] == host_row['api']
    assert frame['targets'] == host_row['targets']
    assert dict(frame['ports'])['arg1'] == dict(host_row['ports'])['arg1']
    assert dict(frame['ports'])['result'] == dict(host_row['ports'])['result']
    assert census['new_pairs'] == 1
    assert census['admitted_pairs'][0]['frame_receipts'] == [receipt]


def test_constructor_namespace_unknown_and_text_only_holes_do_not_join():
    programs, _, sidecars, hosts = prepare([
        host(), donor(module='../different/index.js'),
        donor('<section><Mark/></section>'),
        ('/app/test/shadow.tsx', "import {Unit} from '../src/index.js';"
         "function f(Unit){other(<section><Unit/></section>);}"),
    ])
    assert sidecars[3]['contexts'] == []
    pairs, frames, census = admit_context_graft_pairs(
        sidecars, hosts, [], programs, agent_indices=[0])
    assert pairs == [] and frames == {} and census['new_pairs'] == 0


def test_namespace_alias_keeps_nominal_identity_but_unclosed_host_is_not_admitted():
    programs, _, sidecars, hosts = prepare([
        host(),
        ('/app/test/alias.tsx', "import * as UI from '../src/index.js';"
         "other(<section><UI.Unit/></section>);"),
        ('/app/dynamic.tsx', "import {Unit} from './src/index.js';"
         "const r=consume(<Unit tracks={dynamic()}/>); observe(r);"),
    ])
    assert (2, 0) not in hosts
    pairs, frames, _ = admit_context_graft_pairs(
        sidecars, hosts, [], programs, agent_indices=[0, 2])
    assert [(p['a'], p['b']) for p in pairs] == [(0, 1)]
    assert len(frames[0]) == 1


def test_host_must_have_a_public_target_and_explicit_agent_eligibility():
    programs, _, sidecars, hosts = prepare([
        host(), donor(),
        ('/app/other.tsx', "import {Unit} from './src/index.js'; other(<Unit/>);"),
    ])
    assert hosts[2, 0]['targets'] == ()
    assert admit_context_graft_pairs(sidecars, hosts, [], programs,
                                     agent_indices=[1, 2])[0] == []
    assert admit_context_graft_pairs(sidecars, hosts, [], programs,
                                     agent_indices=[0])[0][0]['a'] == 0


def test_duplicate_holes_keep_source_proposals_without_duplicate_pairs_or_cells():
    programs, projection, sidecars, hosts = prepare([
        host(), donor("<section><Unit tracks='1fr 1fr' quota={3}/>"
                      "<Unit tracks='1fr 1fr' quota={3}/></section>"),
    ])
    pairs, frames, census = admit_context_graft_pairs(
        sidecars, hosts, [], programs, agent_indices=[0])
    assert len(pairs) == 1 and len(frames[0]) == 2
    proposals = [f['receipt']['proposal'] for f in frames[0]]
    assert {p['donor_context'] for p in proposals} == {0, 1}
    assert len({p['after_key'] for p in proposals}) == 1
    assert len(census['admitted_pairs'][0]['frame_receipts']) == 2
    one = rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit='context_pair', pair_frames={0: frames[0][:1]}, budget=1)
    both = rank_uniform_materials(programs, [0], pairs, projection,
        relation_unit='context_pair', pair_frames=frames, budget=1)
    assert one['choices'] == both['choices']
    assert one['summary']['relation_cells'] == both['summary']['relation_cells']


def test_existing_directed_pair_is_not_added_again_and_self_pair_is_excluded():
    programs, _, sidecars, hosts = prepare([
        ('/app/example.tsx', "import {Unit} from './src/index.js';"
         "const r=consume(<Unit tracks='1fr'><Unit/></Unit>); observe(r);"),
        donor('<section><Unit/></section>'),
    ])
    old = [{'a': 0, 'b': 1, 'common': [], 'bytes': 41}]
    pairs, frames, census = admit_context_graft_pairs(
        sidecars, hosts, old, programs, agent_indices=[0])
    assert pairs == old
    assert census['new_pairs'] == 0
    assert list(frames) == [0]
