from eviweave.material_prompt import material_catalog
from eviweave.material_retrieval import material_index, retrieve


def test_shared_unicode_source_keeps_versions_and_attachment_ownership():
    text = 'def probe():\n    return "中"\n'
    helper = 'def consume(value):\n    print(value)\n'
    sources = {'old': {'path': 'probe.py', 'text': text},
               'new': {'path': 'probe.py', 'text': text},
               'helper': {'path': 'helper.py', 'text': helper}}
    programs = [
        {'id': 'a', 'name': 'probe', 'source': 'old', 'ranges': [[0, len(text.encode())]],
         'text': text, 'parts': [], 'agent_eligible': True},
        {'id': 'b', 'name': 'probe', 'source': 'new', 'ranges': [[0, len(text.encode())]],
         'text': text, 'parts': [{'source': 'helper', 'ranges': [[0, len(helper.encode())]]}],
         'agent_eligible': False}]
    catalog, identities = material_catalog(programs, sources)
    assert identities == {'P00000': 'a', 'P00001': 'b'}
    assert len(catalog['documents']) == 2
    a, b = catalog['programs']
    assert len(a['sections']) == 1 and len(b['sections']) == 2
    assert a['sections'][0]['version'] != b['sections'][0]['version']
    assert a['sections'][0]['fragments'] == b['sections'][0]['fragments']
    fragment, = b['sections'][1]['fragments']
    assert catalog['documents'][fragment] == helper


def test_retrieval_searches_attached_material_and_respects_endpoint_role():
    sources = {'helper': {'text': 'def injectSyncFailure():\n    return fs\n'}}
    programs = [
        {'id': 'agent', 'name': 'test_wait', 'path': 'test_db.py', 'text': 'wait(db)', 'parts': []},
        {'id': 'donor', 'name': 'test_write', 'path': 'test_db.py', 'text': 'write(db)',
         'parts': [{'source': 'helper', 'ranges': [[0, len(sources['helper']['text'])]]}]}]
    index = material_index(programs, sources)
    assert retrieve(index, ['injectSyncFailure'], {'agent'}) == []
    hits = retrieve(index, ['injectSyncFailure'], {'agent', 'donor'})
    assert [row['id'] for row in hits] == ['donor']
    assert hits == retrieve(index, ['injectSyncFailure'], {'donor', 'agent'})
