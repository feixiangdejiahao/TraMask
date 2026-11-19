"""Collect the counts shown on page 07 from a frozen pre-oracle run."""

import argparse
import gzip
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

BASE_SEARCH = 'same_operation_and_source_connections'


def read(path):
    if path.suffix == '.gz':
        with gzip.open(path, 'rt') as stream:
            return json.load(stream)
    return json.loads(path.read_bytes())


def gap_counts(gaps, choices, reviewed_pairs=None):
    choice_ranks = {row['complete_identity']: row['rank'] for row in choices}
    assert all(choice_ranks[proof['package']] == proof['rank']
               for row in gaps for proof in row['proofs'])
    first_ranks = []
    joint_ranks = []
    for row in gaps:
        pairs = ([proof['package'] for proof in row['proofs']] if reviewed_pairs is None
                 else reviewed_pairs[row['family']])
        first = min((choice_ranks[pair] for pair in pairs if pair in choice_ranks),
                    default=float('inf'))
        first_ranks.append(first)
        if row['classification'] == 'untested_interaction':
            joint_ranks.append(first)
    return {
        'gaps': len(first_ranks),
        'supported1': sum(rank <= 1 for rank in first_ranks),
        'supported5': sum(rank <= 5 for rank in first_ranks),
        'supported': sum(rank <= 10 for rank in first_ranks),
        'interactions': len(joint_ranks),
        'interactionsSupported': sum(rank <= 10 for rank in joint_ranks),
    }


class CountsCaptured(Exception):
    """The audit has reached the last point before ranking."""


def count_matching(run, case, restored, native):
    # Use the evaluated revision and the exact inputs it received.
    sys.path.insert(0, str(run / 'code/src'))
    from eviweave import program_search, uniform_search
    from eviweave.callback_setup_replay import runner_setup_outcomes
    from eviweave.material_connection_search import material_roles
    from eviweave.material_io import read_material_programs
    from eviweave.program_ranking import public_guidance
    from eviweave.rust_footprints import source_footprints
    from eviweave.rust_source_port_adapter import (
        prepare_rust_source_ports,
        rust_source_candidate_pairs,
    )
    from eviweave.source_parameter_relations import source_parameter_model

    public = read(restored.parent.parent / 'public_inputs.json')[case]
    sources = read(restored / 'sources.json.gz')
    submitted = read(restored / 'submitted_sources.json')
    executions = read(restored / 'observed_executions.json.gz')
    authored, repository = read_material_programs(restored)
    guidance = public_guidance(public['issue'], public['patch'])
    previous = read(native / 'summary.json')
    inventory = read(native / 'program_inventory.json.gz')
    qualification = read(native / 'qualification.json.gz')
    captured = {}
    link_rust = program_search.link_rust_program_sources
    prepare_ports = uniform_search.prepare_port_sources

    def rust_links(*args, **kwargs):
        result = link_rust(*args, **kwargs)
        captured['rust'] = result['connections']
        return result

    def prepared_ports(*args, **kwargs):
        result = prepare_ports(*args, **kwargs)
        captured['ports'] = result
        return result

    def count_pairs(programs, agents, pairs, projection, **_):
        programs = projection['execution_inputs']['source_programs']
        assert [p['id'] for p in programs] == [p['id'] for p in inventory], case
        assert len(pairs) == previous['original_pairs'], case
        rust = prepare_rust_source_ports(programs, projection, captured['rust'], sources)
        endpoints = [(pair['a'], pair['b']) for pair in pairs]
        existing = set(endpoints)
        endpoints.extend(pair for pair in sorted(rust_source_candidate_pairs(rust, agents))
                         if pair not in existing)
        assert len(endpoints) - len(pairs) == previous['rust_added_pairs'], case
        excluded = material_roles(programs)['excluded']
        qualified = [i for i, (a, b) in enumerate(endpoints) if a not in excluded and b not in excluded]
        assert qualified == qualification['qualified_pair_to_original_index'], case
        assert len(qualified) == previous['qualified_pairs'], case
        a_with_pair = {endpoints[i][0] for i in qualified}
        b_with_pair = {endpoints[i][1] for i in qualified}
        eligible = set(agents) - excluded.keys()
        assert len(eligible) == previous['eligible_A'], case
        entries = set()
        for index in eligible:
            for uses in captured['ports'][index]['operations'].values():
                for use in uses:
                    if any(bridge['basis'] in {'same_operation', 'source_task_entry'}
                           for bridge in use['target_bridges']):
                        entries.update((index, *span) for span in use['roles']['operation_ranges'])
        raise CountsCaptured({
            'entries': len(entries), 'aEligible': len(eligible),
            'aMatched': len(a_with_pair), 'profiled': len(programs),
            'bMatched': len(b_with_pair), 'paired': len(qualified),
        })

    try:
        with (patch.object(program_search, 'link_rust_program_sources', rust_links),
              patch.object(uniform_search, 'prepare_port_sources', prepared_ports),
              patch.object(uniform_search, 'rank_uniform_materials', count_pairs)):
            program_search.search_program_pairs(
                authored, repository, selection='uniform_relations', budget=10,
                guidance=guidance, source_effects=source_footprints(sources, public['patch']),
                parameter_relations=source_parameter_model(public['issue'], public['patch'], sources),
                sources=sources, submitted_sha=submitted, source_entry_patch=public['patch'],
                observed_executions=executions,
                callback_setup_outcome=runner_setup_outcomes(executions, restored / 'original_replay'))
    except CountsCaptured as counted:
        return counted.args[0]
    raise RuntimeError(f'The search did not reach pair admission for {case}')


def collect(job):
    run, artifact_run, timing, gaps, reviewed_pairs = job
    case = timing['case']
    root = artifact_run / 'cohort/cases' / case
    restored = root / 'restore/cases' / case
    native = root / 'native/cases' / case
    portfolio = root / 'portfolio/cases' / case
    evidence = read(restored / 'summary.json')
    counts = count_matching(run, case, restored, native)
    rankings = read(portfolio / 'rankings.json')
    choices = read(portfolio / 'choices.json')
    baseline = {row['complete_identity'] for row in rankings[BASE_SEARCH]}
    all_pairs = {row['complete_identity'] for rows in rankings.values() for row in rows}
    assert len(choices) <= 10 and all(row['B'] and row['complete_identity'] in all_pairs for row in choices)
    row = dict(case=case, sources=evidence['sources'],
               agentEvidence=evidence['recovered_agent_programs'], repositoryEvidence=evidence['repository_test_programs'],
               **counts, baseNominated=len(baseline), extraNominated=len(all_pairs - baseline),
               selected=len(choices), seconds=timing['wall_seconds'],
               **gap_counts(gaps, choices, reviewed_pairs))
    print(case, counts['entries'], counts['bMatched'], flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path, help='full run with the final comparison')
    parser.add_argument('refinement', type=Path, help='verified rerun of affected cases')
    parser.add_argument('output', type=Path)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--cases', nargs='+')
    parser.add_argument('--reviewed-pairs', type=Path, help='known_proofs.json from a follow-up ranking review')
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    run, refinement = args.run.resolve(), args.refinement.resolve()
    matrix = read(run / 'comparison/proofs_by_arm.json')['current']
    reviewed_pairs = None
    if args.reviewed_pairs:
        reviewed_pairs = {family: [row['identity'] for row in proofs]
                          for family, proofs in read(args.reviewed_pairs).items()}
        assert reviewed_pairs.keys() == {row['family'] for row in matrix}
    timings = {r['case']: r for r in read(run / 'cohort/summary.json')['cases']}
    repeated = {r['case']: r for r in read(refinement / 'cohort/summary.json')['cases']}
    verification = read(refinement / 'verification.json')
    assert set(repeated) == set(verification['cases_with_callback_edges'])
    assert len(timings) == verification['equal_outputs'] == 88
    jobs = [(refinement, refinement if case in repeated else run, t,
             [row for row in matrix if row['case'] == case], reviewed_pairs)
            for case, t in (timings | repeated).items() if args.cases is None or case in args.cases]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(collect, jobs))
    with args.output.open('x') as stream:
        json.dump(sorted(rows, key=lambda row: row['case']), stream, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main()
