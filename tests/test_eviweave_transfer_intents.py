from eviweave.transfer_intents import material_facts, transfer_intents


def facts(text, path='test.py', source='source', start=0, endpoints=()):
    return material_facts([{'source': source, 'start': start, 'text': text}], {source: path}, endpoints)


def test_exception_observer_keeps_constructor_mode_and_source_bytes():
    a = facts('r = Resource(stream=iter([b"bad"]))\nwith raises(Error):\n    list(r.parts())\n')
    b = facts('r = Resource(stream=iter([b"ok"]))\nlist(r.parts())\nassert r.closed\n', source='donor')
    rows = transfer_intents(a, b, {'parts', 'Resource'})
    observer = next(row for row in rows if row['template'] == 'observer_transfer')
    assert observer['constructor_mode'] == 'same'
    assert observer['observer'] == 'closed'
    assert observer['score'] >= 110
    assert {ref['source'] for ref in observer['source_proof']} == {'source', 'donor'}
    assert observer['cut'] == 'receiver'


def test_buffered_constructor_does_not_gain_live_observer_priority():
    a = facts('r = Resource(stream=iter([b"bad"]))\nwith raises(Error):\n    list(r.parts())\n')
    b = facts('r = Resource(content=b"ok")\nlist(r.parts())\nassert r.closed\n')
    observer = next(row for row in transfer_intents(a, b, {'parts', 'Resource'}) if row['template'] == 'observer_transfer')
    assert observer['constructor_mode'] == 'different'
    assert observer['score'] == 20


def test_previously_observed_bound_state_gets_a_phase_cut_not_new_observer_priority():
    a = facts('r = Resource(stream=iter([b"ok"]))\nlist(r.parts())\nassert r.closed\nwith raises(Error):\n    list(r.parts())\n')
    b = facts('r = Resource(stream=iter([b"ok"]))\nlist(r.parts())\nassert r.closed\n')
    observer = next(row for row in transfer_intents(a, b, {'parts'}) if row['template'] == 'observer_transfer')
    assert observer['observer_novelty'] == 'move_existing_observer_cut'
    assert observer['same_bound_receiver_occurrence'] == 2
    assert observer['score'] < 80
    assert observer['prior_observer_refs']


def test_different_argument_identity_does_not_count_as_a_repeated_call():
    a = facts('r = Resource(stream=iter([b"ok"]))\nr.parts(first)\nwith raises(Error):\n    r.parts(second)\n')
    b = facts('r = Resource(stream=iter([b"ok"]))\nr.parts(first)\nassert r.closed\n')
    observer = next(row for row in transfer_intents(a, b, {'parts'}) if row['template'] == 'observer_transfer')
    assert observer['same_bound_receiver_occurrence'] == 1
    assert observer['observer_novelty'] == 'new_bound_observer'
    assert observer['score'] >= 110


def test_best_only_keeps_the_same_maximum_intent_per_mode():
    a = facts('r = Resource(stream=iter([b"bad"]))\nwith raises(Error):\n    r.parts()\n')
    b = facts('r = Resource(stream=iter([b"ok"]))\nr.parts()\nassert r.closed\nassert r.consumed\n')
    full = transfer_intents(a, b, {'Resource', 'parts'})
    compact = transfer_intents(a, b, {'Resource', 'parts'}, best_only=True)
    expected = {}
    for row in full:
        expected.setdefault(row['template'], row)
    assert compact == list(expected.values())


def test_other_resource_observer_does_not_establish_same_object_edge():
    a = facts('r = Resource(stream=iter([b"bad"]))\nwith raises(Error):\n    list(r.parts())\n')
    b = facts('r = Resource(stream=iter([b"ok"]))\ns = Resource(stream=iter([b"ok"]))\nlist(r.parts())\nassert s.closed\n')
    assert not any(row['template'] == 'observer_transfer' for row in transfer_intents(a, b, {'parts'}))


def test_conditional_binding_and_field_alias_are_not_same_constructor_proof():
    b = facts('r = Resource(content=b"ok")\nr.parts()\nassert r.closed\n')
    a = facts('r = Resource(stream=iter([b"bad"]))\nif buffered:\n    r = Resource(content=b"bad")\nwith raises(Error):\n    r.parts()\n')
    observer = next(row for row in transfer_intents(a, b, {'parts'}) if row['template'] == 'observer_transfer')
    assert observer['constructor_mode'] == 'unknown'
    assert observer['binding_status'] == 'conditional_unresolved'
    a = facts('r = left.response\nwith raises(Error):\n    r.parts()\n')
    b = facts('r = right.response\nr.parts()\nassert r.closed\n')
    observer = next(row for row in transfer_intents(a, b, {'parts'}) if row['template'] == 'observer_transfer')
    assert observer['constructor_mode'] == 'unknown'


def test_alias_chain_proof_contains_each_binding_statement():
    a = facts('r = Resource()\ns = r\ninstall(s)\n')
    edge = next(edge for edge in a['edges'] if edge['consumer']['leaf'] == 'install')
    assert len(edge['proofs']) == 2
    assert {tuple(ref['bytes']) for ref in edge['proofs']} == {(0, 14), (15, 20)}


def test_literal_only_changes_do_not_supply_input_relation():
    a, b = facts('parse(12, "one")'), facts('parse(99, "two")')
    assert transfer_intents(a, b, {'parse'}) == []
    assert transfer_intents(facts('parse(("a" "b"))'), facts('parse("ab")'), {'parse'}) == []


def test_byte_and_text_inputs_preserve_different_types():
    rows = transfer_intents(facts('parse(b"same")'), facts('parse("same")'), {'parse'})
    assert rows[0]['difference'] == {'kind': 'input_shape', 'a': ('bytes',), 'b': ('string',)}


def test_keyword_presence_and_boolean_modes_are_structural_inputs():
    rows = transfer_intents(facts('parse(data, strict=False)'), facts('parse(data, strict=True, context=ctx)'), {'parse'})
    assert {row['difference']['kind'] for row in rows} == {'input_shape', 'port_presence'}
    assert {row['cut'] for row in rows} == {'keyword:strict', 'keyword:context'}


def test_argument_identity_partition_is_a_relation():
    rows = transfer_intents(facts('combine(x, x)'), facts('combine(x, y)'), {'combine'})
    assert len(rows) == 1
    assert rows[0]['difference']['kind'] == 'binding_identity_partition'
    rows = transfer_intents(facts('combine(x)'), facts('combine(x.value)'), {'combine'})
    assert not any(row['difference']['kind'] == 'binding_identity_partition' for row in rows)


def test_constructor_result_to_named_consumer_has_source_proof():
    a = facts('const r = new Resource({mode: true});', path='test.js')
    b = facts('const r = new Resource({mode: true});\nregistry.add(r)', path='test.js', source='b')
    row = next(row for row in transfer_intents(a, b, {'Resource'}) if row['template'] == 'producer_consumer_transfer')
    assert row['consumer_api']['leaf'] == 'add'
    assert row['cut'] == 'argument:0'
    assert row['a_endpoint']['role'] == 'result'
    assert row['b_endpoint']['role'] == 'argument:0'
    assert row['edge_basis'] == 'named_binding'
    assert row['source_proof'][-1]['bytes'] == [6, 36]


def test_generic_type_and_unbound_name_do_not_supply_constructor_edge():
    a = facts('r = T()')
    b = facts('r = T()\nregistry.add(r)')
    assert transfer_intents(a, b, {'T'}) == []
    a = facts('r = factory()')
    b = facts('r = factory()\nregistry.add(r)')
    assert transfer_intents(a, b, {'factory'}) == []
    a = facts('x = holder.Get()', path='test.go')
    b = facts('x = other.Get()\nx.Value()', path='test.go')
    assert transfer_intents(a, b, {'Get'}) == []


def test_nested_scope_does_not_inherit_a_proven_resource_binding():
    data = facts('r = Resource()\ndef callback():\n    registry.add(r)\n')
    assert not data['edges']


def test_go_struct_fields_and_opaque_dsl_are_preserved_separately():
    data = facts('func Test(t *testing.T) {\n x := NewThing(Options{Sync: true})\n use(x)\n script := `factory := func() { n := 0; return func() { n++ } }`\n}', path='test.go')
    assert any(edge['producer']['leaf'] == 'NewThing' and edge['consumer']['leaf'] == 'use' for edge in data['edges'])
    assert not any(op['leaf'] == 'factory' for op in data['operations'])
    assert any(row['kind'] == 'opaque_string_input' for row in data['unknowns'])


def test_rust_qualified_constructor_result_has_a_real_consumer_port():
    a = facts('let r = Resource::new();', path='test.rs')
    b = facts('let r = Resource::new();\ninstall(r);', path='test.rs')
    row = next(row for row in transfer_intents(a, b, {'Resource'}) if row['template'] == 'producer_consumer_transfer')
    assert row['producer_api']['name'] == 'Resource.new'
    assert row['cut'] == 'argument:0'


def test_tsx_attribute_presence_is_not_a_literal_change():
    a = facts('const x = <View data={{key: 1}} />;', path='test.tsx')
    b = facts('const x = <View data={{key: 2}} enabled />;', path='test.tsx')
    rows = transfer_intents(a, b, {'View'})
    assert any(row['difference']['kind'] == 'port_presence' and row['cut'].endswith(':enabled') for row in rows)
    assert not any(row['cut'].endswith(':data') for row in rows)


def test_unparsed_resource_is_retained_unknown_and_unicode_refs_are_bytes():
    broken = facts('parse(\n')
    assert broken['operations'] == [] and broken['unknowns']
    raw = '# é\nparse(data)'
    parsed = facts(raw, start=100)
    op = next(op for op in parsed['operations'] if op['leaf'] == 'parse')
    assert op['ref']['bytes'] == [105, 116]
