"""Replay the archived host interleaving over recovered and base-ranked experiment inputs."""

import argparse
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from eviweave.artifacts import read_json, write_json
from eviweave.consumed_input_positions import (
    consumed_input_positions as consumed_input_positions,
)
from eviweave.execution_input_ports import (
    attach_input_execution as attach_input_execution,
)
from eviweave.historical_portfolio import select_combinations
from eviweave.material_io import material_bytes as material_bytes
from eviweave.material_io import pair_identity, read_material_programs
from eviweave.material_rank_fusion import (
    select_evidence_combinations as select_evidence_combinations,
)
from eviweave.slice_behavior import read_behavior_graph, write_behavior_graph


def read(path):
    return read_behavior_graph(path) if path.suffix == '.gz' else read_json(path)


def write(path, value):
    writer = write_behavior_graph if path.suffix == '.gz' else write_json
    writer(path, value)


def package_identity(row, materials):
    return pair_identity(materials[row['A']], None if row['B'] is None else materials[row['B']])


def search_case(inputs, ranking, case, public, out, typescript):
    started = perf_counter()
    raw = inputs / 'cases' / case
    native = ranking / 'cases' / case
    selected = read(native / 'programs.json.gz')
    picked = {p['id']: p for p in selected}
    inventory = [picked.get(p['id'], p) for p in read(native / 'program_inventory.json.gz')]
    derived = native / 'derived_sources.json.gz'
    consumers = native / 'python_consumers.json.gz'
    base = {
        'candidates': read(ranking / 'budget_10/cases' / case / 'candidates.json.gz'),
        'programs': inventory, 'nomination_programs': set(picked),
        'consumer_recovery': read(native / 'consumer_recovery_inputs.json.gz'),
        'execution_attachments': read(native / 'execution_input_attachments.json.gz'),
        'derived_sources': read(derived) if derived.is_file() else {},
        'python_consumers': read(consumers) if consumers.is_file() else None,
    }
    authored, repository = read_material_programs(raw)
    result = select_combinations(
        authored, repository, read(raw / 'sources.json.gz'), read(raw / 'submitted_sources.json'),
        read(raw / 'observed_executions.json.gz'), public['issue'], public['patch'], base,
        typescript=typescript)
    folder = out / 'cases' / case
    folder.mkdir()
    for name, value in result.items():
        write(folder / (name + ('.json.gz' if name in {'packages', 'match_relations', 'unresolved'} else '.json')), value)
    summary = {'case': case, 'packages': len(result['choices']), 'seconds': perf_counter() - started}
    write(folder / 'summary.json', summary)
    return summary


def search(job):
    out, case, public, _ = job
    return search_case(out / 'inputs_connections_n88_r04', out / 'selection_connections_n88_r04',
                       case, public, out, None)


def worker(job):
    row = search_case(*job)
    print(row['case'], round(row['seconds'], 3), flush=True)
    return row


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ('inputs', 'native', 'out'):
        cli.add_argument(name, type=Path)
    cli.add_argument('--cases', nargs='+')
    cli.add_argument('--workers', type=int, default=3)
    cli.add_argument('--typescript', type=Path)
    args = cli.parse_args()
    args.out.mkdir()
    (args.out / 'cases').mkdir()
    public = read(args.inputs / 'public_inputs.json')
    started = perf_counter()
    with ProcessPoolExecutor(args.workers) as workers:
        cases = list(workers.map(worker, ((args.inputs, args.native, case, public[case],
                                           args.out, args.typescript)
                                          for case in args.cases or sorted(public))))
    write(args.out / 'summary.json', {'cases': cases, 'wall': perf_counter() - started})


if __name__ == '__main__':
    main()
