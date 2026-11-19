"""Source provenance survives removing path/name from connection identity."""
from copy import deepcopy
from eviweave.source_adapter_roots import source_connection_view


def test_source_link_identity_preserves_root_and_all_receipts():
    rows = {1: [
        {'target': 'run', 'port': 'arg0', 'atom': ('source_caller', '/one.py', 'first'),
         'receipt': {'range': [12, 28]}, 'root_association': {'anchors': ['known-root']}},
        {'target': 'run', 'port': 'arg0', 'atom': ('source_caller', '/two.py', 'second'),
         'receipt': {'range': [50, 70]}, 'root_association': {'anchors': ['other-root']}},
        {'target': 'run', 'port': 'arg1', 'atom': ('source_definition', '/callee.py', 'run'),
         'receipt': {'range': [90, 100]}},
        {'target': 'run', 'port': 'receiver', 'atom': ('state_consumer_plan', 'full-conditions'),
         'receipt': {'state': 'guarded'}},
    ]}
    before = deepcopy(rows)
    adapted = source_connection_view(rows)
    assert rows == before
    assert adapted[1][0]['atom'] == adapted[1][1]['atom'] == ('source_caller',)
    for previous, current in zip(rows[1][:3], adapted[1][:3], strict=True):
        assert current['receipt']['source_identity_atom'] == previous['atom']
        restored = {**current, 'atom': current['receipt']['source_identity_atom'],
                    'receipt': {k: v for k, v in current['receipt'].items() if k != 'source_identity_atom'}}
        assert restored == previous
    assert adapted[1][3] == rows[1][3]
