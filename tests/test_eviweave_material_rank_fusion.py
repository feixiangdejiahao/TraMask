from eviweave.material_rank_fusion import fuse_material_rankings


def test_actual_union_counts_once_per_view_and_keeps_eligible_orientation():
    a = {'A': 'a', 'B': 'b', 'marginal_gain': 123}
    b = {'A': 'c', 'B': None}
    rows = fuse_material_rankings({'one': [a, {'A': 'b', 'B': 'a'}, b],
                                  'two': [b, a]}, {'a': 30, 'b': 20, 'c': 10})
    assert [(r['A'], r['B'], r['fusion_score']) for r in rows] == [
        ('a', 'b', '3/2'), ('c', None, '4/3')]
    assert len(rows[0]['origins']) == 2
    assert 'marginal_gain' not in rows[0]
    assert rows[0]['origins'][0]['choice']['marginal_gain'] == 123


def test_budget_tie_and_view_order_are_deterministic():
    rankings = {'x': [{'A': 'a', 'B': 'b'}], 'y': [{'A': 'c', 'B': None}]}
    costs = {'a': 20, 'b': 20, 'c': 10}
    expected = fuse_material_rankings(rankings, costs, budget=1)
    assert expected[0]['A'] == 'c'
    assert expected == fuse_material_rankings(dict(reversed(list(rankings.items()))), costs, budget=1)


def test_fusion_can_preserve_component_donor_budget_without_merging_packages():
    rankings = {'graph': [{'A': 'a', 'B': 'shared'}, {'A': 'c', 'B': 'd'}],
                'name': [{'A': 'b', 'B': 'shared'}, {'A': 'e', 'B': None}]}
    sizes = {p: 1 for p in ['a', 'b', 'c', 'd', 'e', 'shared']}
    control = fuse_material_rankings(rankings, sizes, budget=3)
    diverse = fuse_material_rankings(rankings, sizes, budget=3, reuse_supplement=False)
    assert sum(row['B'] == 'shared' for row in control) == 2
    assert sum(row['B'] == 'shared' for row in diverse) == 1
    assert {(row['A'], row['B']) for row in diverse} == {('a', 'shared'), ('c', 'd'), ('e', None)}
    assert fuse_material_rankings(rankings, sizes, budget=0, reuse_supplement=False) == []


def test_portfolio_credits_one_actual_package_and_applies_budget_after_deduplication():
    from eviweave.material_rank_fusion import select_material_portfolio

    best = {'A': 'light', 'B': 'same', 'bytes': 20, 'complete_identity': 'actual-light'}
    repeated = {'A': 'large', 'B': 'same', 'bytes': 50, 'complete_identity': 'actual-large'}
    reverse = {'A': 'same', 'B': 'light', 'bytes': 22}
    single = {'A': 'other', 'B': None, 'bytes': 45}
    sources = {'one': [repeated, single], 'two': [best, reverse]}
    expected = select_material_portfolio(sources, 2)
    assert [(p['A'],p['B']) for p in expected] == [('light','same'),('other',None)]
    assert expected[0]['complete_identity'] == 'actual-light'
    assert expected == select_material_portfolio({**sources,'z_copy': sources['one']}, 2)
    assert select_material_portfolio(sources, 0) == []


def test_only_distinct_pairs_consume_final_slots():
    from eviweave.material_rank_fusion import select_evidence_combinations

    coverage = [{'A': a, 'B': b, 'bytes': 20, 'complete_identity': a + str(b)}
                for a, b in [('a', 'b'), ('b', 'a'), ('c', 'b'), ('d', None), ('a', 'e')]]
    assert [(r['A'], r['B']) for r in select_evidence_combinations(coverage, [], 2)] == [
        ('a', 'b'), ('a', 'e')]
    assert select_evidence_combinations(coverage, [], 0) == []


def test_direct_transfer_order_depends_on_host_and_survives_finder_repartition():
    from eviweave.material_rank_fusion import select_evidence_combinations

    def row(a, b, size, name, origin):
        return {'A': a, 'B': b, 'bytes': size, 'host': [name],
                'origin': origin, 'complete_identity': a + str(b)}

    coverage = [row('h', None, 1, 'h', 'base'), row('h', 's', 20, 'h', 'base')]
    left = row('a1', 'b1', 2, 'versioned test', 'first')
    revised = row('a2', 'b2', 4, 'versioned test', 'second')
    other = row('c', 'd', 11, 'other test', 'first')
    def pairs(transfers):
        return [(r['A'], r['B']) for r in select_evidence_combinations(coverage, transfers, 3)]

    assert pairs([left, revised, other]) == [('a1', 'b1'), ('c', 'd'), ('h', 's')]
    assert pairs([dict(other, origin='split'), revised, left, left]) == pairs([left, revised, other])


def test_distinct_receiver_observations_share_the_budget_but_keep_the_original_host():
    from eviweave.material_rank_fusion import select_evidence_combinations

    transfers = [
        {"A": "test", "B": donor, "bytes": size, "host": ["test.py", "test_read"],
         "origin": "receiver_return", "complete_identity": donor}
        for donor, size in (("normal", 2), ("also_normal", 3), ("throws", 5))
    ]
    boundaries = {("test", "normal"): ("returned",), ("test", "also_normal"): ("returned",),
                  ("test", "throws"): ("raised",)}
    chosen = select_evidence_combinations([], transfers, budget=2, receiver_boundaries=boundaries)
    assert [row["B"] for row in chosen] == ["normal", "throws"]
    assert all(row["host"] == ["test.py", "test_read"] for row in chosen)


def test_agreement_at_lower_rank_does_not_outrank_a_first_nomination():
    from eviweave.material_rank_fusion import select_material_portfolio

    favored = {'A': 'x', 'B': 'y', 'bytes': 1}
    candidates = {
        str(j): [{'A': 'a', 'B': str(j), 'bytes': 20}, favored]
        for j in range(3)
    }
    selected = select_material_portfolio(candidates, budget=3)
    assert [row['B'] for row in selected] == ['0', '1', '2']
