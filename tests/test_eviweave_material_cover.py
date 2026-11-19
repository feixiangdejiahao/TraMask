"""The incremental cover preserves the original greedy selection sequence."""
from copy import deepcopy
from random import Random

from eviweave.material_packages import _cover


def _scan_cover(packages):
    """Frozen scan-based score used before the postings optimization."""
    candidates = [(p, set(p['facts']), set(p['materials'])) for p in packages]
    remaining = set().union(*(facts for _, facts, _ in candidates))
    selected, material_refs = [], set()
    while remaining:
        scored = []
        for package, facts, materials in candidates:
            gain = len(remaining & facts)
            if gain:
                added = len(materials - material_refs)
                scored.append(((-gain / max(1, added), added, len(materials), package['id']), package))
        chosen = min(scored, key=lambda row: row[0])[1]
        selected.append(chosen)
        material_refs.update(chosen['materials'])
        remaining.difference_update(chosen['facts'])
    return selected


def test_joint_facts_and_material_sharing_change_later_choices():
    packages = [
        {'id': 'a', 'facts': ['a', 'b', 'c', 'd'], 'materials': ['root', 'shared']},
        {'id': 'b', 'facts': ['a', 'b', 'e'], 'materials': ['shared', 'x']},
        {'id': 'c', 'facts': ['c', 'f'], 'materials': ['root', 'y']},
        {'id': 'd', 'facts': ['g', 'h'], 'materials': ['shared', 'x']},
        {'id': 'e', 'facts': ['e', 'f', 'g', 'h'], 'materials': ['z', 'w', 'v']},
    ]
    # Choosing d makes b free; b then beats c on the added-material tie.
    assert [p['id'] for p in _cover(packages)] == ['a', 'd', 'b', 'c']
    assert _cover(packages) == _scan_cover(packages)


def test_overlapping_facts_lower_an_unselected_candidates_gain():
    packages = [
        {'id': 'a', 'facts': ['a', 'b', 'c'], 'materials': ['one']},
        {'id': 'b', 'facts': ['a', 'b', 'd', 'e'], 'materials': ['two', 'three']},
        {'id': 'c', 'facts': ['d', 'f'], 'materials': ['four']},
    ]
    assert [p['id'] for p in _cover(packages)] == ['a', 'c', 'b']
    assert _cover(packages) == _scan_cover(packages)


def test_duplicate_ids_use_original_list_order_and_keep_complete_payloads():
    first = {'id': 'same', 'facts': ['shared', 'left'], 'materials': ['m'],
             'relations': [{'side': 'left'}]}
    second = {'id': 'same', 'facts': ['shared', 'right'], 'materials': ['m'],
              'relations': [{'side': 'right'}]}
    redundant = {'id': 'same', 'facts': ['shared', 'left'], 'materials': ['m'],
                 'relations': [{'side': 'redundant'}]}
    packages = [first, second, redundant]
    selected = _cover(packages)
    assert len(selected) == 2
    assert selected[0] is first
    assert selected[1] is second
    assert selected == _scan_cover(packages)
    assert _cover([redundant, second, first])[0] is redundant


def test_empty_and_duplicate_members_keep_set_score_semantics():
    assert _cover([]) == []
    assert _cover([{'id': 'empty', 'facts': [], 'materials': ['unused']}]) == []
    packages = [
        {'id': 'empty', 'facts': [], 'materials': ['unused']},
        {'id': 'a', 'facts': ['a', 'a', 'b'], 'materials': ['m', 'm']},
        {'id': 'b', 'facts': ['b', 'c'], 'materials': ['m']},
        {'id': 'c', 'facts': ['d'], 'materials': []},
        {'id': 'd', 'facts': ['e'], 'materials': ['other']},
    ]
    assert [p['id'] for p in _cover(packages)] == ['a', 'c', 'b', 'd']
    assert _cover(packages) == _scan_cover(packages)


def test_mixed_overlaps_match_scan_sequence_without_mutating_inputs():
    random = Random(5011)
    for _ in range(100):
        packages = []
        for number in range(random.randrange(1, 50)):
            packages.append({
                'id': 'package-' + str(random.randrange(10)),
                'facts': ['fact-' + str(random.randrange(30)) for _ in range(random.randrange(15))],
                'materials': ['material-' + str(random.randrange(12))
                              for _ in range(random.randrange(7))],
                'projections': [number], 'relations': [{'candidate': number}],
            })
        original = deepcopy(packages)
        selected, expected = _cover(packages), _scan_cover(packages)
        assert selected == expected
        assert all(actual is before for actual, before in zip(selected, expected))
        assert packages == original
