"""Recovery keeps undecodable fixture bytes without admitting invented source text."""
import gzip
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from recover_validation_programs import recover_case
from eviweave.blobs import BlobStore


@pytest.mark.parametrize('fixture_is_carrier', [False, True])
def test_latin1_fixture_is_retained_and_valid_test_still_recovers(tmp_path, fixture_is_carrier):
    inventory = tmp_path / 'inventory'
    inventory.mkdir()
    store = BlobStore(inventory / 'blobs')
    store.create()
    bodies = [b'def test_value():\n    assert 1 == 1\n',
              b'# -*- coding: latin-1 -*-\n# caf\xe9\ndef test_fixture():\n    assert True\n']
    paths = ['/app/test_value.py', '/app/examples/latin1.py']
    manifest = inventory / 'manifest.json'
    manifest.write_text(json.dumps({'source_versions': [
        {'path': path, 'sha256': store.put(raw)} for path, raw in zip(paths, bodies)]}))
    (inventory / 'trajectory.json').write_text(json.dumps({'materials': {}, 'events': {}, 'edges': []}))
    (inventory / 'index_summary.json').write_text(json.dumps({'manifest': str(manifest)}))
    sources = [str(manifest) + '#/source_versions/' + str(i) for i in range(2)]
    catalog = [{'id': sid, 'path': path, 'origin': {'source': sid}, 'authored': True}
               for sid, path in zip(sources, paths)]
    with gzip.open(inventory / 'source_catalog.json.gz', 'wt') as stream:
        json.dump(catalog, stream)
    carriers = [{'id': 'valid', 'source': sources[0], 'name': 'test_value',
                 'start': 0, 'end': len(bodies[0]), 'kind': 'formal_test', 'execution_actions': ['s1_c0']}]
    if fixture_is_carrier:
        carriers.append({'id': 'latin1', 'source': sources[1], 'name': 'test_fixture',
                         'start': 0, 'end': len(bodies[1]), 'kind': 'formal_test', 'execution_actions': ['s2_c0']})
    (inventory / 'carriers.json').write_text(json.dumps(carriers))
    out = tmp_path / 'recovery'
    summary = recover_case('S001', str(inventory), out, '/app')
    case = out / 'cases/S001'
    assert summary['recovered_agent_programs'] == 1
    assert summary['sources'] == 1 and summary['selected_sources'] == 2
    assert summary['unparsed_sources'] == 1
    assert summary['unresolved_agent'] == int(fixture_is_carrier)
    assert json.loads((case / 'carriers.json').read_text()) == carriers
    unparsed, = json.loads((case / 'unparsed_sources.json').read_text())
    assert (case / unparsed['raw_artifact']).read_bytes() == bodies[1]
    assert unparsed['sha256'] == hashlib.sha256(bodies[1]).hexdigest()
    assert unparsed['carrier_ids'] == (['latin1'] if fixture_is_carrier else [])
    assert store.read(unparsed['sha256']) == bodies[1]
    with gzip.open(case / 'sources.json.gz', 'rt') as stream:
        recovered = json.load(stream)
    assert set(recovered) == {sources[0]}
    assert recovered[sources[0]]['text'].encode() == bodies[0]
