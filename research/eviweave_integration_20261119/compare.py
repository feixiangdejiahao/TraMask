"""Match re-run evidence to verified pairs at their original source and execution boundaries."""

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

from eviweave.artifacts import read_json, write_json
from eviweave.material_io import content_digest
from eviweave.slice_behavior import read_behavior_graph

ORDINALS = {'carrier_ids', 'agent_carrier_ids'}


def evidence_identity(pair):
    # Carrier numbers are local to a recovery run. Source coordinates,
    # attachments, code and actual execution references still have to agree.
    return content_digest([{key: value for key, value in p.items() if key not in ORDINALS} for p in pair])


def first_rank(order, known):
    return next((i for i, ident in enumerate(order, 1) if ident in known), None)


def compare_case(task, rerun, prior_candidates, proofs):
    case = task.name
    old = task / 'portfolio/cases' / case
    new = rerun / 'outputs' / case
    expected = read_json(old / 'choices.json')
    selected = read_json(new / 'choices.json')
    actual_materials = read_behavior_graph(new / 'packages.json.gz')
    archived_materials = read_behavior_graph(prior_candidates / f'{case}.json.gz')
    old_order = [row['complete_identity'] for row in expected]
    new_order = [row['complete_identity'] for row in selected]
    expected_evidence = {ident: evidence_identity(pair) for ident, pair in archived_materials.items()}
    actual_evidence = [evidence_identity(actual_materials[ident]) for ident in new_order]
    gaps = []
    for gap, accepted in proofs.items():
        old_rank = first_rank(old_order, accepted)
        new_rank = first_rank(actual_evidence, {expected_evidence[pair] for pair in accepted})
        gaps.append({'gap': gap, 'old_rank': old_rank, 'new_rank': new_rank,
                     'new_exact_rank': first_rank(new_order, accepted)})
    return {
        case: {
            **read_json(rerun / 'cases' / f'{case}.json'),
            'equivalent_selected_in_order': actual_evidence == [expected_evidence[i] for i in old_order],
        }
    }, gaps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('rerun', type=Path)
    parser.add_argument('proof_run', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()

    proofs_by_case = {}
    for gap, candidates in read_json(args.proof_run / 'known_proofs.json').items():
        proofs_by_case.setdefault(gap.partition('/')[0], {})[gap] = {p['identity'] for p in candidates}
    cases, gaps = {}, []
    for path in sorted((args.rerun / 'cases').glob('*.json')):
        case = path.stem
        rows, details = compare_case(args.archive / 'cohort/cases' / case, args.rerun,
                                     args.proof_run / 'pairs', proofs_by_case.get(case, {}))
        cases.update(rows)
        gaps.extend(details)

    budgets = (1, 5, 10)
    coverage = {}
    for field in ('old_rank', 'new_rank', 'new_exact_rank'):
        coverage[field] = {budget: sum(p[field] is not None and p[field] <= budget for p in gaps)
                           for budget in budgets}
    support = Counter('same' if p['old_rank'] == p['new_rank'] else
                      'added' if p['old_rank'] is None else
                      'lost' if p['new_rank'] is None else 'different_rank' for p in gaps)
    summary = {'traces': len(cases), 'scored_gaps': len(gaps),
               'candidates': sum(row['candidates'] for row in cases.values()),
               'selected': sum(row['selected'] for row in cases.values()),
               'exact_order': sum(row['selected_order_equal'] for row in cases.values()),
               'same_evidence_order': sum(row['equivalent_selected_in_order'] for row in cases.values()),
               'coverage': coverage, 'gap_changes': support,
               'shared_execution_contexts': sum(row['shared_execution_contexts'] for row in cases.values())}
    args.report.mkdir()
    write_json(args.report / 'summary.json', summary)
    write_json(args.report / 'per_case.json', cases)
    with (args.report / 'per_gap.csv').open('x', newline='') as stream:
        fields = ('gap', 'old_rank', 'new_rank', 'new_exact_rank')
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        writer.writerows(gaps)


if __name__ == '__main__':
    main()
