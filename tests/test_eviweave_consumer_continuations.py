import hashlib
from collections import Counter

from eviweave import consumer_continuations
from eviweave.consumer_continuations import _owned_recipe, project_consumer_continuations
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources


def materials(texts, issue, *, path='probe.py', common):
    programs = [{'id': hashlib.sha256(text.encode()).hexdigest(), 'text': text,
                 'path': path, 'name': 'probe', 'parts': []} for text in texts]
    analyses = [program_profile(program, collect_material_facts=True) for program in programs]
    guidance = public_guidance(issue, '')
    prepared = prepare_port_sources(programs, analyses, guidance)
    projection = project_material_ports(programs, analyses, guidance, prepared=prepared)
    pairs = [{'a': 0, 'b': 1, 'common': common,
              'bytes': sum(len(program['text'].encode()) for program in programs)}]
    result = project_consumer_continuations(programs, analyses, projection, pairs)
    return programs, analyses, projection, pairs, result


def plans(result):
    return [plan for rows in result['pair_relations'].values() for row in rows
            for plan in row['receipt']['plans']]


def test_nested_consumer_and_unary_elision_keep_host_observation_and_recipe_support():
    programs, _, projection, pairs, result = materials([
        "const { handler } = makeHandler(target());\n"
        "const response = handler();\nconsole.log(JSON.stringify(response.text()));",
        "check(JSON.parse(JSON.stringify(none())));",
    ], 'Support `target`.', path='probe.ts', common=['stringify'])
    assert result['summary']['relation_cells'] == 2
    by_mode = {plan['mode']: plan for plan in plans(result)}
    assert set(by_mode) == {'result_continuation', 'unary_wrapper_elision'}
    elision = by_mode['unary_wrapper_elision']
    assert programs[0]['text'][slice(*elision['supplier']['range'])] == 'response.text()'
    assert elision['consumer']['call'][0] == 'parse'
    assert elision['observer']['call'][0] == 'log'
    assert elision['target_support']['basis'] == 'recursive_recipe'
    assert all(edge['basis'] == 'recursive_recipe' for edge in elision['target_support']['path'])
    assert elision['consumer_result_uses'][0]['call'][0] == 'check'
    assert all('none' not in repr(row['atom']) and 'check' not in repr(row['atom'])
               for row in result['pair_relations'][0])
    selected = rank_uniform_materials(programs, [0], pairs, projection,
                                     pair_relations=result['pair_relations'], budget=1)
    assert selected['choices'][0]['b'] == 1


def test_erased_donor_inputs_and_occurrence_copies_do_not_make_new_cells():
    _, _, _, _, first = materials([
        'show(wrap(target()))', 'observe(consume(wrap(one())))'
    ], 'Support `target`.', common=['wrap'])
    _, _, _, _, repeated = materials([
        'show(wrap(target()))',
        'observe(consume(wrap(one())))\nobserve(consume(wrap(two())))'
    ], 'Support `target`.', common=['wrap'])
    assert {row['atom'] for row in first['pair_relations'][0]} == {
        row['atom'] for row in repeated['pair_relations'][0]}
    assert repeated['summary']['source_plans'] == 2 * first['summary']['source_plans']


def test_recursive_argument_sources_are_not_direct_consumer_edges():
    _, _, _, _, result = materials([
        'show(wrap(target()))',
        'x = wrap(one())\nobserve(consume(x))'
    ], 'Support `target`.', common=['wrap'])
    assert not result['pair_relations']
    assert any(row['reason'] == 'donor_consumer_not_direct_nested' for row in result['unresolved'])


def test_unrelated_root_in_same_program_cannot_supply_target_support():
    _, _, _, _, result = materials([
        'target()\nshow(wrap(other()))', 'observe(consume(wrap(one())))'
    ], 'Support `target`.', common=['wrap'])
    assert not result['pair_relations']
    assert any(row['reason'].startswith('target_support_unresolved:') for row in result['unresolved'])


def test_elision_does_not_retain_the_target_call_it_deletes():
    _, _, _, _, result = materials([
        'outside(show(target(1)))', 'observe(consume(target(2)))'
    ], 'Support `target`.', common=['target'])
    assert {plan['mode'] for plan in plans(result)} == {'result_continuation'}


def test_multi_argument_wrapper_only_offers_result_continuation():
    _, _, _, _, result = materials([
        'show(wrap(target(), 1))', 'observe(consume(wrap(one(), 2)))'
    ], 'Support `target`.', common=['wrap'])
    assert {plan['mode'] for plan in plans(result)} == {'result_continuation'}


def test_terminal_donor_call_does_not_invent_a_return_value_for_host_observer():
    _, _, _, _, result = materials([
        'show(wrap(target()))', 'consume(wrap(one()))'
    ], 'Support `target`.', common=['wrap'])
    assert not result['pair_relations']
    assert any(row['reason'] == 'consumer_result_use_not_direct_nested' for row in result['unresolved'])


def test_candidate_domain_is_not_extended_to_unlisted_operation_matches():
    _, _, _, _, result = materials([
        'show(wrap(target()))', 'observe(consume(wrap(one())))'
    ], 'Support `target`.', common=[])
    assert not result['pair_relations']


def test_go_tuple_alias_observation_stays_unresolved():
    _, _, _, _, result = materials([
        'package p\nfunc f(){ x, err := target(); show(x,err) }',
        'package p\nfunc f(){ x, _ := target(); observe(consume(x)) }',
    ], 'Support `target`.', path='probe.go', common=['target'])
    assert not result['pair_relations']
    assert any(row['reason'] == 'host_observer_not_direct_nested' for row in result['unresolved'])


def test_spliced_recipe_definition_ids_keep_distinct_source_namespaces():
    programs, _, _, _, result = materials([
        'x = target()\nshow(wrap(x))',
        'x = one()\nobserve(consume(wrap(two()), x))',
    ], 'Support `target`.', common=['wrap'])
    definitions = []
    pending = [row['atom'] for row in result['pair_relations'][0]]
    while pending:
        value = pending.pop()
        if not isinstance(value, tuple):
            continue
        if value and value[0] == 'definition':
            definitions.append(value[1])
        pending.extend(value)
    assert {identity[0][0] for identity in definitions} == {program['id'] for program in programs}
    assert {identity[1] for identity in definitions} == {0}


def test_public_option_target_is_owned_by_one_occurrence_of_grouped_profile():
    programs, _, projection, _, result = materials([
        "show(wrap(launch('--watch')))\nshow(wrap(launch('plain')))",
        'observe(consume(wrap(one())))',
    ], 'Support --watch.', common=['wrap'])
    launch, = projection['programs'][0]['launch']
    assert len(launch['receipt']['operation_ranges']) == 2
    assert ('public_option', '--watch') in launch['targets']
    assert result['pair_relations']
    assert all('--watch' in programs[0]['text'][plan['host_cut'][1]:plan['host_cut'][2]]
               for plan in plans(result))


def test_public_field_target_can_use_its_own_definition_source_outside_call_range():
    _, _, _, _, result = materials([
        "node = {'tracks': 'clamp(1,2)'}\nshow(wrap(render(node)))",
        'observe(consume(wrap(one())))',
    ], 'Support `tracks`.', common=['wrap'])
    assert result['pair_relations']
    assert {row['target'] for row in result['pair_relations'][0]} == {('public_field', 'tracks')}


def test_generic_ast_definition_node_is_not_a_numbered_recipe_binding():
    generic = ('definition', (('name', ('identifier', 'field')),))
    assert _owned_recipe(generic, ('source', 'call'), ('source', 'scope')) == generic
    binding = ('definition', 0, ('$number',))
    assert _owned_recipe(binding, ('source', 'call'), ('source', 'scope'))[1] == (('source', 'call'), 0)


def test_same_profile_occurrences_keep_their_definition_namespaces_separate():
    programs, analyses, _, _, result = materials([
        'x=target()\nshow(wrap(x))\nx=target()\nshow(wrap(x))',
        'observe(consume(wrap(one())))',
    ], 'Support `target`.', common=['wrap'])
    host_spans = {tuple(occurrence['range']) for occurrence in analyses[0]['occurrences']
                  if occurrence['api'] == 'wrap'}
    owners = set()
    pending = [row['atom'] for row in result['pair_relations'][0]]
    while pending:
        value = pending.pop()
        if not isinstance(value, tuple):
            continue
        if value and value[0] == 'definition' and value[1][0][0] == programs[0]['id']:
            owners.add(value[1][0][-1])
        pending.extend(value)
    assert host_spans <= owners


def test_programs_without_candidate_cuts_do_not_project_recipes(monkeypatch):
    def unexpected_projection(value):
        raise AssertionError('No candidate cut needs a recipe')

    monkeypatch.setattr(consumer_continuations, 'project_role', unexpected_projection)
    _, _, _, _, result = materials([
        'x = wrap(target())\nshow(x)', 'observe(consume(wrap(one())))',
    ], 'Support `target`.', common=['wrap'])
    assert not result['pair_relations']
    assert result['unresolved'][0]['reason'] == 'host_observer_not_direct_nested'


def test_only_constructed_graft_occurrences_are_owned_once_across_pairs(monkeypatch):
    programs, analyses, projection, pairs, expected = materials([
        'show(wrap(target()))\nunused(unrelated())',
        'observe(consume(wrap(one())))\nterminal(wrap(two()))',
    ], 'Support `target`.', common=['wrap'])
    calls = Counter()

    def track(value, owner, scope):
        calls[owner] += 1
        # Count only the occurrence root, not its recursive children.
        monkeypatch.setattr(consumer_continuations, '_owned_recipe', _owned_recipe)
        try:
            return _owned_recipe(value, owner, scope)
        finally:
            monkeypatch.setattr(consumer_continuations, '_owned_recipe', track)

    monkeypatch.setattr(consumer_continuations, '_owned_recipe', track)
    result = project_consumer_continuations(programs, analyses, projection, pairs * 3)
    assert list(result['pair_relations'].values()) == [expected['pair_relations'][0]] * 3
    assert result['unresolved'] == expected['unresolved']
    assert {(owner[0], owner[1]) for owner in calls} == {
        (programs[0]['id'], 'wrap'), (programs[0]['id'], 'show'), (programs[1]['id'], 'consume')}
    assert set(calls.values()) == {1}
