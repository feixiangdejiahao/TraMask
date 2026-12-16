"""Combine validation-use views and select distinct A+B evidence."""

from collections import defaultdict
from fractions import Fraction


def select_evidence_combinations(coverage, transfers, budget=10, *, receiver_boundaries=None):
    """Interleave the coverage order with one offer per validation host per round.

    Transfer finders attach the natural host identity to their offers. Splitting
    or repeating a finder's output gives that host no extra nominations.
    An A-only offer can still establish the baseline for upstream gain scoring.
    """
    by_host = defaultdict(dict)
    for row in transfers:
        host = tuple(row['host'])
        if row['origin'] == 'receiver_return' and receiver_boundaries is not None:
            host += (receiver_boundaries[row['A'], row['B']],)
        offers = by_host[host]
        identity = row['complete_identity']
        if identity not in offers or row['origin'] < offers[identity]['origin']:
            offers[identity] = row
    queues = [[row for row in coverage if row['B'] is not None]]
    for offers in by_host.values():
        queues.append(sorted(offers.values(), key=lambda row: (row['bytes'], row['A'], row['B'],
                                                                row['complete_identity'])))
    ordered = sorted((position, row['bytes'], row['A'], row['B'], row['complete_identity'], lane, row)
                     for lane, queue in enumerate(queues) for position, row in enumerate(queue, 1))
    selected, pairs, donors = [], set(), set()
    for position, _, a, b, _, _, row in ordered:
        if len(selected) == budget:
            break
        endpoints = frozenset((a, b))
        if endpoints in pairs or b in donors:
            continue
        selected.append({**row, 'rank': len(selected) + 1, 'local_rank': position})
        pairs.add(endpoints)
        donors.add(b)
    return selected


def select_material_portfolio(rankings, budget=10):
    """Interleave views by local rank, then prefer smaller distinct packages."""
    ordered = sorted((rank, row['bytes'], row['A'], row['B'] or '', origin, row)
                     for origin, rows in rankings.items() for rank, row in enumerate(rows, 1))
    seen_pairs, used_donors, selected = set(), set(), []
    for local_rank, _, a, _, origin, row in ordered:
        if len(selected) >= budget:
            break
        b = row['B']
        pair = frozenset((a,)) if b is None else frozenset((a,b))
        if pair in seen_pairs or b in used_donors:
            continue
        seen_pairs.add(pair)
        if b is not None:
            used_donors.add(b)
        selected.append({**row, 'rank': len(selected)+1, 'origin': origin, 'local_rank': local_rank})
    return selected


def fuse_material_rankings(rankings, program_bytes, *, budget=10, reuse_supplement=True):
    """Historical ablation only. Sum reciprocal ranks once per view.

    Every input is an ordered sequence of eligible A-plus-at-most-one-B offers.
    Missing offers contribute zero. This combines finite ranking outputs; it
    neither asserts behavioral equivalence nor merges different packages.
    The best-ranked orientation supplies A, while every source view is recorded.
    With ``reuse_supplement=False``, the fused output keeps the same one-use B
    budget as its component rankings instead of repeating their shared donors.
    """
    offers = {}
    for view, ranking in sorted(rankings.items()):
        seen = set()
        for rank, choice in enumerate(ranking, 1):
            endpoints = tuple(sorted({choice['A'], choice['B']} - {None}))
            if endpoints in seen:
                continue
            seen.add(endpoints)
            if endpoints not in offers:
                offers[endpoints] = {'score': Fraction(), 'origins': []}
            offer = offers[endpoints]
            offer['score'] += Fraction(1, rank)
            offer['origins'].append({'view': view, 'rank': rank, 'choice': choice})
    ordered = sorted(offers, key=lambda endpoints: (
        -offers[endpoints]['score'], sum(program_bytes[p] for p in endpoints), endpoints))
    result, selected_supplements = [], set()
    for endpoints in ordered:
        if len(result) >= budget:
            break
        offer = offers[endpoints]
        origin = min(offer['origins'], key=lambda row: (
            row['rank'], row['choice']['A'], row['choice']['B'] or '', row['view']))
        choice = {key: value for key, value in origin['choice'].items()
                  if key not in {'marginal_gain', 'marginal_gain_per_byte'}}
        if not reuse_supplement and choice['B'] in selected_supplements:
            continue
        if choice['B'] is not None:
            selected_supplements.add(choice['B'])
        result.append({**choice, 'rank': len(result) + 1,
            'fusion_score': str(offer['score']), 'origins': offer['origins']})
    return result
