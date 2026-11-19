import hashlib
import pytest

from eviweave.source_parameter_relations import (
    parameter_pair_cells,
    parameter_program_features,
    source_parameter_model,
)


SOURCE = '''package p
type Client struct { store *Counter }
type Counter struct { ceiling int }
type Batch struct {}
func Open() *Client { return &Client{} }
func (b *Batch) Tick() int { return 0 }
func (c *Client) Read(target int) error { return c.store.check(0, target) }
func (c *Client) Watch(target int) <-chan error { c.store.check(0, target); return nil }
func (s *Counter) check(noise int, target int) error {
    if target <= s.ceiling { return nil }; return nil
}
'''
ISSUE = 'Add `Read` and `Watch` to inspect committed positions.'


def added_patch(source, path='counter.go'):
    return (f'diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n'
            f'@@ -0,0 +1,{len(source.splitlines())} @@\n'
            + ''.join('+' + line + '\n' for line in source.splitlines()))


def program(body, identity='host'):
    return {'id': identity, 'path': 'probe.go', 'text': 'package p\nfunc probe() {\n' + body + '\n}\n'}


@pytest.mark.parametrize('expression', ['seq+1', '1+seq', '(1)+(seq)', '((seq)+1)',
                                        '1 /* irrelevant */ + seq'])
def test_integer_addition_operand_order_preserves_guard_cell_and_source(expression):
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    left = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(' + expression + ')')
    right = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Watch(seq)', 'donor')
    lf, rf = parameter_program_features(left, model), parameter_program_features(right, model)
    cell, = parameter_pair_cells(left, right, lf, rf).values()
    change = cell['mutation']
    assert (change['operator'], change['delta'], change['producers']) == ('+', 1, (('Batch', 'Tick'),))
    raw = left['text'].encode()
    assert raw[slice(*change['input_range'])].decode() == expression
    assert raw[slice(*change['producer_expression_range'])] == b'seq'
    assert raw[slice(*change['offset_range'])] == b'1'


def test_subtraction_does_not_commute_the_producer_with_the_offset():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    left = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(seq-1)')
    right = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(1-seq)')
    assert parameter_program_features(left, model)['mutations'][0]['delta'] == -1
    assert not parameter_program_features(right, model)['mutations']


@pytest.mark.parametrize('result_type', ['error', '<-chan error'])
def test_shared_input_guard_does_not_require_different_result_types(result_type):
    source = SOURCE.replace('Watch(target int) <-chan error', 'Watch(target int) ' + result_type)
    model = source_parameter_model(ISSUE, added_patch(source))
    left = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(seq+1)')
    right = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Watch(seq)', 'donor')
    lf, rf = parameter_program_features(left, model), parameter_program_features(right, model)
    cell, = parameter_pair_cells(left, right, lf, rf).values()
    assert cell['mutation']['target'] == ('Client', 'Read')
    assert cell['target']['target'] == ('Client', 'Watch')
    assert cell['mutation']['guard']['guard'] == cell['target']['guard']['guard']
    assert cell['target']['result_types'] == (result_type,)


def test_unrelated_receiver_method_name_does_not_remove_a_parameter_relation():
    source = SOURCE + '''type Other struct {}
func (o *Other) Watch(value int) {}
func (o *Other) Renamed(value int) {}
'''
    model = source_parameter_model(ISSUE, added_patch(source))
    right = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Watch(seq)', 'donor')
    right_features = parameter_program_features(right, model)
    original = 'c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(seq+1)'
    keys = []
    for additional in ('', '; other:=&Other{}; other.Watch(0)', '; other:=&Other{}; other.Renamed(0)'):
        left = program(original + additional)
        left_features = parameter_program_features(left, model)
        cells = parameter_pair_cells(left, right, left_features, right_features)
        cell, = cells.values()
        assert cell['mutation']['target'] == ('Client', 'Read')
        assert cell['target']['target'] == ('Client', 'Watch')
        assert cell['mutation']['text'] == 'seq+1'
        assert cell['producer_alignment'] == (('Batch', 'Tick'),)
        keys.append(set(cells))
    assert keys[0] == keys[1] == keys[2]


def test_renamed_source_guard_preserves_receiver_types_slots_and_byte_receipts():
    renamed = SOURCE.replace('Read', 'Await').replace('Watch', 'Subscribe').replace('ceiling', 'watermark')
    model = source_parameter_model('Add `Await` and `Subscribe`.', added_patch(renamed))
    left = program('c := Open(); b := &Batch{}; seq := b.Tick(); c.Await(seq+1)')
    right = program('c := Open(); b := &Batch{}; seq := b.Tick(); ch := c.Subscribe(seq); _ = <-ch', 'donor')
    lf = parameter_program_features(left, model)
    rf = parameter_program_features(right, model)
    cell, = parameter_pair_cells(left, right, lf, rf).values()
    assert cell['certainty'] == 'static_may_flow'
    assert cell['mutation']['producers'] == (('Batch', 'Tick'),)
    assert cell['producer_alignment'] == (('Batch', 'Tick'),)
    assert cell['mutation']['guard']['input_slot'] == 0
    guard = cell['mutation']['guard']['guard']
    assert guard['parameter'] == 1
    assert guard['state'] == ('Counter', 'watermark')
    assert renamed.encode()[slice(*guard['range'])] == b'target <= s.watermark'
    assert left['text'].encode()[slice(*cell['mutation']['input_range'])] == b'seq+1'
    assert cell['mutation']['guard']['route'][0]['callee'] == ('Counter', 'check')


def test_same_condition_can_be_reached_through_different_public_parameter_slots():
    source = SOURCE.replace('Read(target int)', 'Read(ignored int, target int)')
    model = source_parameter_model(ISSUE, added_patch(source))
    wrong = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(seq+1, 7)')
    right = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(7, seq+1)')
    assert parameter_program_features(wrong, model)['mutations'] == []
    mutation, = parameter_program_features(right, model)['mutations']
    assert mutation['guard']['input_slot'] == 1
    assert model['targets'][('Client', 'Watch')]['parameters'][0]['input_slot'] == 0


def test_array_capacity_increment_does_not_become_a_target_input_increment():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    source = program('c:=Open(); size:=4096; chans:=make([]<-chan error,0,size+1); '
                     'chans=append(chans,c.Watch(1<<30)); _=chans')
    features = parameter_program_features(source, model)
    assert features['mutations'] == []
    assert len(features['invocations']) == 1


def test_local_shadow_and_competing_writes_do_not_reuse_a_previous_producer():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    source = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); '
                     '{ seq:=9; c.Read(seq+1) }; c.Read(seq+1); seq=8; c.Read(seq+1)')
    features = parameter_program_features(source, model)
    mutation, = features['mutations']
    assert source['text'].encode()[slice(*mutation['range'])] == b'c.Read(seq+1)'
    assert mutation['range'][0] == source['text'].index('c.Read(seq+1); seq=8')


def test_source_parameter_shadow_or_transformed_alias_does_not_forward_identity():
    for body in ('{ target:=7; return c.store.check(0,target) }',
                 'alias:=target+1; return c.store.check(0,alias)',
                 'alias:=Opaque(target); return c.store.check(0,alias)',
                 'target=7; return c.store.check(0,target)'):
        source = SOURCE.replace('return c.store.check(0, target)', body)
        model = source_parameter_model(ISSUE, added_patch(source))
        assert model['targets'][('Client', 'Read')]['parameters'] == []
        assert model['targets'][('Client', 'Watch')]['parameters']


@pytest.mark.parametrize('prefix', [
    'int := func(x int) int { return 0 }; ',
    'var int = func(x int) int { return 0 }; ',
])
def test_shadowed_integer_function_is_not_a_transparent_builtin_conversion(prefix):
    source = SOURCE.replace('return c.store.check(0, target)',
                            prefix + 'return c.store.check(0, int(target))')
    model = source_parameter_model(ISSUE, added_patch(source))
    assert model['targets'][('Client', 'Read')]['parameters'] == []
    assert model['targets'][('Client', 'Watch')]['parameters']


def test_integer_conversion_requires_builtin_identity_including_other_source_files():
    source = SOURCE.replace('return c.store.check(0, target)', 'return c.store.check(0, int(target))')
    builtin = source_parameter_model(ISSUE, added_patch(source))
    assert builtin['targets'][('Client', 'Read')]['parameters']
    other = 'package p\nfunc int(x int) int { return 0 }\n'
    shadowed = source_parameter_model(ISSUE, added_patch(source) + added_patch(other, 'conversion.go'))
    assert shadowed['targets'][('Client', 'Read')]['parameters'] == []


def test_constructor_lookup_respects_local_binding_and_restores_after_its_block():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    material = program('b:=&Batch{}; seq:=b.Tick(); '
                       '{ Open:=func() *Foreign { return nil }; c:=Open(); c.Read(seq+1) }; '
                       'c:=Open(); c.Read(seq+1)')
    features = parameter_program_features(material, model)
    mutation, = features['mutations']
    unresolved, = features['unresolved']
    assert unresolved['reason'] == 'target_receiver_unresolved'
    assert mutation['range'][0] > unresolved['range'][0]
    assert material['text'].encode()[slice(*mutation['range'])] == b'c.Read(seq+1)'


def test_function_parameter_cannot_borrow_a_package_constructor_result():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    material = {'id': 'shadow', 'path': 'probe.go', 'text':
                'package p\nfunc probe(Open func() *Foreign) { '
                'c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(seq+1) }'}
    features = parameter_program_features(material, model)
    assert features['mutations'] == features['invocations'] == []
    assert features['unresolved'][0]['reason'] == 'target_receiver_unresolved'


def test_unchanged_scalar_alias_can_forward_but_a_later_assignment_is_not_earlier_evidence():
    source = SOURCE.replace('return c.store.check(0, target)',
                            'alias:=target; return c.store.check(0,alias)')
    model = source_parameter_model(ISSUE, added_patch(source))
    assert model['targets'][('Client', 'Read')]['parameters']
    material = program('c:=Open(); b:=&Batch{}; var seq int; c.Read(seq+1); seq=b.Tick()')
    assert parameter_program_features(material, model)['mutations'] == []


def test_an_ordinary_call_output_is_its_own_producer_not_its_arguments_producer():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    source = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); transformed:=Opaque(seq); c.Read(transformed+1)')
    mutation, = parameter_program_features(source, model)['mutations']
    assert mutation['producers'] == (('', 'Opaque'),)


def test_unresolved_receiver_does_not_borrow_another_owners_method():
    source = SOURCE.replace('type Client struct { store *Counter }',
                            'type Client struct { store *Counter; external *Foreign }')
    source = source.replace('return c.store.check(0, target)', 'return c.external.check(0, target)')
    model = source_parameter_model(ISSUE, added_patch(source))
    assert model['targets'][('Client', 'Read')]['parameters'] == []
    assert any(row['reason']=='forward_receiver_or_method_unresolved' for row in model['unresolved'])
    material = program('c:=ForeignOpen(); b:=&Batch{}; seq:=b.Tick(); c.Watch(seq+1)')
    features = parameter_program_features(material, model)
    assert features['mutations'] == features['invocations'] == []
    assert features['unresolved'][0]['reason'] == 'target_receiver_unresolved'


def test_parse_failures_are_recorded_without_source_facts():
    model = source_parameter_model(ISSUE, added_patch('package p\nfunc (c *Client) Read( {\n'))
    assert model['targets'] == {}
    assert model['unresolved'][0]['reason'] == 'source_parse_error'
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    broken = {'id':'bad','path':'bad.go','text':'package p\nfunc x( { c.Read(0)'}
    features = parameter_program_features(broken, model)
    assert features['mutations'] == features['invocations'] == []
    assert features['unresolved'][0]['reason'] == 'program_parse_error'


def test_go_parse_failure_does_not_keep_valid_prefix_relations():
    source = SOURCE + '\nfunc broken(){ missing := ; }\n'
    model = source_parameter_model(ISSUE, added_patch(source))
    assert model['targets'] == {}
    assert model['unresolved'][0]['reason'] == 'source_parse_error'
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    material = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); c.Read(seq+1); missing := ;')
    features = parameter_program_features(material, model)
    assert features['invocations'] == features['mutations'] == []
    assert features['unresolved'][0]['reason'] == 'program_parse_error'


def test_modified_file_uses_exact_git_postimage_and_retains_unresolved_history():
    raw = SOURCE.encode()
    blob = hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    patch = (f'diff --git a/counter.go b/counter.go\nindex 0000000..{blob[:12]} 100644\n'
             '--- a/counter.go\n+++ b/counter.go\n@@ -1,1 +1,1 @@\n-package old\n+package p\n')
    captures = {'old':{'path':'/checkout/counter.go','text':SOURCE.replace('ceiling','wrong')},
                'new':{'path':'/checkout/counter.go','text':SOURCE}}
    model = source_parameter_model(ISSUE,patch,captures)
    assert model['sources'][0]['basis'] == 'new'
    assert model['targets'][('Client','Read')]['parameters'][0]['guard']['state'] == ('Counter','ceiling')
    missing = source_parameter_model(ISSUE,patch,{'old':captures['old']})
    assert missing['targets'] == {}
    assert missing['unresolved'][0]['reason'] == 'postimage_source_unresolved'


def test_increments_invalidate_parameter_identity_and_material_value_origin():
    source = SOURCE.replace('return c.store.check(0, target)', 'target++; return c.store.check(0,target)')
    model = source_parameter_model(ISSUE, added_patch(source))
    assert model['targets'][('Client', 'Read')]['parameters'] == []
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    material = program('c:=Open(); b:=&Batch{}; seq:=b.Tick(); seq++; c.Read(seq+1)')
    assert parameter_program_features(material, model)['mutations'] == []


def test_conflicting_package_owners_and_functions_are_not_silently_overwritten():
    other = '''package other
type Client struct { unrelated int }
func Open() *Client { return &Client{} }
'''
    model = source_parameter_model(ISSUE, added_patch(SOURCE) + added_patch(other, 'other/client.go'))
    assert model['targets'] == {}
    assert 'Open' not in model['functions']
    assert any(row['reason']=='owner_namespace_conflict' for row in model['unresolved'])
    assert any(row['reason']=='function_namespace_conflict' for row in model['unresolved'])


def test_parse_boundary_handles_broken_declarations_and_assignment_nodes():
    broken_sources = [
        'package p\ntype Client struct {\nfunc (c *) Read(target) error { return }\n',
        'package p\nfunc probe() { var missing = ; x, := ; y := broken( }\n',
        'package p\nfunc (c *Client) Read(target int) error { x := ; c. }\n',
    ]
    for text in broken_sources:
        model = source_parameter_model(ISSUE, added_patch(text))
        assert not model['targets']
        assert model['unresolved'][0]['reason'] == 'source_parse_error'
        features = parameter_program_features({'path':'broken.go','text':text}, model)
        assert features['unresolved'][0]['reason'] == 'program_parse_error'


def test_go_integer_literal_bases_are_interpreted_after_real_parsing():
    model = source_parameter_model(ISSUE, added_patch(SOURCE))
    for literal, expected in (('01', 1), ('0_7', 7), ('0o10', 8), ('0x10', 16), ('0b10', 2), ('1_000', 1000)):
        material = program(f'c:=Open(); b:=&Batch{{}}; seq:=b.Tick(); c.Read(seq+{literal})')
        mutation, = parameter_program_features(material, model)['mutations']
        assert mutation['delta'] == expected


def test_added_file_without_final_newline_keeps_exact_postimage_digest():
    source = SOURCE.removesuffix('\n')
    patch = added_patch(source) + '\\ No newline at end of file\n'
    model = source_parameter_model(ISSUE, patch)
    assert model['sources'][0]['sha256'] == hashlib.sha256(source.encode()).hexdigest()
def test_go_named_method_result_preserves_type_across_cleanup_comment():
    from eviweave.source_parameter_relations import _GoFile

    # The submitted Checkpoint method's named result carries this comment.
    source = _GoFile('/app/checkpoint.go', '''package sample
type DB struct{}
func (d *DB) Checkpoint(destDir string) (
    ckErr error, /* used in deferred cleanup */
) { return nil }
''')
    assert not source.root.has_error
    method = next(node for node in source.root.named_children if node.type == 'method_declaration')
    assert source.results(method) == ('error',)
