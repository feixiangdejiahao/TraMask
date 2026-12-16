from eviweave.program_ranking import public_guidance
from eviweave.program_search import search_program_pairs
from eviweave.source_parameter_relations import source_parameter_model


def test_shared_source_condition_selects_the_matching_producer_at_one_pair_budget():
    source = '''package p
type Store struct { high int }
type Batch struct {}
func Open() *Store { return &Store{} }
func (b *Batch) Sequence() int { return 0 }
func (d *Store) Wait(n int) error { return d.check(n) }
func (d *Store) Subscribe(n int) <-chan error { d.check(n); return nil }
func (d *Store) check(n int) error { if n <= d.high { return nil }; return nil }
'''
    patch = ('diff --git a/store.go b/store.go\n--- /dev/null\n+++ b/store.go\n'
             f'@@ -0,0 +1,{len(source.splitlines())} @@\n'
             + ''.join('+' + line + '\n' for line in source.splitlines()))
    issue = 'Add `Wait` and `Subscribe` to observe a committed sequence.'
    model = source_parameter_model(issue, patch)

    def program(identity, body):
        return {'id': identity, 'name': 'probe', 'path': 'probe.go', 'carrier_ids': [identity],
                'text': 'package p\nfunc probe() { ' + body + ' }\n'}

    host = program('host', 'd:=Open(); b:=&Batch{}; n:=b.Sequence(); d.Wait(n+1)')
    unrelated = program('a_shorter', 'd:=Open(); ch:=d.Subscribe(99); _=<-ch')
    matching = program('b_matching', 'd:=Open(); b:=&Batch{}; n:=b.Sequence(); ch:=d.Subscribe(n); _=<-ch')
    result = search_program_pairs([host], [unrelated, matching], budget=1,
                                  selection='novel_relations', guidance=public_guidance(issue, patch),
                                  parameter_relations=model)
    candidate, = [row for row in result['candidates'] if row['B'] is not None]
    assert (candidate['A'], candidate['B']) == ('host', 'b_matching')
    receipt, = result['ranking_evidence'][0]['source_parameter_matches']
    assert receipt['producer_alignment'] == (('Batch', 'Sequence'),)
    assert receipt['mutation']['text'] == 'n+1'
    assert result['summary']['source_parameter_cells'] == 1
