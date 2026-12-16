"""Real captured blobs preserve module identities through recovery inputs."""
import gzip
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from recover_validation_programs import recover_case
from supplement_go_module_sources import submitted_go_module_sources
from eviweave.blobs import BlobStore


def test_recovery_retains_module_source_and_supplement_selects_only_submitted_blob(tmp_path):
    inventory = tmp_path / 'inventory'
    inventory.mkdir()
    store = BlobStore(inventory / 'blobs')
    store.create()
    bodies = [b'package app\nfunc TestReady() {}\n',
              b'module example.org/history\n', b'module "example.org/current/v2" // identity\n']
    paths = ['/app/main_test.go', '/app/go.mod', '/app/go.mod']
    versions = [{'path': path, 'sha256': store.put(raw)} for path, raw in zip(paths, bodies)]
    manifest = inventory / 'manifest.json'
    manifest.write_text(json.dumps({'source_versions': versions}))
    (inventory / 'index_summary.json').write_text(json.dumps({'manifest': str(manifest)}))
    (inventory / 'trajectory.json').write_text(json.dumps({'materials': {}, 'events': {}, 'edges': []}))
    ids = [str(manifest) + '#/source_versions/' + str(i) for i in range(len(versions))]
    catalog = [{'id': sid, 'path': entry['path'], 'origin': {'source': sid}, 'authored': False}
               for sid, entry in zip(ids, versions)]
    with gzip.open(inventory / 'source_catalog.json.gz', 'wt') as stream:
        json.dump(catalog, stream)
    (inventory / 'carriers.json').write_text('[]')
    recover_case('sample', str(inventory), tmp_path / 'recovered', '/app')
    with gzip.open(tmp_path / 'recovered/cases/sample/sources.json.gz', 'rt') as stream:
        recovered = json.load(stream)
    assert set(recovered) == set(ids)
    assert [recovered[sid]['text'].encode() for sid in ids] == bodies
    submitted = {entry['path']: entry['sha256'] for entry in versions}
    historical = {ids[0]: recovered[ids[0]], ids[1]: recovered[ids[1]]}
    added = submitted_go_module_sources(historical, submitted)
    assert set(added) == {ids[2]}
    assert recovered[ids[2]]['execution_refs'] == []
    assert added[ids[2]] == {key: recovered[ids[2]][key] for key in ('path', 'sha256', 'text', 'origin')}
    assert submitted_go_module_sources({**historical, **added}, submitted) == {}
