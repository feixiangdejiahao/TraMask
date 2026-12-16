"""Factorial material-admission experiment, with the existing selector fixed."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path
import shutil
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'results/behavioral_masking/20261113_uniform_material_search_r01'
MODES = [('qualification', False, False, True), ('operation', True, False, False),
         ('connection', False, True, False), ('operation_qualification', True, False, True),
         ('connection_qualification', False, True, True), ('operation_connection', True, True, False),
         ('combined', True, True, True)]


def read(path):
    with gzip.open(path, 'rt') as stream:
        return json.load(stream)


def save(path, value):
    with gzip.open(path, 'xt', compresslevel=1) as stream:
        json.dump(value, stream, ensure_ascii=False, separators=(',', ':'))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2))


def run(job):
    case, capture, output = job
    sys.path.insert(0, str(output / 'code'))
    from eviweave.material_connection_search import ConnectionIndex, restore_projection, material_roles
    from eviweave.uniform_material_selection import rank_uniform_materials
    started = perf_counter()
    folder = capture / 'cases' / case
    programs, sources = read(folder / 'all_programs.json.gz'), read(folder / 'sources.json.gz')
    projection = restore_projection(read(folder / 'projection.json.gz'))
    domain = read(folder / 'domain.json.gz')
    relations = {int(key): rows for key, rows in domain['pair_relations'].items()}
    unary = {} if domain['unary_relations'] is None else {int(key): rows for key, rows in domain['unary_relations'].items()}
    submitted = json.loads((BASE / 'inputs_r04/cases' / case / 'submitted_sources.json').read_text())
    target = output / 'cases' / case
    target.mkdir(parents=True)
    index_started = perf_counter()
    index = ConnectionIndex(programs, projection, sources, submitted)
    indexed = perf_counter()
    roles = material_roles(programs)
    qualified = perf_counter()
    write(target / 'qualification.json', {
        'excluded': [{'index': i, 'program': programs[i]['id'], 'path': programs[i]['path'],
                      'agent_eligible': programs[i]['agent_eligible'], 'reason': reason}
                     for i, reason in roles['excluded'].items()],
        'unresolved': roles['unresolved'], 'seconds': qualified - indexed})
    save(target / 'interfaces.json.gz', index.interfaces)
    write(target / 'interface_sources.json', {'receipts': index.names.receipts, 'issues': index.names.issues,
                                             'seconds': indexed - index_started})
    rows = []
    for mode, interfaces, linked, qualification in MODES:
        mode_started = perf_counter()
        agents, pairs, extra, stats = index.constrain(domain['agents'], domain['pairs'], relations,
            interfaces=interfaces, linked=linked,
            excluded=set(roles['excluded']) if qualification else frozenset())
        selection_started = perf_counter()
        selected = rank_uniform_materials(programs, agents, pairs,
            index.enriched_projection if interfaces else projection,
            pair_relations=extra, unary_relations=unary, budget=10)
        selected_at = perf_counter()
        dest = target / mode
        dest.mkdir()
        candidates = [{'A': programs[row['a']]['id'],
                       'B': None if row['b'] is None else programs[row['b']]['id'],
                       'a': row['a'], 'b': row['b'], 'pair_index': row['pair_index'],
                       'gain': row['marginal_gain']} for row in selected['choices']]
        save(dest / 'candidates.json.gz', candidates)
        save(dest / 'endpoints.json.gz', [[row['a'], row['b']] for row in pairs])
        summary = {'case': case, 'mode': mode, 'eligible_A': len(agents), 'AB': len(pairs),
            'actual_packages': len(candidates), 'admission_seconds': selection_started - mode_started,
            'selection_seconds': selected_at - selection_started, **stats,
            'selection_summary': selected['summary']}
        write(dest / 'summary.json', summary)
        rows.append({k: v for k, v in summary.items() if k != 'selection_summary'})
        print(json.dumps(rows[-1]), flush=True)
        del selected
    write(target / 'summary.json', {'case': case, 'modes': rows,
        'baseline_AB': len(domain['pairs']), 'baseline_A': len(domain['agents']),
        'index_seconds': indexed - index_started, 'qualification_seconds': qualified - indexed,
        'total_seconds': perf_counter() - started})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    capture, output = args.capture.resolve(), args.out.resolve()
    cases = json.loads((capture / 'protocol.json').read_text())['cases']
    output.mkdir()
    (output / 'code').mkdir()
    shutil.copytree(ROOT / 'src/eviweave', output / 'code/eviweave',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(Path(__file__), output / Path(__file__).name)
    write(output / 'protocol.json', {'cases': cases, 'capture': str(capture), 'modes': MODES,
        'budget': 10, 'selector': 'Unchanged rank_uniform_materials',
        'roles': 'Source editors are excluded as independent endpoints; archived source and generated code remain.',
        'unknown_receiver': 'Retain old same-name match when either side is unresolved.',
        'connections': 'Concrete shared port difference linked to an existing task target, or explicit source edge.',
        'human_labels_runtime': False, 'oracle_inference': False,
        'timing': 'Ablations reuse the captured profiles/source edges; not end-to-end replay latency.'})
    with ProcessPoolExecutor(max_workers=2, max_tasks_per_child=1) as pool:
        rows = list(pool.map(run, [(case, capture, output) for case in cases]))
    write(output / 'summary.json', [row for task in rows for row in task])


if __name__ == '__main__':
    main()
