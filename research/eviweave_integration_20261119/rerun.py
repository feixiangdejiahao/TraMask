"""Re-run the EviWeave combinations entry on archived Step A manifests."""

import argparse
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

from eviweave.artifacts import read_json, write_json
from eviweave.material_combinations import (
    search_combinations,
    write_combination_evidence,
    write_combinations,
)
from eviweave.material_io import read_material_programs
from eviweave.slice_behavior import read_behavior_graph


def run_case(job):
    archive, out, compiler, recovered, case = job
    task = archive / 'cohort/cases' / case
    raw = task / 'restore/cases' / case
    destination = out / 'outputs' / case
    started = perf_counter()
    if recovered:
        public = read_json(task / 'restore/public_inputs.json')[case]
        result = search_combinations(
            *read_material_programs(raw), read_behavior_graph(raw / 'sources.json.gz'),
            read_json(raw / 'submitted_sources.json'), read_behavior_graph(raw / 'observed_executions.json.gz'),
            public['issue'], public['patch'], raw / 'original_replay', typescript=compiler)
        destination.mkdir(parents=True)
        write_combination_evidence(destination, result)
    else:
        write_combinations(raw / 'original_replay/tests/manifest.json', destination, typescript=compiler)
    elapsed = perf_counter() - started
    baseline = task / 'portfolio/cases' / case
    choices = read_json(destination / 'choices.json')
    expected = read_json(baseline / 'choices.json')
    actual_contexts = read_behavior_graph(destination / 'consumer_source_contexts.json.gz')
    packages = read_behavior_graph(destination / 'packages.json.gz')
    assert actual_contexts.keys() == {
        context for pair in packages.values() for piece in pair
        for context in piece.get('consumer_source_contexts', ())}, case
    new_nominees = read_json(destination / 'rankings.json')
    old_nominees = read_json(baseline / 'rankings.json')
    package_order = [row['complete_identity'] for row in choices]
    row = {
        'case': case, 'seconds': elapsed,
        'candidates': len({row['complete_identity'] for rows in new_nominees.values() for row in rows}),
        'selected': len(choices),
        'identities': package_order,
        'candidate_order_equal': new_nominees == old_nominees,
        'selected_order_equal': choices == expected,
        'same_endpoints': [(r['A'], r['B']) for r in choices] == [(r['A'], r['B']) for r in expected],
        'selected_payloads_equal': packages == read_behavior_graph(baseline / 'packages.json.gz'),
        'shared_execution_contexts': len(actual_contexts),
    }
    write_json(out / 'cases' / f'{case}.json', row)
    print(case, (row['candidates'], row['selected']), row['selected_order_equal'],
          round(elapsed, 2), flush=True)
    return row


def evaluate(rows, reviewed_pairs):
    proof = {family: {row['identity'] for row in records}
             for family, records in read_json(reviewed_pairs).items()}
    rankings = {row['case']: row['identities'] for row in rows}
    counts = Counter()
    details = []
    for family, witnesses in proof.items():
        case = family.partition('/')[0]
        if case not in rankings:
            continue
        rank = next((i for i, pair in enumerate(rankings[case], 1) if pair in witnesses), None)
        for budget in (1, 5, 10):
            counts[budget] += int(rank is not None and rank <= budget)
        details.append({'gap': family, 'first_rank': rank})
    return {'scored_gaps': len(details), 'covered_gaps': dict(counts), 'per_gap': details}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--typescript', type=Path)
    parser.add_argument('--reviewed-pairs', type=Path, required=True)
    parser.add_argument('--recovered', action='store_true', help='Reuse the frozen recovered material inputs')
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--cases', nargs='+')
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    (args.out / 'cases').mkdir()
    cases = args.cases or sorted(p.name for p in (args.archive / 'cohort/cases').iterdir())
    started = perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, max_tasks_per_child=1) as pool:
        jobs = ((args.archive, args.out, args.typescript, args.recovered, c) for c in cases)
        rows = list(pool.map(run_case, jobs))
    metrics = {
        'traces': len(rows), 'candidates': sum(r['candidates'] for r in rows),
        'selected': sum(r['selected'] for r in rows),
        'matching_selected_order': sum(r['selected_order_equal'] for r in rows),
        'matching_selected_payloads': sum(r['selected_payloads_equal'] for r in rows),
        'matching_all_nominations': sum(r['candidate_order_equal'] for r in rows),
        'wall_seconds': perf_counter() - started,
        **evaluate(rows, args.reviewed_pairs),
    }
    write_json(args.out / 'summary.json', metrics)


if __name__ == '__main__':
    main()
