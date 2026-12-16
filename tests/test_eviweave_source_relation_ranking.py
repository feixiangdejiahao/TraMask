from eviweave.program_search import program_profile
from eviweave.program_ranking import public_guidance, prepare_program_guidance, pair_guidance


def prepared(*texts):
    programs = [{'name': 'probe', 'path': 'probe.js', 'text': text} for text in texts]
    guidance = public_guidance('Preserve configuration option behavior.', '')
    rows, weights = prepare_program_guidance(programs, [program_profile(p) for p in programs],
                                              guidance, source_relations=True)
    return rows, weights, guidance


def contrasts(result):
    return {key for key in result['cells'] if key[0] == ('structured_input_contrast',)}


def test_same_configuration_propagation_does_not_gain_multiple_relationships():
    rows, weights, guidance = prepared(
        'const x=run(\'{"option":true}\'); inspect(x);',
        'const x=run(\'{"option":false}\'); inspect(x);')
    pair = pair_guidance(rows[0], rows[1], ['run', 'inspect'], guidance, weights,
                         source_relations=True)
    assert len(contrasts(pair)) == 1
    receipt_apis = {row['api'] for row in pair['matches'] if row['cross_input_relation_support']}
    assert receipt_apis == {'run', 'inspect'}


def test_distinct_producers_remain_distinct_even_with_equal_configuration_fields():
    rows, weights, guidance = prepared(
        'const x=run(\'{"option":true}\'); inspect(x);',
        'const x=other(\'{"option":true}\'); inspect(x);',
        'const x=run(\'{"option":false}\'); inspect(x);')
    left = contrasts(pair_guidance(rows[0], rows[2], ['inspect'], guidance, weights,
                                   source_relations=True))
    other = contrasts(pair_guidance(rows[1], rows[2], ['inspect'], guidance, weights,
                                    source_relations=True))
    assert len(left) == len(other) == 1
    assert left.isdisjoint(other)


def test_unconsumed_json_cannot_contribute_to_the_target_input():
    rows, _, _ = prepared('const unused=\'{"other":true}\'; target(\'{"option":true}\');')
    facts = rows[0]['operations']['target'][0]['fact_sources']
    assert ('configuration_choice', 'json', ('option',), ('boolean', True)) in facts
    assert ('configuration_choice', 'json', ('other',), ('boolean', True)) not in facts


def test_joint_conditions_in_one_literal_do_not_gain_new_cross_input_priority():
    texts = ['Run(`try { throw(1) } catch e { string(e) }`);',
             'Run(`try { throw(2) } catch e { errtype(e) }`);']
    programs = [{'name': 'probe', 'path': 'probe.js', 'text': text} for text in texts]
    guidance = public_guidance('Support `throw`, `string` and `errtype` in catches.', '')
    rows, weights = prepare_program_guidance(programs, [program_profile(p) for p in programs],
                                              guidance, source_relations=True)
    old = pair_guidance(rows[0], rows[1], ['Run'], guidance, weights, source_relations=True)
    new = pair_guidance(rows[0], rows[1], ['Run'], guidance, weights,
                        source_relations=True, novel_relations=True)
    cross = lambda cells: {key[5] for key in cells if key[4] == 'cross_input_ingredients'}
    assert (('input_call', 'string'), ('input_call', 'throw')) in cross(old['cells'])
    assert (('input_call', 'string'), ('input_call', 'throw')) not in cross(new['cells'])
    assert (('input_call', 'string'), ('input_call', 'errtype')) in cross(new['cells'])


def test_target_relation_is_not_multiplied_by_observer_or_helper_propagation():
    programs = [{'name': 'probe', 'path': 'p.js', 'text': text} for text in (
        'const x=Run(`f := func(){ n := 0; return func(){n += 1} }`); x.Clone(); inspect(x);',
        'const x=Run(`f := func(){ n := 0; return [func(){n += 1},func(){return n}] }`); inspect(x);')]
    guidance = public_guidance('Cloned closures preserve shared captured locals.',
        '+++ b/p.go\n+func (c *Compiled) Clone() {}')
    rows, weights = prepare_program_guidance(programs, [program_profile(p) for p in programs], guidance)
    run = pair_guidance(*rows, ['Run'], guidance, weights, target_relations=True)
    also = pair_guidance(*rows, ['Run', 'inspect'], guidance, weights, target_relations=True)
    assert run['target_cells']
    assert run['target_cells'] == also['target_cells']
    assert all(key[0] == 'Clone' for key in run['target_cells'])


def test_lexical_import_name_identifies_the_target_without_changing_canonical_call():
    p = {'name': 'probe', 'path': 'p.js', 'text':
         'import Reporter from "./reporter"; const r=new Reporter({bail:1}); r.finish();'}
    guidance = public_guidance('The `Reporter` supports bail behavior.', '')
    rows, _ = prepare_program_guidance([p], [program_profile(p)], guidance)
    targets = {api for api, members in rows[0]['operations'].items() if any(x['public_target'] for x in members)}
    assert targets == {'./reporter.default'}


def test_same_method_on_different_receiver_producers_has_only_secondary_priority():
    programs = [{'name': 'probe', 'path': 'p.js', 'text': text} for text in (
        'const d=OpenDb({mode:"wait"}); d.Close();',
        'const r=OpenReader({mode:"buffer"}); r.Close();',
        'const d=OpenDb({mode:"buffer"}); d.Close();')]
    guidance = public_guidance('Preserve wait and buffer modes when `Close` is called.', '')
    rows, weights = prepare_program_guidance(programs, [program_profile(p) for p in programs], guidance)
    unrelated = pair_guidance(rows[0], rows[1], ['Close'], guidance, weights, target_relations=True)
    same = pair_guidance(rows[0], rows[2], ['Close'], guidance, weights, target_relations=True)
    assert unrelated['cells'] and not unrelated['target_cells']
    assert same['target_cells']


def test_condition_already_reaching_target_does_not_gain_again_from_another_program():
    code = '`f := func(){ n := 0; return func(){n += 1} }`'
    programs = [{'name': 'probe', 'path': 'p.js', 'text': text} for text in (
        'const x=Run(' + code + '); x.Clone(); inspect(x);',
        'const x=Run(' + code + '); display(x);')]
    guidance = public_guidance('Cloned closures preserve shared captured locals.',
        '+++ b/p.go\n+func (c *Compiled) Clone() {}')
    rows, weights = prepare_program_guidance(programs, [program_profile(p) for p in programs], guidance)
    pair = pair_guidance(*rows, ['Run'], guidance, weights, target_relations=True)
    assert pair['cells']
    assert not pair['target_cells']


def test_python_decorated_method_is_not_a_receiver_value_definition():
    program = {'name': 'test', 'path': 'p.py', 'text': '''class Nested:
    @classmethod
    def create(cls, value):
        return cls(factory(value))
result = Nested.create(1)
result.inspect()
'''}
    guidance = public_guidance('Use `create` to construct nested objects.', '')
    rows, _ = prepare_program_guidance([program], [program_profile(program)], guidance)
    operations = rows[0]['operations']
    assert operations['create'][0]['receiver_producers'] == frozenset()
    assert operations['inspect'][0]['receiver_producers'] == frozenset({'create'})
