#!/usr/bin/env python3
"""Read automatic carrier coordinates directly from their historical sources."""
import argparse
import gzip
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.material_io import write_material_programs
from eviweave.recover_materials import recover_program_catalog
from eviweave.slice_behavior import read_behavior_graph
from eviweave.targets import read_target_source

INDEX = ROOT / 'results/behavioral_masking/20261110_sio_material_pilot_n88_r01/main/index_cohort_n88_r44/case_paths.json'


def save_gzip(path, value):
    with gzip.open(path, 'wt', compresslevel=1) as stream:
        json.dump(value, stream, ensure_ascii=False)


def recover_case(case, inventory, out, repo_root):
    directory = Path(inventory)
    carriers = read_json(directory / 'carriers.json')
    catalog = read_behavior_graph(directory / 'source_catalog.json.gz')
    manifest = Path(read_json(directory / 'index_summary.json')['manifest'])
    data = read_json(manifest)
    trajectory = read_json(manifest.with_name('trajectory.json'))
    versions = {f'{manifest}#/source_versions/{i}': row
                for i, row in enumerate(data['source_versions'])}
    store = BlobStore(manifest.parent / 'blobs')

    def read_bodies(ids):
        bodies = {}
        for row in catalog:
            sid, origin = row['id'], row['origin']
            if sid not in ids:
                continue
            reference = origin['source']
            if reference in versions:
                bodies[sid] = store.read(versions[reference]['sha256'])
            elif (key := reference.partition('#/materials/')[2]):
                bodies[sid] = store.read(trajectory['materials'][key]['sha256'])
            else:
                bodies[sid] = read_target_source(origin).encode()
        return bodies

    result = recover_program_catalog(carriers, catalog, versions, trajectory, read_bodies, repo_root)
    agent, stock = result['agent'], result['repository']
    sources, carriers = result['sources'], result['carriers']
    unparsed = result['unparsed_sources']
    target = out / 'cases' / case
    target.mkdir(parents=True)
    if unparsed:
        folder = target / 'unparsed_sources'
        folder.mkdir()
        bodies = read_bodies({row['source'] for row in unparsed})
        for row in unparsed:
            artifact = folder / (row['sha256'] + '.bin')
            artifact.write_bytes(bodies[row['source']])
            row['raw_artifact'] = str(artifact.relative_to(target))
    storage = write_material_programs(target, agent['programs'], stock['programs'])
    save_gzip(target / 'sources.json.gz', sources)
    save_gzip(target / 'observed_source_uses.json.gz', result['observed_sources'])
    save_gzip(target / 'observed_executions.json.gz', result['executions'])
    write_json(target / 'excluded_build_sources.json', result['excluded_build_sources'])
    write_json(target / 'unresolved_source_reads.json', result['unresolved_reads'])
    write_json(target / 'interpreter_entry_sources.json', result['interpreter_entries'])
    write_json(target / 'python_launch_requests.json', result['python_launches'])
    write_json(target / 'repository_discovery_sources.json', {
        'sources': result['discovery_sources'],
        'basis': 'Repository sources outside dependency directories plus recorded validation carriers; authored flags alone do not qualify installed dependencies. All raw sources remain available to bound helper imports.'})
    write_json(target / 'unparsed_sources.json', unparsed)
    write_json(target / 'unresolved.json', {'agent': agent['unresolved'], 'repository': stock['unresolved']})
    write_json(target / 'excluded.json', {'agent': agent['excluded'], 'repository': stock['excluded']})
    write_json(target / 'carriers.json', carriers)
    summary = {'case': case, 'inventory': inventory, 'automatic_carriers': len(carriers),
               'material_storage': 'case_helper_edge_table', 'unique_helper_edges': storage['helper_edges'],
               'restored_consumed_input_carriers': len(result['restored_carriers']),
               'interpreter_entry_sources': len(result['interpreter_entries']['sources']),
               'observed_source_versions': len(result['observed_sources']),
               'observed_source_executions': len(result['executions']),
               'excluded_build_source_versions': len(result['excluded_build_sources']),
               'unresolved_source_reads': len(result['unresolved_reads']),
               'unsupported_format_programs': len(result['unsupported_programs']),
               'recovered_agent_programs': len(agent['programs']),
               'excluded_editor_carriers': len(agent['excluded']),
               'repository_test_programs': len(stock['programs']), 'sources': len(sources),
               'repository_discovery_sources': len(result['discovery_sources']),
               'selected_sources': result['selected_source_count'], 'unparsed_sources': len(unparsed),
               'agent_material_bytes': sum(len(p['text'].encode()) for p in agent['programs']),
               'repository_material_bytes': sum(len(p['text'].encode()) for p in stock['programs']),
               'unresolved_agent': len(agent['unresolved']), 'unresolved_repository': len(stock['unresolved'])}
    write_json(target / 'summary.json', summary)
    print(json.dumps(summary), flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', nargs='+', required=True)
    parser.add_argument('--index', type=Path, default=INDEX)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--repo-root', default='/app')
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    code = args.out / 'code'
    code.mkdir()
    shutil.copytree(ROOT / 'src/eviweave', code / 'eviweave',
                    ignore=shutil.ignore_patterns('__pycache__'))
    (code / 'scripts').mkdir()
    for name in (Path(__file__).name,):
        shutil.copyfile(ROOT / 'scripts' / name, code / 'scripts' / name)
    hashes = {str(path.relative_to(code)): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in sorted(code.rglob('*.py'))}
    write_json(args.out / 'protocol.json', {'input_index': str(args.index.resolve()), 'cases': args.cases,
               'code_sha256': hashes,
               'repo_root': args.repo_root, 'human_labels': False, 'oracle_inference': False,
               'source_selection': 'Carrier sources, repository code/go.mod/package.json, explicit argv file versions actually read or mapped, and authored file versions with observed consumption, including external dependencies and unknown input formats.',
               'source_encoding': 'UTF-8 sources enter program parsing; undecodable sources retain exact raw bytes, SHA and carrier attribution under unparsed_sources and unresolved.',
               'unsupported_formats': 'Original validation input text, byte coordinates and execution references remain programs with unresolved parse status; unsupported formats never enter a different-language parser.',
               'consumed_input_qualification': 'An authored input is validation material when its exact version is actually read or mapped by a runtime executable whose producer process tree read repository sources before producing that executable. Explicit argv positions and filesystem input reads are separate receipts.',
               'build_materials': 'Additional build-generated versions and external sources observed only as build inputs stay in the original archive with exclusion receipts. Build execution descendants are bounded by the executable artifact production ordinal; repository sources, carriers and runtime-consumed inputs are retained.',
               'repository_test_discovery': 'Repository sources outside node_modules/.git/.venv and recorded validation carriers supply independent tests; all raw sources remain available to bound imports and helpers.',
               'direct_script_qualification': 'Python source-only editors remain archived source, not validation programs.'})
    index = read_json(args.index)
    summaries = [recover_case(case, index[case], args.out, args.repo_root) for case in args.cases]
    write_json(args.out / 'summary.json', summaries)


if __name__ == '__main__':
    main()
