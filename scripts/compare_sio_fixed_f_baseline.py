#!/usr/bin/env python3
"""Run the existing BehaviorComparison on saved material-pilot F views.

Only saved view nodes and roots are used. Source reconstruction follows their
existing origins; it never slices, replays, reads labels or repairs a view.
The factored class domains can be expanded later, but are not coverage results.
"""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import resource
import sys
from time import perf_counter, process_time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from eviweave.comparison import BehaviorComparison
from eviweave.evidence import SourceGraph
from eviweave.history import read_context, read_source_bytes
from eviweave.material_slice_pool import read_projections
from eviweave.slice_behavior import indexes
from eviweave.source_text import decode_material
from eviweave.targets import read_target_source


def read(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == '.gz' else raw)


def save(path, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    path.write_bytes(gzip.compress(raw, mtime=0) if path.suffix == '.gz' else raw + b'\n')


def load_fixed_f(directory, *, anchor_scope='all'):
    """Mirror MaterialSlicePool.comparison_inputs using only saved coordinates."""
    assert anchor_scope in {'all', 'agent', 'agent_seeds'}
    files_read = {directory / 'views.json.gz', directory / 'projections.json.gz',
                  directory / 'projection_domains.json.gz'}
    saved_views, projections = read(directory / 'views.json.gz'), read_projections(directory)
    agent_views = set()
    if anchor_scope == 'agent':
        files_read.add(directory / 'carriers.json')
        agent_views = {view for carrier in read(directory / 'carriers.json') for view in carrier['views']}
    seed_roots = defaultdict(set)
    if anchor_scope == 'agent_seeds':
        files_read.add(directory / 'requests.json.gz')
        for seed in read(directory / 'requests.json.gz')['seeds']:
            seed_roots[seed['view']].update(
                (projections[p]['graph'], projections[p]['root'])
                for p in seed['projections'] if projections[p]['mode'] == 'program')
    references = {file['graph'] for view in saved_views for file in view['files'] if file['graph'] is not None}
    sources, documents, source_bytes = {}, {}, 0
    for reference in sorted(references):
        path = directory / reference
        files_read.add(path)
        saved = read(path)
        origin = saved['origin']
        error = None
        if set(origin) == {'source'}:
            fragment = origin['source'].partition('#')[2]
            if fragment and '/' not in fragment.removeprefix('/'):
                physical = read_context(origin['source'], base=directory).encode()
            else:
                physical = read_source_bytes(origin['source'], base=directory, documents=documents)
            text, error = decode_material(saved['path'], physical)
            raw = physical if text is None else text.encode()
        else:
            raw = read_target_source(origin, base=directory).encode()
        source_bytes += len(raw)
        assert hashlib.sha256(raw).hexdigest() == saved['syntax_sha256'], 'Baseline must use the saved F source version'
        graph = SourceGraph({'id': saved['source'], 'path': saved['path'], 'raw': raw}, source_error=error)
        assert graph.export_nodes() == saved['nodes'], 'Baseline cannot change saved F node coordinates'
        sources[reference] = graph, indexes(graph)[0]
    views = []
    for identity, view in enumerate(saved_views):
        for file in view['files']:
            if file['graph'] is None:
                continue
            if anchor_scope == 'agent_seeds':
                anchors = {key for key in seed_roots[view['id']] if key[0] == file['graph']}
            else:
                anchors = {(file['graph'], projections[p]['root']) for p in view['projections']
                           if projections[p]['mode'] == 'program' and projections[p]['graph'] == file['graph']
                           and (anchor_scope == 'all' or view['id'] in agent_views)}
            views.append({'id': identity, 'source': file['graph'], 'nodes': set(file['nodes']), 'anchors': anchors})
    stats = {'saved_views': len(saved_views), 'program_views': len({v['id'] for v in views}),
             'source_input_or_data_views': sum(all(f['graph'] is None for f in v['files']) for v in saved_views),
             'source_graphs': len(sources), 'file_views': len(views),
             'root_operations': sum(len(v['anchors']) for v in views),
             'saved_node_references': sum(len(v['nodes']) for v in views),
             'artifact_compressed_bytes': sum(p.stat().st_size for p in files_read),
             'source_payload_bytes': source_bytes}
    return sources, views, saved_views, stats


def count_domains(memberships, queries):
    """Count the lifted domains without constructing their occurrence product."""
    view_counts = {cluster: Counter(row[0] for row in members) for cluster, members in memberships.items()}
    view_masks = {cluster: sum(1 << view for view in counts) for cluster, counts in view_counts.items()}
    targets, products, same_view = defaultdict(int), 0, 0
    for left, right in queries:
        products += len(memberships[left]) * len(memberships[right])
        same_view += sum(n * view_counts[right][view] for view, n in view_counts[left].items())
        targets[left] |= view_masks[right]
    view_pairs = defaultdict(int)
    for left, mask in targets.items():
        for view in view_counts[left]:
            view_pairs[view] |= mask & ~(1 << view)
    return {'classes': len(memberships), 'class_queries': len(queries),
            'class_member_occurrences': sum(len(m) for m in memberships.values()),
            'potential_member_products': products,
            'potential_cross_view_member_products': products - same_view,
            'unique_directed_view_pairs': sum(mask.bit_count() for mask in view_pairs.values())}


def compare_fixed_f(directory, output, *, anchor_scope='all', modes=('ports',), new_metrics=None):
    started, cpu_started = perf_counter(), process_time()
    sources, views, saved_views, input_stats = load_fixed_f(directory, anchor_scope=anchor_scope)
    loaded = perf_counter()
    comparison = BehaviorComparison(sources, views)
    indexed = perf_counter()
    result = comparison.partition(modes=modes)
    compared = perf_counter()
    mode_metrics = {mode: count_domains(result['memberships'][mode], result['cluster_pairs']['original'][mode])
                    for mode in modes}
    output.mkdir(parents=True)
    save(output / 'memberships.json.gz', {mode: {str(c): sorted(members) for c, members in result['memberships'][mode].items()}
                                         for mode in modes})
    save(output / 'class_queries.json.gz', {mode: sorted(result['cluster_pairs']['original'][mode]) for mode in modes})
    save(output / 'view_origins.json.gz', [{'view': n, 'material_view': view['id'], 'mode': view['mode']}
                                         for n, view in enumerate(saved_views)])
    metrics = {'input': str(directory.resolve()), 'anchor_scope': anchor_scope, **input_stats,
               'old_comparison': mode_metrics, 'new_packages_metrics': new_metrics,
               'seconds': {'source_reconstruction': loaded - started, 'old_index': indexed - loaded,
                           'old_partition': compared - indexed, 'old_comparison': compared - loaded,
                           'total': perf_counter() - started},
               'cpu_seconds': process_time() - cpu_started,
               'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
               'interpretation': 'Counts use the same saved F nodes. Old class queries, latent member products and new material packages are different units; none proves information coverage.'}
    save(output / 'summary.json', metrics)
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--anchor-scope', choices=['all', 'agent', 'agent_seeds'], default='all')
    parser.add_argument('--modes', nargs='+', choices=['ports', 'relations', 'flow', 'boundary'], default=['ports'])
    args = parser.parse_args()
    summary = read(args.case_dir / 'summary.json')
    print(json.dumps(compare_fixed_f(args.case_dir, args.output, anchor_scope=args.anchor_scope,
                                     modes=args.modes, new_metrics=summary['packages']), ensure_ascii=False))


if __name__ == '__main__':
    main()
