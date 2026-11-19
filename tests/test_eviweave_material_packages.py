"""Attributed packages preserve complete groups and expose variant costs."""
from eviweave.behavior_projection import ProjectionIndex, operations_for_view
from eviweave.evidence import SourceGraph
from eviweave.material_packages import build_agent_packages, build_packages


def query(names=(), owners=()):
    return {'names': list(names), 'owners': list(owners), 'fields': [], 'paths': [], 'seed_sources': []}


def projection(code, name, source_id, identity):
    graph = SourceGraph({'id': source_id, 'path': source_id + '.py', 'raw': code.encode()})
    assert not graph.issues
    nodes = list(range(len(graph.nodes)))
    operation = next(op for op in operations_for_view(graph, nodes)
                     if op['kind'] == 'call' and op['name'] == name)
    return ProjectionIndex(graph).project(nodes, operation['id'], view_id=identity)


def hit(source, name, *, kind='call', basis=(), producers=(), owners=(), span=(0, 10000)):
    return {'source': source, 'kind': kind, 'name': name, 'basis': list(basis),
            'start': span[0], 'end': span[1],
            'receiver_producers': [{'producer': name} for name in producers],
            'producer_inputs': [], 'owner_candidates': list(owners)}


def test_agent_only_control_preserves_packages_and_representatives_without_query_expansion():
    projections = {name: projection('r=Client(mode="' + name + '")\nr.consume(1)\nassert r.closed\n',
                                    'consume', name, name) for name in ['one', 'two']}
    seeds = [{'carrier': name, 'view': name, 'projections': [name],
              'materials': ['view:' + name], 'query': query(['consume'], ['Client'])}
             for name in projections]
    expanded = build_packages(seeds, (), projections, expansions=[
        {'round': 1, 'from': 'Client', 'field': 'names', 'value': 'unneeded_consumer'}])
    control = build_agent_packages(seeds, projections)
    for key in ('packages', 'clusters', 'representatives', 'variant_domains', 'variant_packages'):
        assert control[key] == expanded[key]
    assert control['metrics']['single_packages'] == 2


def test_only_attributable_matches_are_paired_and_multifactor_bundle_remains_joint():
    a = projection('r=Client(mode="buffered")\nr.consume(1)\nassert r.closed == False\n', 'consume', 'a', 'a')
    b = projection('r=Client(mode="live")\nr.consume(2)\nassert r.closed == True\n', 'consume', 'b', 'b')
    other = projection('x=Other()\nx.unrelated()\n', 'unrelated', 'other', 'other')
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent-script'], 'query': query()}],
        [{'view': 'b', 'projections': ['b'], 'materials': ['second-agent-test', 'fixture'],
          'hit': hit('b', 'consume', basis=['nominal_operation'])},
         {'view': 'other', 'projections': ['other'], 'materials': ['irrelevant'],
          'hit': hit('other', 'unrelated', basis=['nominal_operation'])}],
        {'a': a, 'b': b, 'other': other})
    assert result['metrics']['pair_packages'] == 1
    assert result['metrics']['operation_comparisons'] == 1
    assert result['metrics']['unattributed_matches'] == 1
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    assert pair['materials'] == ['agent-script', 'fixture', 'second-agent-test']
    changes = pair['relations'][0]['difference']['changed']
    assert any(k.startswith('setup:') for k in changes)
    assert any(k.startswith('input:') for k in changes)
    assert any(k.startswith('observation:') for k in changes)


def test_receiver_producer_in_agent_input_construction_provides_cross_api_candidate():
    a = projection('r=build()\nr.consume()\n', 'consume', 'a', 'a')
    b = projection('r=build()\nr.read()\n', 'read', 'b', 'b')
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'], 'query': query()}],
        [{'view': 'b', 'projections': ['b'], 'materials': ['supplement'],
          'hit': hit('b', 'read', basis=['receiver_from_requested_producer'], producers=['build'])}],
        {'a': a, 'b': b})
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    relation = next(r for r in pair['relations'] if r['kind'] == 'producer_consumer_candidate')
    assert relation['seed_producers'] == ['build']
    assert relation['unknowns'] == ['cross_material_port_compatibility_not_established']
    assert result['metrics']['operation_comparisons'] == 0


def test_candidate_payloads_share_storage_without_merging_edges_or_materials(tmp_path):
    from eviweave.material_package_io import read_material_packages, write_material_packages

    projections = {
        identity: projection('r=Client()\nr.' + operation + '()\n', operation, identity, identity)
        for identity, operation in [('a1', 'consume'), ('a2', 'consume'), ('b1', 'read'), ('b2', 'read')]
    }
    seeds = [{'carrier': carrier, 'view': identity, 'projections': [identity],
              'materials': [identity + '-agent'], 'query': query()}
             for carrier, identity in [('one', 'a1'), ('two', 'a2')]]
    matches = [{'view': identity, 'projections': [identity], 'materials': [identity + '-test'],
                'hit': hit(identity, 'read', basis=['receiver_from_requested_producer'],
                           producers=['Client'], owners=['Client'])}
               for identity in ['b1', 'b2']]
    result = build_packages(seeds, matches, projections)
    pairs = [p for p in result['packages'] if p['kind'] == 'pair']
    assert len(pairs) == 4
    for package in pairs:
        left = 'a1' if package['seed'] == 'one' else 'a2'
        right, = {relation['right'] for relation in package['relations']}
        assert {relation['left'] for relation in package['relations']} == {left}
        assert package['materials'] == [left + '-agent', right + '-test']
    for kind, fields in [
        ('producer_consumer_candidate', ['basis', 'seed_producers', 'signature', 'unknowns']),
        ('interface_candidate', ['basis', 'signature', 'unknowns']),
    ]:
        relations = [r for p in pairs for r in p['relations'] if r['kind'] == kind]
        assert len(relations) == len({id(r) for r in relations}) == 4
        assert {(r['left'], r['right']) for r in relations} == {
            ('a1', 'b1'), ('a1', 'b2'), ('a2', 'b1'), ('a2', 'b2')}
        assert all(r[field] is relations[0][field] for r in relations for field in fields)
    path = tmp_path / 'packages.json.gz'
    write_material_packages(path, result)
    assert read_material_packages(path) == result


def test_declaration_material_is_not_forced_to_have_an_executed_operation():
    a = projection('r=Client()\nr.consume()\n', 'consume', 'a', 'a')
    declaration = {'id': 'interface', 'mode': 'source_input', 'signature': 'sig',
                   'exact_signature': 'sig'}
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'], 'query': query()}],
        [{'view': 'interface', 'projections': ['interface'], 'materials': ['interface-source'],
          'hit': {'source': 'interface', 'kind': 'declaration', 'name': 'read',
                  'start': 0, 'end': 1,
                  'owner': 'Client', 'input_interfaces': [], 'result_interfaces': [],
                  'basis': ['interface_declaration']}}],
        {'a': a, 'interface': declaration})
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    assert pair['relations'][0]['kind'] == 'interface_material'
    assert 'interface-source' in pair['materials']


def test_variant_portfolio_explicitly_contains_more_than_two_materials():
    projections = {
        'a': projection('r=Client()\nr.consume(1)\n', 'consume', 'a', 'a'),
        'b': projection('r=Client()\nr.consume(2)\n', 'consume', 'b', 'b'),
        'c': projection('r=Client()\nr.consume(1)\nassert r.closed\n', 'consume', 'c', 'c'),
    }
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'], 'query': query()}],
        [{'view': key, 'projections': [key], 'materials': [key],
          'hit': hit(key, 'consume', basis=['nominal_operation'])} for key in ['b', 'c']], projections)
    assert result['metrics']['pair_packages'] == 2
    full = result['variant_packages']['full'][0]
    assert full['materials'] == ['agent', 'b', 'c']
    assert full['kind'] == 'behavior_variants_full'
    assert len(full['member_packages']) == 2
    representatives = result['variant_packages']['representative'][0]
    assert set(representatives['materials']) <= set(full['materials'])
    assert result['variant_domains'][0]['packages'] == full['member_packages']
    for cluster in result['clusters']:
        for package in cluster['packages']:
            original = next(p for p in result['packages'] if p['id'] == package['id'])
            assert package['materials'] == original['materials']


def test_single_and_zero_difference_history_are_retained():
    a = projection('r=Client()\nr.consume()\nassert r.closed\n', 'consume', 'a', 'a')
    b = projection('r=Client()\nr.consume()\nassert r.closed\n', 'consume', 'b', 'b')
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'], 'query': query()}],
        [{'view': 'b', 'projections': ['b'], 'materials': ['historical'],
          'hit': hit('b', 'consume', basis=['nominal_operation'])}], {'a': a, 'b': b})
    assert result['metrics']['single_packages'] == 1
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    assert pair['relations'][0]['kind'] == 'historical_reuse'


def test_computed_callee_preserves_unnamed_operation_and_material_pair(tmp_path):
    from eviweave.material_package_io import read_material_packages, write_material_packages

    a = projection('factory()(1)\n', None, 'a', 'a')
    b = projection('factory()(2)\n', None, 'b', 'b')
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'],
          'query': query(names=['factory'])}],
        [{'view': 'b', 'projections': ['b'], 'materials': ['supplement'],
          'hit': hit('b', 'factory')}], {'a': a, 'b': b})
    assert a['operation']['name'] is None
    assert result['metrics']['pair_packages'] == 1
    assert result['metrics']['operation_comparisons'] == 1
    assert result['seed_interface_domains'][0]['names'] == ['factory', None]
    pair = next(row for row in result['packages'] if row['kind'] == 'pair')
    assert pair['materials'] == ['agent', 'supplement']
    assert pair['relations'][0]['difference']['operation'] == ['call', None]
    path = tmp_path / 'computed-packages.json.gz'
    write_material_packages(path, result)
    assert read_material_packages(path) == result


def test_unresolved_input_without_consumer_is_not_made_into_a_fake_api():
    source_input = {'id': 'input', 'mode': 'source_input', 'signature': 'raw', 'exact_signature': 'raw'}
    b = projection('r=Client()\nr.consume()\n', 'consume', 'b', 'b')
    result = build_packages(
        [{'carrier': 'agent', 'view': 'input', 'projections': ['input'], 'materials': ['test-input'], 'query': query()}],
        [{'view': 'b', 'projections': ['b'], 'materials': ['unproven-harness'],
          'hit': hit('b', 'consume', basis=['nominal_operation'])}], {'input': source_input, 'b': b})
    assert result['metrics']['single_packages'] == 1
    assert result['metrics']['pair_packages'] == 0
    assert result['metrics']['unattributed_matches'] == 1


def test_interface_lineage_returns_declarations_to_the_right_seed_focus():
    projections = {
        'read': projection('entries=ReadDir()\n', 'ReadDir', 'read', 'read'),
        'early': projection('entry=DirEntry()\nconsume(entry)\n', 'consume', 'early', 'early'),
        'unrelated': projection('other=Other()\nother.run()\n', 'run', 'unrelated', 'unrelated'),
        'info': {'id': 'info', 'mode': 'source_input', 'signature': 'info', 'exact_signature': 'info'},
        'size': {'id': 'size', 'mode': 'source_input', 'signature': 'size', 'exact_signature': 'size'},
    }
    seeds = [{'carrier': identity, 'view': identity, 'projections': [identity], 'materials': [identity+'-test'],
              'query': query()}
             for identity in ['read', 'early', 'unrelated']]
    matches = [
        {'view': 'info', 'projections': ['info'], 'materials': ['interface-info'],
         'hit': {'source': 'info', 'kind': 'declaration', 'name': 'Info', 'owner': 'DirEntry',
                 'start': 0, 'end': 1,
                 'input_interfaces': [], 'result_interfaces': ['FileInfo'], 'basis': ['interface_declaration']}},
        {'view': 'size', 'projections': ['size'], 'materials': ['interface-size'],
         'hit': {'source': 'size', 'kind': 'declaration', 'name': 'Size', 'owner': 'FileInfo',
                 'start': 0, 'end': 1,
                 'input_interfaces': [], 'result_interfaces': [], 'basis': ['interface_declaration']}},
    ]
    # Another seed can make an edge visible before the ReadDir seed reaches it.
    expansions = [
        {'round': 1, 'field': 'owners', 'from': 'ReadDir', 'value': 'DirEntry'},
        {'round': 1, 'field': 'owners', 'from': 'DirEntry', 'value': 'FileInfo'},
        {'round': 1, 'field': 'names', 'from': 'DirEntry', 'value': 'Info'},
        {'round': 2, 'field': 'names', 'from': 'FileInfo', 'value': 'Size'},
    ]
    result = build_packages(seeds, matches, projections, expansions=expansions)
    read_pairs = [p for p in result['packages'] if p['kind'] == 'pair' and p['seed'] == 'read']
    assert len(read_pairs) == 2
    assert all(p['relations'][0]['left'] == 'read' for p in read_pairs)
    assert not any(p['kind'] == 'pair' and p['seed'] == 'unrelated' for p in result['packages'])
    portfolio = next(p for p in result['variant_packages']['full'] if p['seed'] == 'read')
    assert portfolio['materials'] == ['interface-info', 'interface-size', 'read-test']
    assert portfolio['focuses'] == ['read']


def test_input_program_query_hint_can_supply_builtin_without_faking_an_operation():
    from eviweave.directed_index import queries_from_sources
    code = 'program="errtype(e)"\nCompile(program)\n'
    a = projection(code, 'Compile', 'a', 'a')
    sources = [{'id': 'a', 'path': 'a.py', 'raw': code.encode(), 'kind': 'collected_version',
                'context': None, 'origin': {'source': 'a'}}]
    seed_query = queries_from_sources(sources, [{'source': 'a', 'start': 0, 'end': len(code)}])
    assert 'errtype' in seed_query['names']
    declaration = {'id': 'builtin', 'mode': 'source_input', 'signature': 'builtin', 'exact_signature': 'builtin'}
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'], 'query': seed_query}],
        [{'view': 'builtin', 'projections': ['builtin'], 'materials': ['builtin-registration'],
          'hit': {'source': 'builtin', 'kind': 'declaration', 'name': 'ErrType', 'owner': None,
                  'start': 0, 'end': 1,
                  'input_interfaces': [], 'result_interfaces': [], 'basis': ['interface_declaration']}}],
        {'a': a, 'builtin': declaration},
        expansions=[{'round': 1, 'field': 'names', 'from': 'errtype', 'value': 'ErrType'}])
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    relation = pair['relations'][0]
    assert relation['left'] == 'a'
    domain = next(d for d in result['seed_interface_domains']
                  if (d['seed'], d['projection']) == (pair['seed'], relation['left']))
    assert 'errtype' in domain['input_or_source_hints']
    assert 'input_or_source_hints' not in relation and 'expansion_ids' not in relation
    assert relation['kind'] == 'interface_material'
    assert a['operation']['name'] == 'Compile'


def test_input_string_match_enters_a_material_package():
    a = projection('Compile("errtype(e)")\n', 'Compile', 'a', 'a')
    b = {'id': 'b', 'mode': 'source_input', 'signature': 'raw', 'exact_signature': 'raw'}
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'],
          'query': query(names=['errtype'])}],
        [{'view': 'b', 'projections': ['b'], 'materials': ['supplementary-input'],
          'hit': hit('b', 'errtype', kind='input_string', basis=['input_operation_candidate'])}],
        {'a': a, 'b': b})
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    assert pair['materials'] == ['agent', 'supplementary-input']
    assert pair['relations'][0]['kind'] == 'input_material'
    assert pair['relations'][0]['right'] is None


def test_hit_producer_evidence_is_not_broadcast_to_other_roots_in_a_view():
    a = projection('r=build()\nr.consume()\n', 'consume', 'a', 'a')
    code = 'r=build()\nr.read()\nunrelated()\n'
    b = projection(code, 'read', 'b', 'b')
    c = projection(code, 'unrelated', 'b', 'c')
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a'], 'materials': ['agent'], 'query': query()}],
        [{'view': 'b', 'projections': ['b', 'c'], 'materials': ['supplement'],
          'hit': hit('b', 'read', basis=['receiver_from_requested_producer'], producers=['build'],
                     span=b['operation']['range'])}], {'a': a, 'b': b, 'c': c})
    pair = next(p for p in result['packages'] if p['kind'] == 'pair')
    assert {r['right'] for r in pair['relations']} == {'b'}


def test_repeated_index_hits_preserve_packages_and_concrete_projection_members():
    from copy import deepcopy

    a = projection('r=Client(mode="buffered")\nr.consume(1)\nassert r.closed == False\n',
                   'consume', 'a', 'a')
    b = projection('r=Client(mode="live")\nr.consume(2)\nassert r.closed == True\n',
                   'consume', 'b', 'b')
    other_a, other_b = deepcopy(a), deepcopy(b)
    other_a['id'], other_b['id'] = 'a2', 'b2'
    projections = {'a': a, 'a2': other_a, 'b': b, 'b2': other_b}
    seeds = [{'carrier': 'agent', 'view': 'agent', 'projections': ['a', 'a2'],
              'materials': ['agent-script'], 'query': query()}]
    match = {'view': 'supplement', 'projections': ['b', 'b2'],
             'materials': ['second-agent-test', 'fixture'], 'hit': hit('b', 'consume')}
    once = build_packages(seeds, [match], projections)
    repeated = build_packages(seeds, (match for _ in range(50)), projections)
    for key in ('packages', 'clusters', 'representatives', 'variant_domains', 'variant_packages'):
        assert repeated[key] == once[key]
    pair = next(p for p in repeated['packages'] if p['kind'] == 'pair')
    assert {(r['left'], r['right']) for r in pair['relations']} == {
        ('a', 'b'), ('a', 'b2'), ('a2', 'b'), ('a2', 'b2')}
    for relation in pair['relations']:
        assert relation['difference']['left'] == relation['left']
        assert relation['difference']['right'] == relation['right']
    assert repeated['metrics']['distinct_operation_differences'] == 1
    assert repeated['metrics']['matches'] == 50


def test_shared_portfolios_expand_to_the_original_focus_order_and_payloads():
    from collections import defaultdict
    from eviweave.material_packages import _cover, _package, _relation_key

    projections = {
        'a': projection('r=Client()\nr.consume(1)\n', 'consume', 'agent', 'a'),
        'a2': projection('r=Client()\nr.consume(2)\n', 'consume', 'agent', 'a2'),
        'a3': projection('r=Client()\nr.read()\n', 'read', 'agent', 'a3'),
        'b': projection('r=Client()\nr.consume(3)\n', 'consume', 'b', 'b'),
        'c': projection('r=Client()\nr.read()\n', 'read', 'c', 'c'),
        'input': {'id': 'input', 'mode': 'source_input', 'signature': 'input', 'exact_signature': 'input'},
    }
    seed = {'carrier': 'agent', 'view': 'agent', 'projections': ['a', 'a2', 'a3'],
            'materials': ['agent-test'], 'query': query(names=['flag'])}
    matches = [{'view': key, 'projections': [key], 'materials': [key + '-test'], 'hit': hit(key, operation)}
               for key, operation in [('b', 'consume'), ('c', 'read')]]
    matches.append({'view': 'input', 'projections': ['input'], 'materials': ['program-input'],
                    'hit': hit('input', 'flag', kind='input_string')})
    result = build_packages([seed], matches, projections)
    assert result['metrics']['variant_domains'] == 3
    assert result['metrics']['distinct_variant_alternative_groups'] == 2
    assert len(result['variant_packages']['full']) == 2
    assert {tuple(p['focuses']) for p in result['variant_packages']['full']} == {('a', 'a2'), ('a3',)}
    assert len({p['id'] for p in result['variant_packages']['full']}) == 2
    by_focus = {domain['focus']: domain for domain in result['variant_domains']}
    assert by_focus['a']['packages'] is by_focus['a2']['packages']
    assert by_focus['a']['representative_packages'] is by_focus['a2']['representative_packages']

    # The old representation rebuilt each focus separately. Compare its whole
    # payload, including relation order, rather than only package counts.
    alternatives = defaultdict(list)
    for package in result['packages']:
        if package['kind'] == 'pair':
            for focus in {r['left'] for r in package['relations'] if r['left'] is not None}:
                alternatives[focus].append(package)
    expected = {'full': [], 'representative': []}
    for focus, members in sorted(alternatives.items(), key=lambda item: str(('agent', 'agent', item[0]))):
        for mode, kind, chosen in [('full', 'behavior_variants_full', members),
                                   ('representative', 'behavior_variants_representative', _cover(members))]:
            relations = {_relation_key(r): r for member in chosen for r in member['relations']}
            old = _package(kind, seed, [{'materials': p['materials']} for p in chosen],
                           {p for member in chosen for p in member['projections']},
                           projections, list(relations.values()), projection_facts={}, fact_tokens={})
            old.update(focus=focus, member_packages=sorted(p['id'] for p in chosen))
            expected[mode].append(old)
    for mode in expected:
        by_focus = {focus: package for package in result['variant_packages'][mode] for focus in package['focuses']}
        expanded = [{**{key: value for key, value in by_focus[domain['focus']].items() if key != 'focuses'},
                     'focus': domain['focus']} for domain in result['variant_domains']]
        assert expanded == expected[mode]


def test_source_only_relations_share_payloads_but_keep_each_material_and_basis():
    a = projection('r=Client()\nr.consume()\n', 'consume', 'a', 'a')
    projections = {'a': a, **{name: {'id': name, 'mode': 'source_input',
                                   'signature': name, 'exact_signature': name}
                             for name in ['b', 'c', 'd', 'i', 'j']}}
    matches = [{'view': name, 'projections': [name], 'materials': [name],
                'hit': hit(name, 'flag', kind='input_string', basis=[basis])}
               for name, basis in [('b', 'input_field_candidate'), ('c', 'input_field_candidate'),
                                   ('d', 'input_operation_candidate')]]
    matches.extend({'view': name, 'projections': [name], 'materials': [name],
                    'hit': {'source': name, 'kind': 'declaration', 'name': 'read', 'owner': 'Client',
                            'start': 0, 'end': 1, 'input_interfaces': [], 'result_interfaces': [],
                            'basis': ['interface_declaration']}} for name in ['i', 'j'])
    result = build_packages([{'carrier': 'agent', 'view': 'a', 'projections': ['a'],
                              'materials': ['agent'], 'query': query(names=['flag'])}], matches, projections)
    pairs = {next(m for m in p['materials'] if m != 'agent'): p
             for p in result['packages'] if p['kind'] == 'pair'}
    assert set(pairs) == {'b', 'c', 'd', 'i', 'j'}
    assert pairs['b']['relations'][0] is pairs['c']['relations'][0]
    assert pairs['d']['relations'][0]['basis'] != pairs['b']['relations'][0]['basis']
    assert pairs['i']['relations'][0] is pairs['j']['relations'][0]
    assert 'expansion_ids' not in pairs['i']['relations'][0]
    assert result['metrics']['distinct_source_only_relations'] == 3
    domain = result['seed_interface_domains'][0]
    assert domain['seed'] == 'agent' and domain['projection'] == 'a'
    assert domain['expansion_ids'] == []
    facts_by_value = {}
    for package in [*result['packages'], *result['variant_packages']['full'],
                    *result['variant_packages']['representative']]:
        for fact in package['facts']:
            assert facts_by_value.setdefault(fact, fact) is fact


def test_expansion_lineage_ids_share_storage_and_keep_domain_membership():
    a = projection('r=Client()\nr.consume()\n', 'consume', 'a', 'a')
    b = projection('r=Client()\nr.consume()\n', 'consume', 'b', 'b')
    expansions = [{'round': 1, 'from': 'consume', 'field': 'names', 'value': 'name' + str(n)}
                  for n in range(300)]
    result = build_packages(
        [{'carrier': 'agent', 'view': 'a', 'projections': ['a', 'b'],
          'materials': ['agent'], 'query': query()}], [], {'a': a, 'b': b}, expansions=expansions)
    first, second = result['seed_interface_domains']
    assert first['expansion_ids'] == second['expansion_ids'] == list(range(300))
    assert all(a is b for a, b in zip(first['expansion_ids'], second['expansion_ids']))
