"""Run the package's validation-use ranking at experimental evidence budgets."""

import argparse
import gzip
import hashlib
import json
import resource
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    with gzip.open(path, 'rt') as stream:
        return json.load(stream)


def save(path, value):
    with gzip.open(path, 'xt', compresslevel=1) as stream:
        json.dump(value, stream, ensure_ascii=False, separators=(',', ':'))


def material_bytes(program):
    from eviweave.material_io import material_bytes as size
    return size(program)


def candidate_rows(programs, choices, evidence):
    from eviweave.validation_use import candidate_rows as rows
    return rows(programs, choices, evidence)


def run_case(job):
    case, inputs, output, public, budgets, verify_prefixes, source_entries, execution_inputs = job
    sys.path[:0] = [str(output / 'code'), str(ROOT / 'src')]
    from eviweave.artifacts import read_json, write_json
    from eviweave.callback_setup_replay import runner_setup_outcomes
    from eviweave.material_io import read_material_programs
    from eviweave.material_rank_fusion import fuse_material_rankings
    from eviweave.program_ranking import public_guidance
    from eviweave.program_search import search_program_pairs
    from eviweave.rust_footprints import source_footprints
    from eviweave.source_parameter_relations import source_parameter_model

    started = perf_counter()
    source = inputs / 'cases' / case
    target = output / 'cases' / case
    target.mkdir(parents=True)
    sources = read(source / 'sources.json.gz')
    authored, repository = read_material_programs(source)
    submitted = read_json(source / 'submitted_sources.json')
    executions = read(source / 'observed_executions.json.gz') if execution_inputs else None
    bindings = runner_setup_outcomes(executions, source / 'original_replay') if execution_inputs else None
    issue, patch = public['issue'], public['patch']
    guidance = public_guidance(issue, patch)
    effects = source_footprints(sources, patch)
    parameters = source_parameter_model(issue, patch, sources)

    def rank(budget):
        return search_program_pairs(
            authored, repository, selection='validation_usage', budget=budget, guidance=guidance,
            source_effects=effects, parameter_relations=parameters, sources=sources,
            submitted_sha=submitted, source_entry_patch=patch if source_entries else None,
            observed_executions=executions, callback_setup_outcome=bindings,
        )

    result = rank(max(budgets))
    views = result['validation_use_views']
    if verify_prefixes:
        for limit in budgets[:-1]:
            smaller = rank(limit)['validation_use_views']
            assert smaller == {name: ranking[:limit] for name, ranking in views.items()}, (case, limit)
    material = result['programs']
    sizes = {p['id']: material_bytes(p) for p in material}
    for name, ranking in views.items():
        save(target / (name + '_ranking.json.gz'), ranking)
    paths = ['programs.json.gz', 'sources.json.gz', 'returned_consumer_proposals.json.gz']
    save(target / 'programs.json.gz', [p for p in material if p['id'] in result['nomination_programs']])
    save(target / 'program_inventory.json.gz', [{key: p[key] for key in
        ('id', 'source', 'path', 'sha256', 'name', 'kind', 'body_range', 'carrier_ids', 'agent_eligible')}
        for p in material])
    save(target / 'qualification.json.gz', {
        'qualified_pair_to_original_index': result['qualified_pair_to_original_index']})
    save(target / 'execution_input_attachments.json.gz', result['execution_attachments'])
    save(target / 'consumer_recovery_inputs.json.gz', result['consumer_recovery'])
    save(target / 'source_unresolved.json.gz', result['uniform_unresolved'])
    returned = result['returned_consumers']
    save(target / 'returned_consumer_proposals.json.gz', {
        key: value for key, value in returned.items() if key != 'derived_sources'})
    (target / 'sources.json.gz').symlink_to(source / 'sources.json.gz')
    if result['derived_sources']:
        save(target / 'derived_sources.json.gz', result['derived_sources'])
        paths.append('derived_sources.json.gz')
    if result['python_consumers'] is not None:
        save(target / 'python_consumers.json.gz', result['python_consumers'])
    if source_entries:
        save(target / 'source_task_entries.json.gz', result['source_task_entries'])
    if execution_inputs:
        runtime = result['execution_inputs']
        save(target / 'execution_inputs.json.gz', {key: runtime[key] for key in ('occurrences', 'unresolved')})
        save(target / 'consumer_source_contexts.json.gz', runtime['consumer_source_contexts'])
        paths.append('consumer_source_contexts.json.gz')

    counts = {}
    for limit in budgets:
        selected = fuse_material_rankings({name: rows[:limit] for name, rows in views.items()},
                                          sizes, budget=limit, reuse_supplement=False)
        counts[str(limit)] = len(selected)
        for name, ranking in ((f'budget_{limit}', selected),
                              (f'fixed_{max(budgets)}_prefix_{limit}', result['candidates'][:limit])):
            folder = output / name / 'cases' / case
            folder.mkdir(parents=True)
            save(folder / 'candidates.json.gz', ranking)
            for path in paths:
                (folder / path).symlink_to(target / path)
    row = {'case': case, 'programs': len(material), **result['uniform_selection'],
           'packages_by_budget': counts, 'seconds': perf_counter() - started,
           'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    write_json(target / 'summary.json', row)
    print(json.dumps(row), flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cases', nargs='+')
    parser.add_argument('--budgets', nargs='+', type=int, default=[5, 10, 20])
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--verify-prefixes', action='store_true')
    parser.add_argument('--source-entries', action='store_true')
    parser.add_argument('--execution-inputs', action='store_true')
    args = parser.parse_args()
    inputs, output = args.inputs.resolve(), args.out.resolve()
    public = json.loads((inputs / 'public_inputs.json').read_text())
    cases = sorted(public) if args.cases is None else args.cases
    budgets = sorted(set(args.budgets))
    assert budgets and budgets[0] > 0
    output.mkdir()
    shutil.copytree(ROOT / 'src/eviweave', output / 'code/eviweave',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(__file__, output / Path(__file__).name)
    (output / 'public_inputs.json').write_text(json.dumps({case: public[case] for case in cases},
                                                        ensure_ascii=False, indent=2) + '\n')
    protocol = {'cases': cases, 'inputs': str(inputs), 'budgets': budgets,
        'workers': args.workers, 'new_LLM_calls': 0, 'runtime_manual_labels': False,
        'target_tests_generated_or_executed': 0, 'runtime_verifier': False,
        'views': ['control', 'component_grafts'],
        'selection': 'Current source-owned raw roots and field-component roots with concrete input-context grafts; context_pair objective; unique B; equal reciprocal-rank fusion.',
        'domain': 'Full current search_program_pairs material domain plus the same Rust source-port adapter used by the frozen eighteen-case pilot; material_roles qualification.',
        'budget_protocol': 'Compute each greedy view through max budget once; for each K, fuse that view\'s first K offers and select at most K packages. Fusion is recomputed separately at each budget.',
        'budget_nesting': 'Primary K-specific fused outputs need not be nested. fixed_MAX_prefix_K folders are a separately labelled fixed-ranking secondary comparison.',
        'prefix_invariant': 'rank_uniform_materials uses budget only as its greedy loop stopping condition; refine_hosts=False. Optional independent prefix checks are recorded separately.',
        'prefixes_independently_checked': args.verify_prefixes,
        'source_entries': args.source_entries,
        'execution_inputs': args.execution_inputs,
        'validation_input_roots': 'consumer',
        'consumer_source_context': args.execution_inputs,
        'material_artifacts': 'Each case stores the selected-program union and consumer-source-context receipt table once; per-budget candidates identify the actual selected endpoints. Context parts reference original source ranges. Source text is linked from the input run.',
        'code_sha256': {str(path.relative_to(output)): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in sorted((output / 'code').rglob('*.py'))}}
    protocol['driver_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (output / 'protocol.json').write_text(json.dumps(protocol, indent=2) + '\n')
    with ProcessPoolExecutor(max_workers=args.workers, max_tasks_per_child=1) as pool:
        rows = list(pool.map(run_case, [(case, inputs, output, public[case], budgets,
                                       args.verify_prefixes, args.source_entries,
                                       args.execution_inputs) for case in cases]))
    (output / 'summary.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
