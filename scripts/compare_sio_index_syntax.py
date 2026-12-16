#!/usr/bin/env python3
"""Compare two index versions using one saved initial query and one A pool.

This evaluation does not reconstruct an initial query from expanded terms and
does not read manual labels. Each arm starts a separate cold syntax cache.
"""
import argparse
from collections import Counter
import gzip
import hashlib
import importlib.util
import json
import multiprocessing
from pathlib import Path
import resource
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]


def read(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == '.gz' else raw)


def save(path, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    path.write_bytes(gzip.compress(raw, mtime=0) if path.suffix == '.gz' else raw + b'\n')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def load_module(path, name):
    spec = importlib.util.spec_from_file_location('eviweave.' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def footprint(hits):
    return digest(sorted({(h['source'], h['start'], h['end'], h['unit_start'], h['unit_end'], h['kind'], h['name'])
                          for h in hits}))


def generic_expansions(sources, expansions, module):
    """Post-timing diagnostic of declared, not guessed, generic parameters."""
    by_id = {s['id']: s for s in sources}
    trees, parameters = {}, {}
    matches = []
    for edge in expansions:
        if edge['basis'] != 'declaration_interface':
            continue
        source = by_id[edge['source']]
        raw, grammar = source['raw'], module._grammar(source['path'])
        key = grammar, hashlib.sha256(raw).hexdigest()
        location = key, edge['start'], edge['end']
        if location not in parameters:
            if key not in trees:
                trees[key] = module._parser(grammar).parse(raw)
            node = trees[key].root_node.descendant_for_byte_range(edge['start'], edge['start'] + 1)
            names = set()
            while node is not None:
                for child in node.named_children:
                    if child.type in {'type_parameters', 'type_parameter_list'}:
                        for parameter in child.named_children:
                            name = parameter.child_by_field_name('name')
                            if name is not None:
                                names.add(raw[name.start_byte:name.end_byte].decode())
                node = node.parent
            parameters[location] = names
        if edge['value'] in parameters[location]:
            matches.append(edge)
    return {'expansion_edges': len(matches), 'values': dict(Counter(e['value'] for e in matches)),
            'distinct_declarations': len({(e['source'], e['start'], e['end']) for e in matches}),
            'examples': [{**edge, 'path': by_id[edge['source']]['path'],
                          'declaration_prefix': by_id[edge['source']]['raw'][edge['start']:edge['end']].decode().splitlines()[0][:240]}
                         for edge in matches[:12]]}


def arm(module_path, name, sources, queries, destination):
    module = load_module(module_path, '_' + name)
    started = perf_counter()
    result = module.search_materials(sources, queries)
    elapsed = perf_counter() - started
    regions = sorted({(h['source'], h['unit_start'], h['unit_end']) for h in result['hits']})
    summary = {'metrics': {**result['metrics'], 'wall_seconds': elapsed,
                           'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss},
               'query_sizes': {k: len(v) for k, v in result['queries'].items()},
               'hit_footprint': footprint(result['hits']), 'regions': len(regions),
               'expansion_basis': dict(Counter(e['basis'] for e in result['expansions'])),
               'generic_declaration_interfaces': generic_expansions(sources, result['expansions'], module)}
    save(destination / (name + '.json.gz'), {'summary': summary, 'queries': result['queries'],
                                           'expansions': result['expansions'], 'regions': regions})
    save(destination / (name + '_summary.json'), summary)


def compare_case(run, case, old_index, output):
    from eviweave.anchors import _parser
    from eviweave.validation_materials import collection_sources
    protocol = read(run / 'protocol.json')
    manifest = Path(protocol['manifests'][case])
    started = perf_counter()
    sources = collection_sources(manifest)['sources']
    loaded = perf_counter() - started
    queries = read(run / 'cases' / case / 'requests.json.gz')['queries']
    destination = output / case
    destination.mkdir()
    source_fingerprint = digest([(s['id'], s['path'], hashlib.sha256(s['raw']).hexdigest()) for s in sources])
    # Both forked arms inherit the same loaded grammar parsers, but neither has
    # a parsed syntax cache. Grammar setup is outside both index measurements.
    for suffix in {Path(s['path']).suffix for s in sources} & {'.py', '.go', '.rs', '.ts', '.tsx', '.js', '.jsx'}:
        _parser('.tsx' if suffix in {'.tsx', '.jsx'} else '.ts' if suffix == '.js' else suffix)
    new_index = run / 'code/src/eviweave/directed_index.py'
    for name, module_path in [('old', old_index), ('new', new_index)]:
        process = multiprocessing.get_context('fork').Process(target=arm, args=(module_path, name, sources, queries, destination))
        process.start()
        process.join()
        assert process.exitcode == 0, (case, name, process.exitcode)
        print(case, name, 'complete', flush=True)
    previous, current = read(destination / 'old.json.gz'), read(destination / 'new.json.gz')
    stored = read(run / 'cases' / case / 'indices/directed.json.gz')
    old_regions, new_regions = {tuple(x) for x in previous['regions']}, {tuple(x) for x in current['regions']}
    summary = {'case': case, 'initial_query': queries, 'query_sha256': digest(queries),
               'manifest': str(manifest), 'source_fingerprint': source_fingerprint,
               'source_versions': len(sources), 'source_payload_bytes': sum(len(s['raw']) for s in sources),
               'source_load_seconds': loaded, 'old_index': str(old_index), 'new_index': str(new_index),
               'new_reproduces_saved_hit_footprint': current['summary']['hit_footprint'] == footprint(stored['hits']),
               'regions': {'old': len(old_regions), 'new': len(new_regions), 'common': len(old_regions & new_regions),
                           'only_old': len(old_regions - new_regions), 'only_new': len(new_regions - old_regions)},
               'old': previous['summary'], 'new': current['summary'],
               'interpretation': 'Exact common initial Q and source domain; region counts are retrieval cost, not information sufficiency.'}
    save(destination / 'summary.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--old-index', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cases', nargs='+', required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    sys.path.insert(0, str(args.run / 'code/src'))
    save(args.output / 'summary.json', [compare_case(args.run, case, args.old_index, args.output) for case in args.cases])


if __name__ == '__main__':
    main()
